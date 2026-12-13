"""Command line: `drop-server serve|pair|status|unpair|init-config|config|doctor|setup|uninstall`.

The Mac app (mac/) drives Drop through `status --json`, `pair --json`, `config`, `setup` and `uninstall`,
so it never needs the repo or a second copy of the logic."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import tomllib
import urllib.request

from pathlib import Path

from . import auth, storage, tailscale
from .config import APP_SUPPORT, CONFIG_TEMPLATE, EDITABLE, ConfigError, load_config, set_config_value
from .db import connect


def cmd_serve(args) -> int:
    import uvicorn

    from .api import create_app
    from .logsetup import setup_logging

    cfg = load_config()
    setup_logging(cfg.log_dir, to_stderr=not args.quiet)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    _, app = create_app(cfg)
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_config=None, access_log=False,
                http="httptools", lifespan="on", timeout_keep_alive=30,
                ssl_certfile=args.ssl_cert, ssl_keyfile=args.ssl_key)
    return 0


def public_url(cfg) -> str:
    st = tailscale.run_json(["status", "--json"])
    info = tailscale.self_info(st)
    if info.get("dns_name"):
        return f"https://{info['dns_name']}"
    return f"http://127.0.0.1:{cfg.port}"


def cmd_pair(args) -> int:
    cfg = load_config()
    conn = connect(cfg.db_path)
    code = auth.create_pair_code(conn, ttl=cfg.pair_code_ttl)
    conn.close()
    url = public_url(cfg)
    link = f"{url}/#pair={code}"
    if args.json:
        # Machine-readable only (the Mac app and the test harness read this line).
        print(json.dumps({"code": code, "url": link, "address": url, "expires_in": int(cfg.pair_code_ttl)}))
        return 0
    print()
    print("  Drop pairing")
    print("  ------------")
    print(f"  Code: {code[:3]} {code[3:]}   (valid {int(cfg.pair_code_ttl // 60)} minutes, one use)")
    print(f"  On the phone, open {url} in Chrome, then enter the code,")
    print("  or scan this QR code with the phone camera:")
    print()
    if not args.no_qr:
        try:
            import qrcode

            qr = qrcode.QRCode(border=2)
            qr.add_data(link)
            qr.make(fit=True)
            qr.print_ascii(invert=True)
        except Exception as e:  # pragma: no cover
            print(f"  (QR unavailable: {e})")
    return 0


def status_data(cfg, with_url: bool = False) -> dict:
    """Everything the Mac app shows, in one call."""
    d: dict = {"port": cfg.port, "running": False}
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cfg.port}/api/v1/health", timeout=3) as r:
            health = json.load(r)
        d.update(running=True, version=health.get("version"), uptime=health.get("uptime"))
    except Exception as e:
        d["error"] = f"{e.__class__.__name__}: {e}"
    conn = connect(cfg.db_path)
    try:
        d["counts"] = {r["state"]: r["n"] for r in conn.execute(
            "SELECT state, COUNT(*) n FROM uploads WHERE diagnostic = 0 GROUP BY state")}
        d["recent"] = [dict(r) for r in conn.execute(
            "SELECT name, state, size, final_path, reason, held, updated_at FROM uploads WHERE diagnostic = 0"
            " ORDER BY updated_at DESC LIMIT 25")]
        d["paired_devices"] = sum(1 for x in auth.list_devices(conn) if not x["revoked"])
        # Transfers moving right now. An abandoned upload stays "uploading" for up to 7 days, so count only
        # those with recent progress: they are what a restart would pause.
        d["active"] = conn.execute("SELECT COUNT(*) FROM uploads WHERE diagnostic = 0 AND state IN (?, ?)"
                                   " AND updated_at > ?", ("uploading", "verifying", time.time() - 120)).fetchone()[0]
    finally:
        conn.close()
    available = storage.is_mount_available(cfg.effective_dest_volume())
    root = Path(cfg.dest_root if available else cfg.fallback_root)
    d["destination"] = {"available": available, "free_bytes": storage.free_bytes(root)}
    d["config"] = {k: (str(getattr(cfg, k)) if EDITABLE[k] == "path" else getattr(cfg, k)) for k in EDITABLE}
    d["data_dir"] = str(cfg.data_dir)
    d["log_dir"] = str(cfg.log_dir)
    if with_url:
        st = tailscale.run_json(["status", "--json"])
        dns = tailscale.self_info(st).get("dns_name")
        d["phone_url"] = f"https://{dns}" if dns else None
        # Published in the tailnet? None when Tailscale can't be asked (not installed or not running).
        serve = tailscale.run_json(["serve", "status", "--json"]) if dns else None
        d["published"] = tailscale.serve_summary(serve, cfg.port)["published"] if dns else None
        soon = [k for k in tailscale.key_expiries(st) if k["days"] <= tailscale.KEY_WARN_DAYS or k["expired"]]
        d["key_warning"] = tailscale.key_message(soon[0]) if soon else None
    return d


def cmd_status(args) -> int:
    cfg = load_config()
    if args.json:
        print(json.dumps(status_data(cfg, with_url=args.url), default=str))
        return 0
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cfg.port}/api/v1/health", timeout=3) as r:
            health = json.load(r)
        print(f"Server: running (version {health.get('version')}, up {health.get('uptime')} s) on 127.0.0.1:{cfg.port}")
    except Exception as e:
        print(f"Server: NOT reachable on 127.0.0.1:{cfg.port} ({e})")
    conn = connect(cfg.db_path)
    rows = conn.execute(
        "SELECT state, COUNT(*) n FROM uploads GROUP BY state ORDER BY state").fetchall()
    print("Uploads by state:", ", ".join(f"{r['state']}={r['n']}" for r in rows) or "none")
    recent = conn.execute(
        "SELECT name, state, size, final_path, reason FROM uploads ORDER BY updated_at DESC LIMIT 10").fetchall()
    for r in recent:
        print(f"  {r['state']:<15} {r['size']:>12}  {r['name']}  {r['final_path'] or r['reason'] or ''}")
    devs = auth.list_devices(conn)
    print(f"Paired devices: {sum(1 for d in devs if not d['revoked'])}")
    print(f"Destination: {cfg.dest_root}   fallback: {cfg.fallback_root}   mode: {cfg.missing_drive}")
    conn.close()
    return 0


def cmd_unpair(args) -> int:
    cfg = load_config()
    conn = connect(cfg.db_path)
    n = auth.revoke_all(conn)
    conn.close()
    print(f"Removed {n} paired device(s). Restart Drop (Restart in the Drop app) to drop cached sessions.")
    return 0


def cmd_config(args) -> int:
    cfg = load_config()
    if args.action == "get":
        print(json.dumps({k: (str(getattr(cfg, k)) if EDITABLE[k] == "path" else getattr(cfg, k)) for k in EDITABLE}))
        return 0
    if args.key is None or args.value is None:
        print(json.dumps({"ok": False, "error": "Usage: config set KEY VALUE"}))
        return 2
    env_key = "DROP_" + args.key.upper()
    if env_key in os.environ:
        # An environment variable (recorded in the login item) overrides config.toml, so writing the file
        # would silently change nothing. Setup keeps such settings, so the way out is the plist itself.
        print(json.dumps({"ok": False, "error": f"{args.key} is fixed by {env_key} in Drop's login item "
                          f"(~/Library/LaunchAgents/com.drop.server.plist). Delete that entry there, then "
                          "click Set Up Drop again, to change it here."}))
        return 1
    try:
        set_config_value(cfg.data_dir, args.key, args.value)
    except (ConfigError, ValueError) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1
    print(json.dumps({"ok": True, "restart_needed": True}))
    return 0


def cmd_init_config(args) -> int:
    cfg = load_config()
    p = cfg.data_dir / "config.toml"
    if p.exists() and not args.force:
        print(f"{p} exists (use --force to overwrite)")
        return 0
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    p.write_text(CONFIG_TEMPLATE.format(dest_root=cfg.dest_root, fallback_root=cfg.fallback_root, port=cfg.port))
    print(f"Wrote {p}")
    return 0


def _print_result(res: dict, as_json: bool) -> int:
    if as_json:
        print(json.dumps(res))
    else:
        for s in res.get("steps", []):
            print(f"    {s}")
        if res.get("serve") == "ok":
            print(f"    Published inside your tailnet only: {res.get('url')}  (never Funnel)")
        elif res.get("serve"):
            print(f"    {res['serve']}")
        if not res.get("ok"):
            print(f"    {res.get('error')}", file=sys.stderr)
    return 0 if res.get("ok") else 1


def cmd_setup(args) -> int:
    from . import service

    return _print_result(service.setup(serve=not args.no_serve), args.json)


def cmd_uninstall(args) -> int:
    from . import service

    return _print_result(service.uninstall(purge=args.purge), args.json)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="drop-server")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the server (127.0.0.1 only)")
    s.add_argument("--quiet", action="store_true")
    s.add_argument("--ssl-cert")
    s.add_argument("--ssl-key")
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("pair", help="show a one-time pairing code and QR")
    s.add_argument("--no-qr", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_pair)
    s = sub.add_parser("status", help="show server and transfer status")
    s.add_argument("--json", action="store_true", help="machine-readable (used by the Mac app)")
    s.add_argument("--url", action="store_true", help="with --json: also look up the phone address")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("config", help="read or change a setting (JSON output, used by the Mac app)")
    s.add_argument("action", choices=["get", "set"])
    s.add_argument("key", nargs="?", choices=sorted(EDITABLE))
    s.add_argument("value", nargs="?")
    s.set_defaults(fn=cmd_config)
    sub.add_parser("unpair", help="remove all paired phones").set_defaults(fn=cmd_unpair)
    s = sub.add_parser("init-config", help="write a default config.toml")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init_config)
    s = sub.add_parser("setup", help="start Drop at login from this copy and publish it in the tailnet")
    s.add_argument("--no-serve", action="store_true", help="skip tailscale serve")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_setup)
    s = sub.add_parser("uninstall", help="remove the login agent and tailscale serve (received files are kept)")
    s.add_argument("--purge", action="store_true", help="also delete pairing, history, settings and logs")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_uninstall)
    s = sub.add_parser("doctor", help="check the setup and print fixes")
    s.set_defaults(fn=lambda a: __import__("drop_server.doctor", fromlist=["main"]).main())
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except tomllib.TOMLDecodeError as e:
        # A typo in a hand-edited config.toml: one plain line (the Mac app shows it), not a traceback.
        path = Path(os.environ.get("DROP_DATA_DIR") or APP_SUPPORT).expanduser() / "config.toml"
        print(f"Drop's settings file has a mistake ({e}). Fix it in {path}, then click Restart.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
