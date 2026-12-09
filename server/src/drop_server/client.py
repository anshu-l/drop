"""A Python client that speaks the real Drop protocol, the same way the phone app does.

Used by the end-to-end fault-injection harness (tests/e2e) and by scripts/bench. Requires httpx (dev group).
Algorithm (mirrors web/js/engine.js):
  open/resume (POST /uploads) -> read the file sequentially, hashing every slice (also already-held ones)
  -> send missing chunks with their SHA-256, up to `parallel` in flight -> POST /complete with the whole-file
  SHA-256 -> poll until done/already_on_mac.
"""

from __future__ import annotations

import gc
import hashlib
import os
import random
import threading
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field

import httpx

MiB = 1024 * 1024


# ----------------------------------------------------------------------------- sources
class Source:
    name: str
    size: int
    mtime_ms: int | None = None

    def read(self, offset: int, n: int) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError


class FileSource(Source):
    def __init__(self, path: str, name: str | None = None):
        self.path = path
        self.name = name or os.path.basename(path)
        st = os.stat(path)
        self.size = st.st_size
        self.mtime_ms = int(st.st_mtime * 1000)
        self._local = threading.local()

    def read(self, offset: int, n: int) -> bytes:
        fh = getattr(self._local, "fh", None)
        if fh is None:
            fh = self._local.fh = open(self.path, "rb")
        fh.seek(offset)
        return fh.read(n)


class BytesSource(Source):
    def __init__(self, data: bytes, name: str, mtime_ms: int | None = None):
        self.data = data
        self.name = name
        self.size = len(data)
        self.mtime_ms = mtime_ms

    def read(self, offset: int, n: int) -> bytes:
        return self.data[offset:offset + n]


class GeneratedSource(Source):
    """Deterministic pseudo-random content of any size without storing it (for multi-GB tests)."""

    BLOCK = MiB

    def __init__(self, size: int, seed: int = 1, name: str = "generated.bin"):
        self.size = size
        self.seed = seed
        self.name = name
        self.mtime_ms = 1_700_000_000_000

    def _block(self, i: int) -> bytes:
        return random.Random(self.seed * 1_000_003 + i).randbytes(self.BLOCK)

    def read(self, offset: int, n: int) -> bytes:
        n = max(0, min(n, self.size - offset))
        out = bytearray()
        while n > 0:
            b, o = divmod(offset, self.BLOCK)
            blk = self._block(b)
            take = min(n, self.BLOCK - o)
            out += blk[o:o + take]
            offset += take
            n -= take
        return bytes(out)

    def sha256(self) -> str:
        h = hashlib.sha256()
        off = 0
        while off < self.size:
            d = self.read(off, 8 * MiB)
            h.update(d)
            off += len(d)
        return h.hexdigest()


def fingerprint(src: Source) -> str:
    """name + size + SHA-256 of the first and last 1 MiB. mtime is deliberately NOT part of it, because
    Android may report the share time as lastModified (see docs/decisions.md D-012)."""
    h = hashlib.sha256()
    h.update(src.read(0, MiB))
    if src.size > MiB:
        h.update(src.read(max(MiB, src.size - MiB), MiB))
    return f"v1:{src.size}:{h.hexdigest()}:{hashlib.sha256(src.name.encode()).hexdigest()[:16]}"


# ----------------------------------------------------------------------------- errors
class Temporary(Exception):
    pass


