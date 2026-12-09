"""Test harness: run the real server as a subprocess, a fault-injecting TCP proxy, disk images."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

from drop_server.client import DropClient

REPO = Path(__file__).resolve().parents[2]
_LIVE: set = set()


@atexit.register
def _kill_leftovers():
    for p in list(_LIVE):
        if p.poll() is None:
            p.kill()


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class ServerProc:
    """The Drop server in its own process, configured only through DROP_* env vars."""

    def __init__(self, root: Path, port: int | None = None, **env):
        self.root = Path(root)
        self.port = port or free_port()
        self.data = self.root / "data"
        self.dest = Path(env.pop("dest_root", self.root / "dest"))
        self.fallback = Path(env.pop("fallback_root", self.root / "fallback"))
        self.logs = self.root / "logs"
        self.env = {
            **os.environ,
            "DROP_DATA_DIR": str(self.data),
            "DROP_DEST_ROOT": str(self.dest),
            "DROP_FALLBACK_ROOT": str(self.fallback),
            "DROP_LOG_DIR": str(self.logs),
            "DROP_PORT": str(self.port),
            "DROP_NOTIFY": "0",
            "DROP_CAFFEINATE": "0",
            "DROP_TEST_HOOKS": "1",
            "DROP_RESERVE_BYTES": "0",
            "DROP_NOTIFY_BATCH_DELAY": "0.2",
            "DROP_TAILSCALE_BIN": "/nonexistent",
        }
        for k, v in env.items():
            self.env["DROP_" + k.upper()] = str(v)
        self.proc: subprocess.Popen | None = None
        self.extra_args: list[str] = []
        self.scheme = "http"

    @property
    def url(self) -> str:
        return f"{self.scheme}://127.0.0.1:{self.port}"

    def start(self, timeout: float = 20.0) -> "ServerProc":
        self.logs.mkdir(parents=True, exist_ok=True)
        out = open(self.logs / "stdout.txt", "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "drop_server", "serve", "--quiet", *self.extra_args],
                                     env=self.env, stdout=out, stderr=subprocess.STDOUT)
        _LIVE.add(self.proc)
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError("server exited: " + (self.logs / "stdout.txt").read_text()[-2000:])
            try:
                r = httpx.get(self.url + "/api/v1/health", timeout=1, verify=False)
                if r.status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise RuntimeError("server did not start")

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(10)

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.kill()

    def rss_kb(self) -> int:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(self.proc.pid)], capture_output=True, text=True)
        return int(out.stdout.strip() or 0)

    def pair_code(self) -> str:
        out = subprocess.run([sys.executable, "-m", "drop_server", "pair", "--no-qr", "--json"], env=self.env,
                             capture_output=True, text=True, check=True)
        return json.loads(out.stdout.strip().splitlines()[-1])["code"]

    def paired_client(self, base_url: str | None = None, **kw) -> DropClient:
        c = DropClient(base_url or self.url, verify=False, **kw)
        c.pair(self.pair_code())
        return c

    def log_events(self) -> list[dict]:
        p = self.logs / "drop.log"
        if not p.exists():
            return []
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        return out


class FaultProxy:
    """TCP proxy between client and server that can drop the network on demand."""

    def __init__(self, target_port: int):
        self.target = ("127.0.0.1", target_port)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        self.down = False
        self.conns: set[socket.socket] = set()
        self.lock = threading.Lock()
        self.bytes_up = 0
        self.cut_after: int | None = None  # cut everything once this many upstream bytes have passed
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _accept(self):
        while not self._stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            if self.down:
                c.close()
                continue
            try:
                u = socket.create_connection(self.target, timeout=5)
            except OSError:
                c.close()
                continue
            with self.lock:
                self.conns.update({c, u})
            threading.Thread(target=self._pump, args=(c, u, True), daemon=True).start()
            threading.Thread(target=self._pump, args=(u, c, False), daemon=True).start()

    def _pump(self, a: socket.socket, b: socket.socket, upstream: bool):
        try:
            while True:
                data = a.recv(256 * 1024)
                if not data:
                    break
                if upstream:
                    with self.lock:
                        self.bytes_up += len(data)
                        trip = self.cut_after is not None and self.bytes_up >= self.cut_after
                    if trip:
                        self.cut_after = None
                        self.set_down(True)
                        break
                if self.down:
                    break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                s.close()
            with self.lock:
                self.conns.discard(a)
                self.conns.discard(b)

    def set_down(self, down: bool):
        self.down = down
        if down:
            with self.lock:
                conns = list(self.conns)
            for s in conns:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self):
        self._stop = True
        self.set_down(True)
        self.sock.close()


class DiskImage:
    """A small real disk (hdiutil) to test disk-full and unplugged-drive scenarios without root."""

    def __init__(self, root: Path, size_mb: int = 40, name: str = "DropTest"):
        self.root = Path(root)
        self.img = self.root / f"{name}.dmg"
        self.mount = self.root / f"mnt-{name}"
        self.root.mkdir(parents=True, exist_ok=True)
        subprocess.run(["hdiutil", "create", "-size", f"{size_mb}m", "-fs", "HFS+", "-volname", name,
                        "-type", "UDIF", "-quiet", str(self.img)], check=True)

    def attach(self):
        self.mount.mkdir(parents=True, exist_ok=True)
        subprocess.run(["hdiutil", "attach", str(self.img), "-mountpoint", str(self.mount), "-nobrowse", "-quiet"],
                       check=True)
        return self

    def detach(self):
        subprocess.run(["hdiutil", "detach", str(self.mount), "-force", "-quiet"], check=False)

    @property
    def attached(self) -> bool:
        return os.path.ismount(self.mount)

    def cleanup(self):
        if self.attached:
            self.detach()
        shutil.rmtree(self.root, ignore_errors=True)


def files_in(root: Path) -> list[Path]:
    """All user-visible files under root (ignores the hidden staging folder)."""
    out = []
    if not Path(root).exists():
        return out
    for p in Path(root).rglob("*"):
        if p.is_file() and ".drop-staging" not in p.parts:
            out.append(p)
    return out


def sha256_path(p: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
