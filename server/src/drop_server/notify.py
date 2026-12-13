"""macOS notifications (FR-15). Batch success messages are debounced; failures are immediate.

Delivery: through the Drop Mac app (`Drop.app --notify`), so notifications say "Drop", when it is installed
and allowed to notify; otherwise through osascript (shown as "Script Editor"). Any failure of the first
falls back to the second, so a notification is never lost (decision D-027)."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

log = logging.getLogger("drop.notify")

_SCRIPT = [
    "-e", "on run argv",
    "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
    "-e", "end run",
]


APP_CANDIDATES = [Path.home() / "Applications" / "Drop.app", Path("/Applications/Drop.app")]


def _own_app() -> list[Path]:
    """The Drop.app this server runs from (its Python is inside Contents/Resources/runtime)."""
    for p in Path(sys.prefix).resolve().parents:
        if p.suffix == ".app":
            return [p]
    return []


def app_binary() -> str | None:
    for app in _own_app() + APP_CANDIDATES:
        exe = app / "Contents" / "MacOS" / "Drop"
        if os.access(exe, os.X_OK):
            return str(exe)
    return None


def deliver(title: str, message: str) -> str:
    """Post one notification. Blocking (runs on a short-lived thread). Returns the route used."""
    exe = app_binary()
    if exe:
        try:
            rc = subprocess.run([exe, "--notify", title, message], stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=10).returncode
            if rc == 0:
                return "app"
            # 2 = not decided yet, 4 = off in System Settings (macOS also records "off" when its permission
            # banner is just closed, so it is not a reliable choice). FR-15 makes notifications a Must:
            # fall back. To silence Drop on purpose, set notify = false in config.toml.
            log.info("notify_app_unavailable", extra={"rc": rc})
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("notify_app_failed", extra={"err": str(e)})
    try:
        # Arguments are passed as argv, never interpolated into AppleScript source.
        subprocess.run(["/usr/bin/osascript", *_SCRIPT, title, message], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=10)
        return "osascript"
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("notify_failed", extra={"err": str(e)})
        return "none"


class Notifier:
    def __init__(self, enabled: bool = True, batch_delay: float = 5.0):
        self.enabled = enabled
        self.batch_delay = batch_delay
        self._saved: list[tuple[str, str]] = []
        self._already = 0
        self._task: asyncio.Task | None = None
        self.sent: list[tuple[str, str]] = []  # kept for tests and the status endpoint

    def _send(self, title: str, message: str) -> None:
        self.sent.append((title, message))
        self.sent = self.sent[-50:]
        log.info("notify", extra={"title": title, "text": message})
        if not self.enabled:
            return
        try:
            threading.Thread(target=deliver, args=(title, message), name="drop-notify", daemon=True).start()
        except RuntimeError as e:  # can't start a thread: never let a notification break a transfer
            log.warning("notify_failed", extra={"err": str(e)})

    def saved(self, name: str, path: str, already: bool = False) -> None:
        if already:
            self._already += 1
        else:
            self._saved.append((name, path))
        self._schedule()

    def _schedule(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._flush()
            return
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = loop.create_task(self._later())

    async def _later(self) -> None:
        try:
            await asyncio.sleep(self.batch_delay)
        except asyncio.CancelledError:
            return
        self._flush()

    def _flush(self) -> None:
        saved, already = self._saved, self._already
        self._saved, self._already = [], 0
        if not saved and not already:
            return
        if len(saved) == 1:
            name, path = saved[0]
            msg = f"{name} saved to {os.path.dirname(path)}"
        elif saved:
            folder = os.path.dirname(saved[-1][1])
            msg = f"{len(saved)} files saved to {folder}"
        else:
            msg = ""
        if already:
            extra = f"{already} already on this Mac (skipped)"
            msg = f"{msg}; {extra}" if msg else extra
        self._send("Drop", msg)

    def failed(self, name: str, reason: str) -> None:
        self._send("Drop: transfer failed", f"{name}: {reason}")

    def held(self, name: str) -> None:
        self._send("Drop", f"{name} is safe on the Mac and will move to the destination drive when it is connected.")

    def info(self, message: str) -> None:
        self._send("Drop", message)
