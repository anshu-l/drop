"""A thin layer over the Tailscale CLI: route type (direct/relayed) and serve/funnel status.

Kept small and fixture-tested so a Tailscale CLI change breaks one place (PRD risk table).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from datetime import datetime

CANDIDATES = [
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/opt/homebrew/bin/tailscale",
    "/usr/local/bin/tailscale",
]


def find_cli() -> str | None:
    env = os.environ.get("DROP_TAILSCALE_BIN")
    if env:
        return env if os.path.exists(env) else None
    found = shutil.which("tailscale")
    if found:
        return found
    for c in CANDIDATES:
        if os.path.exists(c):
            return c
    return None


def run_json(args: list[str], timeout: float = 4.0) -> dict | None:
    cli = find_cli()
    if not cli:
        return None
    try:
        out = subprocess.run([cli, *args], capture_output=True, timeout=timeout, text=True)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def route_for_ip(status: dict | None, ip: str | None) -> dict:
    """Classify the path to the peer with tailnet address `ip`.

    `CurAddr` non-empty means a direct UDP path; otherwise traffic goes through the DERP relay in `Relay`.
    """
    if not status:
        return {"type": "unknown", "detail": "Tailscale status unavailable"}
    if ip in ("127.0.0.1", "::1", None, ""):
        return {"type": "local", "detail": "Same machine (not through Tailscale)"}
    peers = (status.get("Peer") or {}).values()
    for p in peers:
        if ip in (p.get("TailscaleIPs") or []):
            name = (p.get("HostName") or p.get("DNSName") or "").rstrip(".")
            if p.get("CurAddr"):
                return {"type": "direct", "detail": p.get("CurAddr"), "peer": name}
            relay = p.get("Relay") or ""
            return {"type": "relayed", "detail": f"via DERP relay {relay}".strip(), "relay": relay, "peer": name}
    return {"type": "unknown", "detail": "Phone not found in tailscale status"}


def self_info(status: dict | None) -> dict:
    if not status:
        return {}
    s = status.get("Self") or {}
    return {
        "backend_state": status.get("BackendState"),
        "dns_name": (s.get("DNSName") or "").rstrip("."),
        "cert_domains": status.get("CertDomains") or [],
        "magic_dns_suffix": status.get("MagicDNSSuffix"),
        "online": s.get("Online"),
    }


KEY_WARN_DAYS = 30     # the Mac app and doctor warn from here
KEY_NOTIFY_DAYS = 14   # the server posts a daily notification from here


def key_expiries(status: dict | None, now: float | None = None) -> list[dict]:
    """When the Mac's and the phones' Tailscale keys expire, soonest first. When a key expires the device
    drops off the tailnet until someone logs in on it again, and Drop stops working with it. Devices with key
    expiry turned off report no KeyExpiry and are left out."""
    if not status:
        return []
    now = time.time() if now is None else now
    nodes = [("Mac", status.get("Self") or {})]
    nodes += [("phone", p) for p in (status.get("Peer") or {}).values()
              if (p.get("OS") or "").lower() in ("android", "ios")]
    out = []
    for kind, node in nodes:
        exp = node.get("KeyExpiry")
        if not exp:
            continue
        try:
            at = datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        out.append({"device": (node.get("HostName") or kind).replace("’", "'"), "kind": kind,
                    "expires": exp, "date": datetime.fromtimestamp(at).strftime("%-d %B %Y"),
                    "days": round((at - now) / 86400, 1), "expired": bool(node.get("Expired")) or at <= now})
    return sorted(out, key=lambda k: k["days"])


def key_message(k: dict) -> str:
    if k["expired"]:
        return (f"The Tailscale key of {k['device']} has expired, so Drop can't reach it. "
                f"On {k['device']}, open Tailscale and log in again.")
    days = max(0, int(k["days"]))
    when = "today" if days == 0 else ("tomorrow" if days == 1 else f"in {days} days")
    return (f"The Tailscale key of {k['device']} expires {when} ({k['date']}). Drop stops working with it then. "
            f"On {k['device']}, open Tailscale and log in again, or turn off key expiry in the admin console.")


def serve_summary(serve: dict | None, port: int) -> dict:
    """Parse `tailscale serve status --json`. Returns whether our port is published and whether Funnel is on."""
    res = {"published": False, "https": False, "funnel": False, "targets": []}
    if not serve:
        return res
    for hostport, enabled in (serve.get("AllowFunnel") or {}).items():
        if enabled:
            res["funnel"] = True
    for hostport, web in (serve.get("Web") or {}).items():
        for path, handler in ((web or {}).get("Handlers") or {}).items():
            proxy = (handler or {}).get("Proxy") or ""
            res["targets"].append({"host": hostport, "path": path, "proxy": proxy})
            if proxy.rstrip("/") in (f"http://127.0.0.1:{port}", f"http://localhost:{port}") and path == "/":
                res["published"] = True
                res["https"] = hostport.endswith(":443")
    tcp = serve.get("TCP") or {}
    for p, conf in tcp.items():
        if (conf or {}).get("HTTPS") and str(p) == "443":
            res["https"] = res["https"] or res["published"]
    return res


class RouteCache:
    def __init__(self, ttl: float = 10.0):
        self.ttl = ttl
        self._at = 0.0
        self._status: dict | None = None

    def status(self) -> dict | None:
        if time.monotonic() - self._at > self.ttl:
            self._status = run_json(["status", "--json"])
            self._at = time.monotonic()
        return self._status

    def route(self, ip: str | None) -> dict:
        return route_for_ip(self.status(), ip)
