"""Set Drop up on this Mac (`setup`) or remove it (`uninstall`). One implementation for the Mac app's
"Set Up Drop" and "Uninstall Drop…" and for scripts/install and scripts/uninstall (decision D-029).

The login agent (launchd) runs the Python that runs this code. Inside Drop.app that is the app's own copy,
so the app is self-contained: nothing outside it (uv, the repo, Terminal) is needed to run Drop."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import tailscale
from .config import CONFIG_TEMPLATE, load_config

LABEL = os.environ.get("DROP_LAUNCHD_LABEL", "com.drop.server")
PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
# Settings that describe this copy of Drop, not the owner's choices: never carried over from an old plist.
_OWN_VARS = {"DROP_WEB_DIR", "DROP_LAUNCHD_LABEL"}


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def service() -> str:
    return f"gui/{os.getuid()}/{LABEL}"


def read_plist() -> dict | None:
    try:
        with open(plist_path(), "rb") as f:
            return plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None


def agent_python(plist: dict | None) -> str | None:
    """The Python the login agent runs (None if there is no agent)."""
    args = (plist or {}).get("ProgramArguments") or []
    return args[0] if args else None


def bundle_web_dir() -> Path | None:
    """The phone app's files next to this Python (Drop.app/Contents/Resources/runtime/web)."""
    web = Path(sys.prefix).parent / "web"
    return web if (web / "index.html").is_file() else None


def build_plist(python: str, web_dir: Path, data_dir: Path, log_dir: Path, env: dict[str, str]) -> dict:
    variables = {"PATH": PATH, "DROP_WEB_DIR": str(web_dir)}
    variables.update({k: v for k, v in env.items() if k.startswith("DROP_") and k not in _OWN_VARS})
    return {
        "Label": LABEL,
        # -I: ignore the current folder and PYTHON* variables. -B: never write bytecode into the app (the
        # bytecode is compiled when the app is built; writing would also break the app's signature).
        "ProgramArguments": [python, "-I", "-B", "-m", "drop_server", "serve", "--quiet"],
        "WorkingDirectory": str(data_dir),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 5,
        "ProcessType": "Interactive",
        "LowPriorityIO": False,
        "EnvironmentVariables": variables,
        "StandardOutPath": str(log_dir / "launchd.out.log"),
        "StandardErrorPath": str(log_dir / "launchd.err.log"),
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=30)


def _loaded() -> bool:
    return _launchctl("print", service()).returncode == 0


def _pid() -> int | None:
    for line in _launchctl("print", service()).stdout.splitlines():
        line = line.strip()
        if line.startswith("pid = "):
            try:
                return int(line[6:])
            except ValueError:
                return None
    return None


def _process_path(pid: int) -> str:
    out = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True)
    return out.stdout.strip()


def _healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=2) as r:
            return json.load(r).get("app") == "drop"
    except Exception:
        return False


def _bootout(wait: float = 10.0) -> None:
    _launchctl("bootout", service())
    # bootout returns before the old instance has stopped; bootstrapping too early fails with
    # "Bootstrap failed: 5: Input/output error".
    end = time.monotonic() + wait
    while _loaded() and time.monotonic() < end:
        time.sleep(0.2)


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _is_old_runtime(path: Path, data_dir: Path) -> bool:
    """data_dir/app: the copy scripts/install deployed before Drop.app carried its own (1.0-1.1)."""
    return path == data_dir / "app" and (path / "venv").is_dir()


def setup(serve: bool = True, timeout: float = 20.0) -> dict:
    """Write the config (if missing) and the login agent for this Python, (re)start Drop and wait until
    this copy answers, then publish it in the tailnet. Returns {"ok", "steps", "error"?, "url"?}."""
    steps: list[str] = []
    cfg = load_config()
    web = bundle_web_dir() or Path(cfg.web_dir)
    if not (web / "index.html").is_file():
        return {"ok": False, "steps": steps, "error": f"The phone app's files are missing ({web})."}
    python = sys.executable
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    Path(cfg.log_dir).mkdir(parents=True, exist_ok=True)
    conf = cfg.data_dir / "config.toml"
    if not conf.exists():
        conf.write_text(CONFIG_TEMPLATE.format(dest_root=cfg.dest_root, fallback_root=cfg.fallback_root,
                                               port=cfg.port))
        steps.append(f"Wrote {conf}")

    old = read_plist()
    env = dict((old or {}).get("EnvironmentVariables") or {})
    env.update({k: v for k, v in os.environ.items() if k.startswith("DROP_")})
    plist = build_plist(python, web, cfg.data_dir, Path(cfg.log_dir), env)
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".plist.tmp")
    with open(tmp, "wb") as f:
        plistlib.dump(plist, f)
    os.replace(tmp, path)
    steps.append(f"Login agent: {path}")

    _bootout()
    err = ""
    for _ in range(5):
        r = _launchctl("bootstrap", f"gui/{os.getuid()}", str(path))
        if r.returncode == 0:
            break
        err = (r.stderr or r.stdout).strip()
        time.sleep(1)
    else:
        return {"ok": False, "steps": steps, "error": f"launchd did not start Drop: {err}"}

    end = time.monotonic() + timeout
    running = False
    while time.monotonic() < end:
        pid = _pid()
        if pid and _healthy(cfg.port) and _same_file(_process_path(pid), python):
            running = True
            break
        time.sleep(0.3)
    if not running:
        return {"ok": False, "steps": steps,
                "error": f"Drop did not start. See {Path(cfg.log_dir) / 'launchd.err.log'}"}
    steps.append(f"Drop is running on 127.0.0.1:{cfg.port} and starts at every login")

    # The copy that earlier versions deployed is no longer used by anything.
    old_python = agent_python(old)
    old_app = cfg.data_dir / "app"
    if _is_old_runtime(old_app, cfg.data_dir) and not Path(python).resolve().is_relative_to(old_app.resolve()):
        shutil.rmtree(old_app, ignore_errors=True)
        steps.append(f"Removed the old server copy ({old_app})")
    elif old_python and old_python != python:
        steps.append(f"Replaced the login agent that ran {old_python}")

    result: dict = {"ok": True, "steps": steps}
    if serve:
        result.update(publish(cfg.port))
    return result