class Permanent(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(f"{status} {body}")
        self.status = status
        self.body = body


@dataclass
class Result:
    transfer_id: str
    state: str
    path: str | None
    sha256: str
    chunks_sent: int = 0
    chunks_resent: int = 0
    chunks_skipped: int = 0
    bytes_sent: int = 0
    seconds: float = 0.0
    adopted: bool = False
    events: list = field(default_factory=list)


# ----------------------------------------------------------------------------- client
class DropClient:
    def __init__(self, base_url: str, token: str | None = None, verify=True, timeout: float = 60.0):
        self.base = base_url.rstrip("/")
        self.token = token
        self.http = httpx.Client(base_url=self.base, verify=verify, timeout=timeout,
                                 limits=httpx.Limits(max_connections=32, max_keepalive_connections=16))

    def close(self):
        self.http.close()

    def _h(self, extra: dict | None = None) -> dict:
        h = {}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        if extra:
            h.update(extra)
        return h

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self.http.request(method, "/api/v1" + path, headers=self._h(kw.pop("headers", None)), **kw)
        except (httpx.TransportError, httpx.TimeoutException) as e:
            raise Temporary(str(e)) from e
        if r.status_code >= 500 and r.status_code != 507:
            raise Temporary(f"{r.status_code} {r.text[:200]}")
        return r

    @staticmethod
    def _json(r: httpx.Response) -> dict:
        try:
            return r.json()
        except Exception:
            return {"raw": r.text[:200]}

    # API calls
    def health(self) -> dict:
        return self._json(self._req("GET", "/health"))

    def pair(self, code: str, device_name: str = "e2e") -> str:
        r = self._req("POST", "/pair", json={"code": code, "device_name": device_name})
        if r.status_code != 200:
            raise Permanent(r.status_code, self._json(r))
        self.token = r.json()["token"]
        return self.token

    def status(self) -> dict:
        return self._json(self._req("GET", "/status"))

    def create(self, src: Source, transfer_id: str, chunk_size: int, retry: bool = False) -> dict:
        r = self._req("POST", "/uploads", json={"retry": retry,
            "transfer_id": transfer_id, "name": src.name, "size": src.size, "mtime": src.mtime_ms,
            "mime": "application/octet-stream", "fingerprint": fingerprint(src), "chunk_size": chunk_size,
        })
        if r.status_code != 200:
            raise Permanent(r.status_code, self._json(r))
        return r.json()

    def put_chunk(self, tid: str, idx: int, data: bytes, sha: str | None = None) -> httpx.Response:
        sha = sha or hashlib.sha256(data).hexdigest()
        return self._req("PUT", f"/uploads/{tid}/chunks/{idx}", content=data,
                         headers={"X-Chunk-SHA256": sha, "Content-Type": "application/octet-stream"})

    def complete(self, tid: str, sha: str) -> httpx.Response:
        return self._req("POST", f"/uploads/{tid}/complete", json={"sha256": sha})

    def get(self, tid: str) -> httpx.Response:
        return self._req("GET", f"/uploads/{tid}")

    def cancel(self, tid: str) -> httpx.Response:
        return self._req("DELETE", f"/uploads/{tid}")

    # ------------------------------------------------------------------ full upload
    def upload(self, src: Source, transfer_id: str | None = None, chunk_size: int = 8 * MiB, parallel: int = 4,
               corrupt: set[int] | None = None, duplicate: set[int] | None = None, max_attempts: int = 200,
               backoff_cap: float = 2.0, stop_after_chunks: int | None = None, deadline: float = 3600,
               retry: bool = False) -> Result:
        """Upload with automatic resume. Raises Permanent on permanent errors."""
        tid = transfer_id or uuid.uuid4().hex
        corrupt = set(corrupt or ())
        duplicate = set(duplicate or ())
        res = Result(transfer_id=tid, state="queued", path=None, sha256="")
        t0 = time.monotonic()
        attempt = 0
        sent_once: set[int] = set()
        while True:
            attempt += 1
            if attempt > max_attempts or time.monotonic() - t0 > deadline:
                raise TimeoutError(f"gave up after {attempt} attempts")
            try:
                out = self._upload_once(src, res, chunk_size, parallel, corrupt, duplicate, sent_once,
                                        stop_after_chunks, retry)
                res.seconds = time.monotonic() - t0
                return out
            except Temporary as e:
                res.events.append(("paused", str(e)[:120]))
                time.sleep(min(backoff_cap, 0.05 * (2 ** min(attempt, 6))) * (0.5 + random.random()))
            except _Restart as e:
                res.events.append(("restart", str(e)))

    def _upload_once(self, src, res: Result, chunk_size, parallel, corrupt, duplicate, sent_once, stop_after,
                     retry=False):
        info = self.create(src, res.transfer_id, chunk_size, retry=retry)
        if info.get("adopted"):
            res.adopted = True
            res.transfer_id = info["transfer_id"]
        tid = res.transfer_id
        state = info["state"]
        if state in ("done", "already_on_mac"):
            res.state, res.path, res.sha256 = state, info.get("path"), info.get("sha256", "")
            return res
        if state == "verifying":
            return self._poll(res)
        if state in ("failed", "expired"):
            res.state = state
            raise Permanent(200, info)
        cs = info["chunk_size"]
        n = info["num_chunks"]
        have = set()
        for a, b in info["received"]:
            have.update(range(a, b + 1))
        full = hashlib.sha256()
        errors: list[BaseException] = []
        sent_now = 0
        with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
            inflight = set()
            for idx in range(n):
                data = src.read(idx * cs, min(cs, src.size - idx * cs))
                full.update(data)
                if idx in have:
                    res.chunks_skipped += 1
                    continue
                while len(inflight) >= parallel:
                    done, inflight = wait(inflight, return_when=FIRST_COMPLETED)
                    for f in done:
                        if f.exception():
                            errors.append(f.exception())
                if errors:
                    break
                if stop_after is not None and sent_now >= stop_after:
                    raise Temporary("stopped by test")
                inflight.add(pool.submit(self._send_chunk, tid, idx, data, res, corrupt, duplicate, sent_once))
                sent_now += 1
                del data
                if sent_now % 4 == 0:
                    # httpx request/response objects form reference cycles that pin each chunk's buffer until
                    # the cyclic GC runs (it counts objects, not bytes). Collect regularly to keep memory flat.
                    gc.collect()
            for f in inflight:
                if f.exception():
                    errors.append(f.exception())
        if errors:
            for e in errors:
                if isinstance(e, Permanent):
                    raise e
            raise errors[0] if isinstance(errors[0], (Temporary, _Restart)) else Temporary(str(errors[0]))
        res.sha256 = full.hexdigest()
        r = self.complete(tid, res.sha256)
        body = self._json(r)
        if r.status_code == 200:
            if body["state"] == "verifying":
                return self._poll(res)
            if body["state"] == "uploading":
                raise _Restart("still uploading")
            res.state, res.path = body["state"], body.get("path")
            if res.state == "failed":
                raise Permanent(200, body)
            return res
        if r.status_code == 409 and body.get("error") in ("hash_mismatch", "missing_chunks", "not_uploading"):
            raise _Restart(body.get("error", "conflict"))
        raise Permanent(r.status_code, body)

    def _poll(self, res: Result) -> Result:
        for _ in range(3600):
            r = self.get(res.transfer_id)
            body = self._json(r)
            if r.status_code != 200:
                raise Permanent(r.status_code, body)
            if body["state"] in ("done", "already_on_mac"):
                res.state, res.path = body["state"], body.get("path")
                res.sha256 = body.get("sha256") or res.sha256
                return res
            if body["state"] == "failed":
                raise Permanent(200, body)
            if body["state"] == "uploading":
                raise _Restart("reset by server")
            time.sleep(0.2)
        raise Temporary("verification timeout")

    def _send_chunk(self, tid, idx, data, res: Result, corrupt, duplicate, sent_once):
        tries = 0
        while True:
            tries += 1
            payload = data
            if idx in corrupt:
                corrupt.discard(idx)
                b = bytearray(data)
                if b:
                    b[len(b) // 2] ^= 0xFF
                payload = bytes(b)
            with _lock:  # count every attempt, including ones the network then kills
                res.chunks_sent += 1
                res.bytes_sent += len(payload)
                if idx in sent_once:
                    res.chunks_resent += 1
                sent_once.add(idx)
            r = self.put_chunk(tid, idx, payload, hashlib.sha256(data).hexdigest())
            if r.status_code == 200:
                if idx in duplicate:
                    duplicate.discard(idx)
                    continue  # send the very same chunk again on purpose
                return
            body = self._json(r)
            if r.status_code in (422, 400) and tries < 5:
                continue  # damaged in transit: re-send only this chunk
            if r.status_code in (404, 410):
                raise Permanent(r.status_code, body)
            if r.status_code == 409:
                raise _Restart(body.get("error", "conflict"))
            raise Permanent(r.status_code, body)


class _Restart(Exception):
    pass


_lock = threading.Lock()
