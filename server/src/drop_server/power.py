"""Keep the Mac from idle sleep while transfers are active (FR-22).

`caffeinate -i -w <server pid>` prevents idle sleep and exits on its own if the server dies, so a crash can
never leave the Mac awake forever. It is released after `idle` seconds without chunk activity.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time

log = logging.getLogger("drop.power")


class Awake:
    def __init__(self, enabled: bool = True, idle: float = 60.0):
        self.enabled = enabled
        self.idle = idle
        self.last_activity = 0.0
        self.proc: subprocess.Popen | None = None
        self.holds = 0  # number of times caffeinate was started (for tests/status)

    def touch(self) -> None:
        self.last_activity = time.monotonic()
        if self.proc is None or self.proc.poll() is not None:
            self._start()

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _start(self) -> None:
        if not self.enabled:
            self.holds += 1
            self.proc = None
            return
        try:
            self.proc = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.holds += 1
            log.info("awake_hold")
        except OSError as e:
            log.warning("caffeinate_failed", extra={"err": str(e)})

    def release(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            log.info("awake_release")
        self.proc = None

    async def run(self, has_active_work) -> None:
        while True:
            await asyncio.sleep(min(5.0, max(0.2, self.idle / 4)))
            if self.proc is None:
                continue
            quiet = time.monotonic() - self.last_activity > self.idle
            if quiet and not await has_active_work():
                self.release()