def publish(port: int) -> dict:
    """`tailscale serve` (tailnet only, never Funnel). Not being able to is not an error: setup continues
    and the app and doctor say what to do."""
    cli = tailscale.find_cli()
    if not cli:
        return {"serve": "Tailscale is not installed. Install it from tailscale.com/download/mac and sign in."}
    try:
        if subprocess.run([cli, "status"], capture_output=True, timeout=10).returncode != 0:
            return {"serve": "Tailscale is not connected. Open the Tailscale app and sign in, then Set Up again."}
        r = subprocess.run([cli, "serve", "--bg", "--https=443", f"http://127.0.0.1:{port}"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"serve": f"tailscale serve failed: {e}"}
    if r.returncode != 0:
        return {"serve": f"tailscale serve failed: {(r.stderr or r.stdout).strip()[:300]}"}
    dns = tailscale.self_info(tailscale.run_json(["status", "--json"])).get("dns_name")
    return {"serve": "ok", "url": f"https://{dns}/" if dns else None}


def uninstall(purge: bool = False) -> dict:
    """Stop Drop, remove the login agent and the tailscale serve mapping. Received files are never touched.
    purge: also delete pairing, history, settings and logs."""
    steps: list[str] = []
    cfg = load_config()
    if purge:
        held = _held_files(cfg)
        if held:
            # They are received files the phone was told are safe: never delete them.
            return {"ok": False, "steps": steps,
                    "error": f"{len(held)} received file(s) are kept on the Mac until the destination drive is "
                             f"connected ({cfg.held_dir}). Connect the drive so Drop can move them, then "
                             "uninstall again (or uninstall without deleting Drop's data)."}
    if _loaded():
        _bootout()
        steps.append("Stopped Drop")
    path = plist_path()
    if path.exists():
        path.unlink()
        steps.append(f"Removed {path}")
    cli = tailscale.find_cli()
    if cli and not os.environ.get("DROP_SKIP_SERVE"):
        serve = tailscale.run_json(["serve", "status", "--json"]) or {}
        if f"127.0.0.1:{cfg.port}" in json.dumps(serve):
            r = subprocess.run([cli, "serve", "--https=443", "off"], capture_output=True, timeout=30)
            if r.returncode == 0:
                steps.append("Removed the tailscale serve mapping")
    old_app = cfg.data_dir / "app"
    if _is_old_runtime(old_app, cfg.data_dir):
        shutil.rmtree(old_app, ignore_errors=True)
        steps.append(f"Removed {old_app}")
    if purge:
        steps += _purge(cfg)
    return {"ok": True, "steps": steps}


def _held_files(cfg) -> list[Path]:
    d = Path(cfg.held_dir)
    return [p for p in d.iterdir() if p.is_file()] if d.is_dir() else []


# Exactly what Drop itself writes. Purge deletes these names and nothing else, so a data or log folder that
# was set to a folder with other files in it (even the received-files folder) keeps those files.
_DATA_FILES = ("drop.db", "drop.db-wal", "drop.db-shm", "config.toml", "config.toml.tmp")
_DATA_DIRS = ("staging", "held")  # staging: unfinished uploads only; held: refused above unless empty
_LOG_FILES = ("drop.log", *(f"drop.log.{i}" for i in range(1, 10)), "launchd.out.log", "launchd.err.log")


def _purge(cfg) -> list[str]:
    from .config import overlaps

    steps = []
    data, logs = Path(cfg.data_dir), Path(cfg.log_dir)
    received = [Path(cfg.dest_root), Path(cfg.fallback_root)]
    for name in _DATA_FILES:
        f = data / name
        if f.is_file():
            f.unlink()
    for name in _DATA_DIRS:
        d = data / name
        if d.is_dir() and not any(overlaps(d, r) for r in received):
            shutil.rmtree(d, ignore_errors=True)
    for name in _LOG_FILES:
        f = logs / name
        if f.is_file():
            f.unlink()
    for d in (data, logs):
        try:
            d.rmdir()  # only if nothing else is in it
            steps.append(f"Deleted {d}")
        except OSError:
            if d.exists():
                steps.append(f"Deleted Drop's files in {d} (other files there were kept)")
    return steps
