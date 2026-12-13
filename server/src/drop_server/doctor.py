"""Run Checks (the Mac app) and `scripts/doctor`: check the whole setup and print a fix for every problem."""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import urllib.request
from pathlib import Path

from . import service, storage, tailscale
from .config import load_config

OK, WARN, FAIL = "ok", "warn", "FAIL"


class Report:
    def __init__(self):
        self.rows = []

    def add(self, status, what, detail="", fix=""):
        self.rows.append((status, what, detail, fix))

    def print(self):
        icon = {OK: "✔", WARN: "!", FAIL: "✘"}
        for status, what, detail, fix in self.rows:
            print(f" {icon[status]} {what}{': ' + detail if detail else ''}")
            if fix and status != OK:
                for line in fix.splitlines():
                    print(f"     → {line}")
        fails = sum(1 for r in self.rows if r[0] == FAIL)
        warns = sum(1 for r in self.rows if r[0] == WARN)
        print()
        print(f"{fails} problem(s), {warns} warning(s)." if fails or warns else "Everything looks good.")
        return 1 if fails else 0


def _where(python: str) -> str:
    for p in Path(python).parents:
        if p.suffix == ".app":
            return str(p)
    return python


def check(rep: Report) -> None:
    cfg = load_config()
    # Python (inside Drop.app since 1.2; uv is only needed to build Drop from source)
    rep.add(OK if sys.version_info >= (3, 12) else FAIL, "Python", platform.python_version(),
            "Reinstall Drop (scripts/install)")
    # Server
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{cfg.port}/api/v1/health", timeout=3) as r:
            h = json.load(r)
        rep.add(OK, "Drop server", f"running on 127.0.0.1:{cfg.port} (v{h.get('version')})")
    except Exception as e:
        rep.add(FAIL, "Drop server", f"not answering on 127.0.0.1:{cfg.port} ({e.__class__.__name__})",
                "In the Drop app: Start (logs: ~/Library/Logs/Drop/drop.log)")
    plist = service.read_plist()
    agent = service.agent_python(plist)
    if plist is None:
        rep.add(WARN, "Start at login (launchd)", "not set up", "In the Drop app: Set Up Drop")
    elif not agent or not os.access(agent, os.X_OK):
        rep.add(FAIL, "Start at login (launchd)", f"runs a copy of Drop that is gone ({agent})",
                "Open the Drop app: it repairs this (or click Set Up Drop)")
    else:
        out = subprocess.run(["launchctl", "print", service.service()], capture_output=True, text=True)
        rep.add(OK if out.returncode == 0 else WARN, "Start at login (launchd)",
                ("loaded" if out.returncode == 0 else "set up but stopped") + f" ({_where(agent)})",
                "In the Drop app: Start")
    # Disk
    root = Path(cfg.dest_root)
    vol = cfg.effective_dest_volume()
    if vol and not storage.is_mount_available(vol):
        rep.add(WARN, "Destination drive", f"{vol} is not connected",
                f"Files go to {cfg.fallback_root}" if cfg.missing_drive == "fallback" else
                "Files are held on the internal disk until it is connected")
    else:
        free = storage.free_bytes(root)
        # GB as Finder and the Mac app count them (10^9 bytes).
        rep.add(OK if free > 5 * 1024 ** 3 else WARN, "Destination", f"{root} ({free / 1e9:.1f} GB free)",
                "Free up space or set dest_root to an external drive in ~/Library/Application Support/Drop/config.toml")
    # Tailscale
    cli = tailscale.find_cli()
    if not cli:
        rep.add(FAIL, "Tailscale", "not installed",
                "Install Tailscale for macOS (https://tailscale.com/download/mac) and sign in. See SETUP.md step 1.")
        return
    rep.add(OK, "Tailscale CLI", cli)
    st = tailscale.run_json(["status", "--json"])
    info = tailscale.self_info(st)
    if not st or info.get("backend_state") != "Running":
        rep.add(FAIL, "Tailscale", f"state {info.get('backend_state') or 'unknown'}",
                "Open the Tailscale app on the Mac and sign in / connect.")
        return
    rep.add(OK, "Tailscale", "connected")
    for k in tailscale.key_expiries(st):
        if k["expired"]:
            rep.add(FAIL, f"Tailscale key: {k['device']}", "expired", tailscale.key_message(k))
        elif k["days"] <= tailscale.KEY_WARN_DAYS:
            rep.add(WARN, f"Tailscale key: {k['device']}", f"expires {k['date']} (in {int(k['days'])} days)",
                    tailscale.key_message(k))
        else:
            rep.add(OK, f"Tailscale key: {k['device']}", f"expires {k['date']} (in {int(k['days'])} days)")
    dns = info.get("dns_name")
    if not dns:
        rep.add(FAIL, "MagicDNS name", "missing", "Enable MagicDNS in the Tailscale admin console (DNS page).")
    else:
        rep.add(OK, "MagicDNS name", dns)
    if not info.get("cert_domains"):
        rep.add(FAIL, "HTTPS certificates", "not enabled for this tailnet",
                "Admin console → DNS → enable HTTPS Certificates. Then in the Drop app: Set Up Drop.")
    else:
        rep.add(OK, "HTTPS certificates", "enabled")
    serve = tailscale.run_json(["serve", "status", "--json"])
    summary = tailscale.serve_summary(serve, cfg.port)
    if summary["funnel"]:
        rep.add(FAIL, "Funnel (public internet)", "ON — Drop must never be public",
                f"Turn it off now: {cli} funnel reset")
    else:
        rep.add(OK, "Funnel (public internet)", "off")
    if summary["published"]:
        rep.add(OK, "tailscale serve", f"https://{dns}/ → 127.0.0.1:{cfg.port}")
    else:
        rep.add(FAIL, "tailscale serve", "Drop is not published inside the tailnet",
                f"In the Drop app: Set Up Drop (or run: {cli} serve --bg --https=443 http://127.0.0.1:{cfg.port})")
    phones = [p for p in (st.get("Peer") or {}).values() if (p.get("OS") or "").lower() == "android"]
    if not phones:
        rep.add(WARN, "Phone in tailnet", "no Android device found",
                "Install Tailscale on the phone and sign in with the same account.")
    else:
        for p in phones:
            route = "direct" if p.get("CurAddr") else f"relayed via {p.get('Relay') or '?'}"
            online = "online" if p.get("Online") else "offline"
            rep.add(OK if p.get("Online") else WARN, f"Phone {p.get('HostName')}", f"{online}, {route}",
                    "Open Tailscale on the phone and switch it on.")
    if dns:
        try:
            with urllib.request.urlopen(f"https://{dns}/api/v1/health", timeout=6) as r:
                json.load(r)
            rep.add(OK, "HTTPS end to end", f"https://{dns}/ answers")
        except Exception as e:
            rep.add(WARN, "HTTPS end to end", f"https://{dns}/ did not answer from the Mac ({e.__class__.__name__})",
                    "Usually fine (a Mac can't always reach its own serve address); test from the phone.")


def main() -> int:
    print("Drop doctor\n")
    rep = Report()
    try:
        check(rep)
    except Exception as e:  # never crash the doctor
        rep.add(FAIL, "doctor", f"unexpected error: {e}")
    return rep.print()


if __name__ == "__main__":
    sys.exit(main())
