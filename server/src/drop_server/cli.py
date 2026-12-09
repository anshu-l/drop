"""Command line: `drop-server serve|pair|status|unpair|init-config`."""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request

from . import auth, tailscale
from .config import CONFIG_TEMPLATE, load_config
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
    if args.json:
        print(json.dumps({"code": code, "url": link}))
    return 0


def cmd_status(args) -> int:
    cfg = load_config()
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
    print(f"Removed {n} paired device(s). Restart Drop (scripts/stop; scripts/start) to drop cached sessions.")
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
    sub.add_parser("status", help="show server and transfer status").set_defaults(fn=cmd_status)
    sub.add_parser("unpair", help="remove all paired phones").set_defaults(fn=cmd_unpair)
    s = sub.add_parser("init-config", help="write a default config.toml")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_init_config)
    s = sub.add_parser("doctor", help="check the setup and print fixes")
    s.set_defaults(fn=lambda a: __import__("drop_server.doctor", fromlist=["main"]).main())
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
