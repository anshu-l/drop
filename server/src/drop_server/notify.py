"""macOS notifications via osascript (FR-15). Batch success messages are debounced; failures are immediate."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess

log = logging.getLogger("drop.notify")

_SCRIPT = [
    "-e", "on run argv",
    "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
    "-e", "end run",
]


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
            # Arguments are passed as argv, never interpolated into AppleScript source.
            subprocess.Popen(["/usr/bin/osascript", *_SCRIPT, title, message],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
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
