"""The transfer engine: chunk bookkeeping, resume lookup, verification, publish, recovery, expiry.

Durability contract (reliability rules 2, 4, 5):
  * A chunk is acknowledged only after its bytes are written, F_FULLFSYNC'd and its row committed.
  * A file is published only after the assembled staging file was fully flushed and its SHA-256 matches the
    phone's whole-file hash. Publish = record target in DB -> atomic no-replace rename -> fsync folder -> done.
  * Everything needed to finish or undo an interrupted step is in SQLite, so start-up can reconcile.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import re
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import states as S
from . import storage
from .config import Config, overlaps
from .db import Database
from .names import numbered, sanitize_name

log = logging.getLogger("drop.transfers")

PIECE = 1024 * 1024  # write granularity inside a chunk
TID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class TransferError(Exception):
    """An error with an HTTP status, a stable code, a plain-language message and a next step."""

    def __init__(self, status: int, code: str, message: str, next_step: str = "", **extra):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.next_step = next_step
        self.extra = extra

    def to_dict(self) -> dict:
        d = {"error": self.code, "message": self.message, "next_step": self.next_step}
        d.update(self.extra)
        return d


def chunk_len(size: int, chunk_size: int, idx: int) -> int:
    start = idx * chunk_size
    return max(0, min(chunk_size, size - start))


def num_chunks(size: int, chunk_size: int) -> int:
    return (size + chunk_size - 1) // chunk_size


def to_ranges(indices: list[int]) -> list[list[int]]:
    """[0,1,2,5,6] -> [[0,2],[5,6]] (inclusive)."""
    out: list[list[int]] = []
    for i in sorted(indices):
        if out and out[-1][1] == i - 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


@dataclass
class Stats:
    chunks_ok: int = 0
    chunks_rejected: int = 0
    chunks_duplicate: int = 0
    bytes_ok: int = 0
    files_done: int = 0
    files_already: int = 0


class TransferService:
    def __init__(self, cfg: Config, db: Database, notifier=None, awake=None):
        self.cfg = cfg
        self.db = db
        self.notifier = notifier
        self.awake = awake
        self.stats = Stats()
        self._chunk_locks: dict[tuple[str, int], asyncio.Lock] = {}
        self._verify_tasks: dict[str, asyncio.Task] = {}
        self._publish_lock = asyncio.Lock()
        self._held_lock = asyncio.Lock()
        self._held_backoff: dict[str, tuple[int, float]] = {}  # tid -> (failed tries, next try)

    # ------------------------------------------------------------------ helpers
    def dest_available(self) -> bool:
        return storage.is_mount_available(self.cfg.effective_dest_volume())

    def _staging_dir_for_new(self) -> Path:
        if self.dest_available():
            d = Path(self.cfg.dest_root) / ".drop-staging"
        else:
            d = self.cfg.internal_staging
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _staging_usable(self, staging_path: str | None) -> bool:
        if not staging_path:
            return False
        p = Path(staging_path)
        internal = Path(self.cfg.internal_staging)
        if p.parent == internal:
            return p.parent.exists()
        return self.dest_available() and p.parent.exists()

    @staticmethod
    def _row(conn: sqlite3.Connection, tid: str):
        return conn.execute("SELECT * FROM uploads WHERE transfer_id = ?", (tid,)).fetchone()

    @staticmethod
    def _received(conn: sqlite3.Connection, tid: str) -> list[int]:
        return [r[0] for r in conn.execute("SELECT idx FROM chunks WHERE transfer_id = ? ORDER BY idx", (tid,))]

    def _public(self, conn: sqlite3.Connection, row) -> dict:
        received = self._received(conn, row["transfer_id"])
        received_bytes = sum(chunk_len(row["size"], row["chunk_size"], i) for i in received)
        d = {
            "transfer_id": row["transfer_id"],
            "state": row["state"],
            "name": row["name"],
            "size": row["size"],
            "chunk_size": row["chunk_size"],
            "num_chunks": row["num_chunks"],
            "received": to_ranges(received),
            "received_bytes": received_bytes,
            "reason": row["reason"],
            "held": bool(row["held"]),
        }
        if row["state"] in S.SAFE_STATES:
            d["path"] = row["final_path"]
            d["sha256"] = row["sha256"]
        return d

    def _set_state(self, conn, tid: str, new: str, **fields) -> None:
        row = self._row(conn, tid)
        S.check_transition(row["state"], new)
        fields["state"] = new
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE uploads SET {cols} WHERE transfer_id = ?", (*fields.values(), tid))

    @staticmethod
    def _outstanding(conn, exclude_tid: str) -> int:
        """Bytes still to arrive for other unfinished uploads: space they will need too."""
        total = conn.execute("SELECT COALESCE(SUM(size), 0) FROM uploads WHERE state = ? AND transfer_id != ?",
                             (S.UPLOADING, exclude_tid)).fetchone()[0]
        got = conn.execute("SELECT COALESCE(SUM(c.size), 0) FROM chunks c JOIN uploads u USING (transfer_id)"
                           " WHERE u.state = ? AND u.transfer_id != ?", (S.UPLOADING, exclude_tid)).fetchone()[0]
        return max(0, total - got)

    def _check_space(self, staging_dir: Path, needed: int, conn=None, tid: str = "") -> None:
        free = storage.free_bytes(staging_dir)
        if conn is not None:
            free -= self._outstanding(conn, tid)  # conservative: counts other uploads on any drive
        if free - needed < self.cfg.reserve_bytes:
            raise TransferError(
                507,
                "disk_full",
                f"Not enough space on the Mac: needs {_fmt(needed)}, {_fmt(max(0, free - self.cfg.reserve_bytes))} free.",
                "Free up space on the Mac (or choose another destination), then tap Retry.",
                free_bytes=free,
                needed_bytes=needed,
            )

    # ------------------------------------------------------------------ create / resume
    async def create(self, device_id: str | None, req: dict) -> dict:
        tid = str(req.get("transfer_id") or "")
        if not TID_RE.match(tid):
            raise TransferError(400, "bad_transfer_id", "Invalid transfer ID.", "Update the Drop app.")
        try:
            size = int(req.get("size"))
        except (TypeError, ValueError):
            raise TransferError(400, "bad_size", "Invalid file size.", "Re-share the file.")
        if size < 0 or size > self.cfg.max_file_size:
            raise TransferError(413, "too_large", "File is larger than Drop accepts.", "Send it another way.")
        raw_name = str(req.get("name") or "")[:4096]
        name = sanitize_name(raw_name)
        mtime_ms = req.get("mtime")
        try:
            mtime_ms = int(mtime_ms) if mtime_ms is not None else None
        except (TypeError, ValueError):
            mtime_ms = None
        mime = str(req.get("mime") or "")[:200]
        diagnostic = 1 if req.get("diagnostic") else 0
        retry = bool(req.get("retry"))
        fp = req.get("fingerprint")
        fp = str(fp)[:300] if fp and not diagnostic else None
        try:
            chunk_size = int(req.get("chunk_size") or self.cfg.chunk_size)
        except (TypeError, ValueError):
            chunk_size = self.cfg.chunk_size
        chunk_size = max(self.cfg.min_chunk_size, min(self.cfg.max_chunk_size, chunk_size))

        def _create(conn: sqlite3.Connection):
            t = time.time()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._row(conn, tid)
                adopted = False
                if row is None and fp:
                    # Re-shared file: resume an unfinished upload with the same fingerprint (FR-3).
                    cand = conn.execute(
                        "SELECT * FROM uploads WHERE fingerprint = ? AND size = ? AND state IN (?, ?) "
                        "ORDER BY last_progress_at DESC LIMIT 1",
                        (fp, size, S.UPLOADING, S.FAILED),
                    ).fetchone()
                    if cand is not None:
                        row = cand
                        adopted = True
                if row is not None:
                    if row["size"] != size:
                        conn.execute("COMMIT")
                        raise TransferError(
                            409, "conflict", "This transfer ID belongs to a different file.", "Re-share the file."
                        )
                    cur_tid = row["transfer_id"]
                    if row["state"] in (S.FAILED, S.EXPIRED) and not (retry or adopted):
                        # Report the end state; the phone shows it with a Retry button (rule 10).
                        out = self._public(conn, row)
                        conn.execute("COMMIT")
                        out["adopted"] = False
                        return out
                    if row["state"] in (S.FAILED, S.EXPIRED):
                        # Retry: re-open. Keep verified chunks (failed) if the staging file is still usable.
                        keep = row["state"] == S.FAILED and self._staging_usable(row["staging_path"]) and Path(
                            row["staging_path"]
                        ).exists()
                        if not keep:
                            conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (cur_tid,))
                            self._unlink(row["staging_path"])
                            staging = self._new_staging_path(cur_tid)
                        else:
                            staging = row["staging_path"]
                        self._set_state(
                            conn, cur_tid, S.UPLOADING, reason=None, staging_path=str(staging),
                            last_progress_at=t, mismatch_count=0, publish_target=None,
                        )
                    elif row["state"] == S.UPLOADING:
                        staging = row["staging_path"]
                        if not self._staging_usable(staging) or (
                            self._received(conn, cur_tid) and not Path(staging).exists()
                        ):
                            # Staging vanished (drive unplugged, cleaned up): start this file again safely.
                            conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (cur_tid,))
                            self._unlink(staging)
                            staging = self._new_staging_path(cur_tid)
                            conn.execute(
                                "UPDATE uploads SET staging_path = ?, updated_at = ? WHERE transfer_id = ?",
                                (str(staging), t, cur_tid),
                            )
                    out = self._public(conn, self._row(conn, cur_tid))
                    if row["state"] in (S.UPLOADING, S.FAILED, S.EXPIRED):
                        missing = size - out["received_bytes"]
                        self._check_space(Path(self._row(conn, cur_tid)["staging_path"]).parent, missing, conn, cur_tid)
                    conn.execute("COMMIT")
                    out["adopted"] = adopted
                    return out
                # New upload.
                staging = self._new_staging_path(tid)
                try:
                    self._check_space(staging.parent, size, conn, tid)
                    if not self.dest_available() and self.cfg.missing_drive == "fallback":
                        self._check_space(Path(self.cfg.fallback_root), size, conn, tid)
                except TransferError:
                    self._unlink(str(staging))
                    raise
                n = num_chunks(size, chunk_size)
                conn.execute(
                    "INSERT INTO uploads(transfer_id, name, orig_name, size, mtime_ms, mime, fingerprint, chunk_size,"
                    " num_chunks, state, staging_path, device_id, diagnostic, created_at, updated_at, last_progress_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, name, raw_name, size, mtime_ms, mime, fp, chunk_size, n, S.UPLOADING, str(staging),
                     device_id, diagnostic, t, t, t),
                )
                out = self._public(conn, self._row(conn, tid))
                conn.execute("COMMIT")
                out["adopted"] = False
                return out
            except TransferError:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        try:
            out = await self.db.run(_create)
        except TransferError as e:
            if e.status == 507 and self.notifier:
                self.notifier.failed(name, e.message)  # fail loudly on the Mac too, not only on the phone
            raise
        out["likely_duplicate"] = await self._likely_duplicate(fp, size) if out["state"] == S.UPLOADING else False
        if out.get("adopted"):
            log.info("resume_by_fingerprint", extra={"tid": out["transfer_id"], "requested_tid": tid})
        else:
            log.info("upload_open", extra={"tid": out["transfer_id"], "size": size, "state": out["state"]})
        return out

    async def _likely_duplicate(self, fp: str | None, size: int) -> bool:
        if not fp:
            return False

        def _q(conn):
            row = conn.execute(
                "SELECT final_path FROM uploads WHERE fingerprint = ? AND size = ? AND state IN (?, ?) LIMIT 1",
                (fp, size, S.DONE, S.ALREADY),
            ).fetchone()
            return bool(row and row["final_path"] and os.path.exists(row["final_path"]))

        return await self.db.run(_q)

    def _new_staging_path(self, tid: str) -> Path:
        try:
            p = self._staging_dir_for_new() / f"{tid}.part"
            fd = os.open(p, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
        except OSError as e:
            # A permanent problem the owner must fix (read-only drive, folder without permission): say so on
            # both sides instead of a 500 the phone would retry forever.
            where = Path(self.cfg.dest_root) if self.dest_available() else self.cfg.internal_staging
            log.error("staging_unwritable", extra={"path": str(where), "err": str(e)})
            if self.notifier and not getattr(self, "_unwritable_said", False):
                self._unwritable_said = True
                self.notifier.info(f"Drop can't write to {where} ({e.strerror or e}). "
                                   "Choose another folder in the Drop app.")
            raise TransferError(403, "destination_unwritable", f"The Mac can't save into {where.name or where}.",
                                "On the Mac, choose another folder in the Drop app, then tap Retry.") from e
        self._unwritable_said = False
        return p

    @staticmethod
    def _unlink(path: str | None) -> None:
        if path:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                log.warning("unlink_failed", extra={"path": path, "err": str(e)})

    # ------------------------------------------------------------------ status
    async def get(self, tid: str) -> dict:
        def _g(conn):
            row = self._row(conn, tid)
            return None if row is None else self._public(conn, row)

        out = await self.db.run(_g)
        if out is None:
            raise TransferError(404, "unknown_transfer", "The Mac has no record of this file.", "It will be re-sent.")
        return out

    async def query(self, tids: list[str]) -> dict:
        tids = [t for t in tids if isinstance(t, str) and TID_RE.match(t)][:1000]

        def _q(conn):
            res = {}
            for t in tids:
                row = self._row(conn, t)
                res[t] = None if row is None else self._public(conn, row)
            return res

        return await self.db.run(_q)

    # ------------------------------------------------------------------ chunks
    async def put_chunk(self, tid: str, idx: int, claimed_sha: str, body) -> dict:
        ctx: dict = {}
        try:
            return await self._put_chunk(tid, idx, claimed_sha, body, ctx)
        except Exception:
            if ctx.get("staging"):
                await self._drop_if_orphan(tid, ctx["staging"])
            raise

    async def _drop_if_orphan(self, tid: str, staging: str) -> None:
        """A chunk that was writing while its upload was cancelled, expired or discarded may have re-created the
        staging file (opened with O_CREAT). Delete it if no unfinished upload owns that path any more."""
        def _owned(conn):
            cur = self._row(conn, tid)
            if cur is None or cur["staging_path"] != staging:
                return False
            return not (cur["state"] == S.FAILED and not self._received(conn, tid))

        if not await self.db.run(_owned):
            self._unlink(staging)

    async def _put_chunk(self, tid: str, idx: int, claimed_sha: str, body, ctx: dict) -> dict:
        claimed_sha = (claimed_sha or "").lower()
        if not SHA_RE.match(claimed_sha):
            await _drain(body)
            raise TransferError(400, "missing_checksum", "Chunk checksum missing.", "Update the Drop app.")
        row = await self.db.run(lambda c: self._row(c, tid))
        if row is None:
            await _drain(body)
            raise TransferError(404, "unknown_transfer", "The Mac has no record of this file.", "It will be re-sent.")
        state = row["state"]
        if state == S.EXPIRED:
            await _drain(body)
            raise TransferError(410, "expired", "The Mac removed this partial upload after 7 days.", "Tap Retry.")
        if state != S.UPLOADING:
            await _drain(body)
            if state in (S.VERIFYING, S.DONE, S.ALREADY):
                return {"transfer_id": tid, "idx": idx, "state": state, "duplicate": True}
            raise TransferError(409, "not_uploading", f"Upload is {state}.", "Tap Retry.", state=state)
        if idx < 0 or idx >= row["num_chunks"]:
            await _drain(body)
            raise TransferError(400, "bad_chunk_index", "Chunk index out of range.", "Update the Drop app.")
        expected = chunk_len(row["size"], row["chunk_size"], idx)
        staging = row["staging_path"]
        if not self._staging_usable(staging):
            await _drain(body)
            raise TransferError(503, "staging_unavailable", "The destination drive is not available.",
                                "Drop will continue automatically.")
        if self.awake:
            self.awake.touch()

        lock = self._chunk_locks.setdefault((tid, idx), asyncio.Lock())
        async with lock:
            existing = await self.db.run(
                lambda c: c.execute("SELECT sha256 FROM chunks WHERE transfer_id = ? AND idx = ?", (tid, idx)).fetchone()
            )
            if existing is not None:
                await _drain(body)
                self.stats.chunks_duplicate += 1
                if existing["sha256"] != claimed_sha:
                    raise TransferError(409, "chunk_conflict", "The file changed while it was being sent.",
                                        "Re-share the file.")
                return {"transfer_id": tid, "idx": idx, "state": S.UPLOADING, "duplicate": True}

            offset = idx * row["chunk_size"]
            ctx["staging"] = staging
            try:
                total, digest = await self._write_chunk(staging, offset, expected, body)
            except TransferError:
                raise
            except OSError as e:
                if e.errno in (errno.ENOSPC, errno.EDQUOT):
                    await self._fail(tid, "The Mac's disk is full.", delete_staging=True)
                    raise TransferError(507, "disk_full", "The Mac's disk is full.",
                                        "Free up space on the Mac, then tap Retry.")
                log.error("chunk_write_error", extra={"tid": tid, "idx": idx, "err": str(e)})
                raise TransferError(503, "write_error", "The Mac could not write the file right now.",
                                    "Drop will retry automatically.")
            if total != expected:
                self.stats.chunks_rejected += 1
                raise TransferError(400, "bad_chunk_length", f"Chunk was {total} bytes, expected {expected}.",
                                    "It will be re-sent.")
            if digest != claimed_sha:
                self.stats.chunks_rejected += 1
                log.warning("chunk_checksum_mismatch", extra={"tid": tid, "idx": idx})
                raise TransferError(422, "chunk_checksum_mismatch", "A piece of the file arrived damaged.",
                                    "Only that piece will be re-sent.")

            def _commit(conn):
                t = time.time()
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = self._row(conn, tid)
                    if cur is None or cur["state"] != S.UPLOADING or cur["staging_path"] != staging:
                        conn.execute("ROLLBACK")  # cancelled/reset meanwhile; put_chunk drops an orphaned file
                        return False
                    conn.execute(
                        "INSERT OR IGNORE INTO chunks(transfer_id, idx, sha256, size) VALUES (?,?,?,?)",
                        (tid, idx, digest, total),
                    )
                    conn.execute("UPDATE uploads SET last_progress_at = ?, updated_at = ? WHERE transfer_id = ?",
                                 (t, t, tid))
                    conn.execute("COMMIT")
                    return True
                except Exception:
                    conn.execute("ROLLBACK")
                    raise

            ok = await self.db.run(_commit)
            if not ok:
                raise TransferError(409, "not_uploading", "Upload was cancelled or reset.", "")
            self.stats.chunks_ok += 1
            self.stats.bytes_ok += total
        self._chunk_locks.pop((tid, idx), None)
        return {"transfer_id": tid, "idx": idx, "state": S.UPLOADING, "duplicate": False}

    async def _write_chunk(self, staging: str, offset: int, expected: int, body) -> tuple[int, str]:
        h = hashlib.sha256()
        fd = await asyncio.to_thread(os.open, staging, os.O_WRONLY | os.O_CREAT, 0o600)
        total = 0
        buf = bytearray()
        try:
            async for piece in body:
                if not piece:
                    continue
                total += len(piece)
                if total > expected:
                    # Keep draining is pointless; refuse immediately.
                    raise TransferError(400, "bad_chunk_length", "Chunk is larger than expected.",
                                        "It will be re-sent.")
                buf += piece
                if len(buf) >= PIECE:
                    data = bytes(buf)
                    buf.clear()
                    await asyncio.to_thread(_pwrite_hash, fd, data, offset + total - len(data), h)
            if buf:
                data = bytes(buf)
                await asyncio.to_thread(_pwrite_hash, fd, data, offset + total - len(data), h)
            if total == expected:
                await asyncio.to_thread(storage.full_fsync, fd)
        finally:
            await asyncio.to_thread(os.close, fd)
        return total, h.hexdigest()

    async def _fail(self, tid: str, reason: str, delete_staging: bool = False) -> None:
        def _f(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._row(conn, tid)
                if row is None or row["state"] in S.END_STATES:
                    conn.execute("ROLLBACK")
                    return None
                if delete_staging:
                    conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (tid,))
                self._set_state(conn, tid, S.FAILED, reason=reason, finished_at=time.time())
                conn.execute("COMMIT")
                return row
            except Exception:
                conn.execute("ROLLBACK")
                raise

        row = await self.db.run(_f)
        if row is not None:
            if delete_staging:
                self._unlink(row["staging_path"])
            log.error("upload_failed", extra={"tid": tid, "reason": reason})
            if self.notifier:
                self.notifier.failed(row["name"], reason)

    # ------------------------------------------------------------------ complete / verify / publish
    async def complete(self, tid: str, sha256: str, wait: float | None = None) -> dict:
        sha256 = (sha256 or "").lower()
        if not SHA_RE.match(sha256):
            raise TransferError(400, "missing_checksum", "Whole-file checksum missing.", "Update the Drop app.")

        def _begin(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._row(conn, tid)
                if row is None:
                    conn.execute("ROLLBACK")
                    return ("missing", None)
                st = row["state"]
                if st in (S.DONE, S.ALREADY, S.VERIFYING):
                    # Idempotent repeat, but only for the same content: a different whole-file hash means
                    # another file ended up on this transfer ID and must not be told "done".
                    known = row["sha256"] or row["expected_sha256"]
                    if known and known != sha256:
                        conn.execute("ROLLBACK")
                        return ("conflict", None)
                    conn.execute("ROLLBACK")
                    return (st, self._public(conn, row))
                if st == S.FAILED:
                    conn.execute("ROLLBACK")
                    return (st, self._public(conn, row))
                if st == S.EXPIRED:
                    conn.execute("ROLLBACK")
                    return (st, None)
                received = self._received(conn, tid)
                if len(received) != row["num_chunks"]:
                    pub = self._public(conn, row)
                    conn.execute("ROLLBACK")
                    return ("incomplete", pub)
                self._set_state(conn, tid, S.VERIFYING, expected_sha256=sha256)
                conn.execute("COMMIT")
                return ("started", None)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        status, pub = await self.db.run(_begin)
        if status == "missing":
            raise TransferError(404, "unknown_transfer", "The Mac has no record of this file.", "It will be re-sent.")
        if status == S.EXPIRED:
            raise TransferError(410, "expired", "The Mac removed this partial upload after 7 days.", "Tap Retry.")
        if status == "incomplete":
            raise TransferError(409, "missing_chunks", "The Mac is still missing parts of this file.",
                                "They will be re-sent.", received=pub["received"])
        if status == "conflict":
            raise TransferError(409, "sha_conflict", "The Mac holds different content under this transfer.",
                                "Drop sends the file again as a new transfer.")
        if status == S.FAILED:
            raise self._failed_error(pub)
        if status in (S.DONE, S.ALREADY):
            return pub
        task = self._verify_tasks.get(tid)
        if task is None or task.done():
            task = asyncio.create_task(self._verify_and_publish(tid))
            self._verify_tasks[tid] = task
        try:
            await asyncio.wait_for(asyncio.shield(task), self.cfg.complete_wait if wait is None else wait)
        except asyncio.TimeoutError:
            pass
        out = await self.get(tid)
        if out["state"] == S.FAILED:
            raise self._failed_error(out)
        if out["state"] == S.UPLOADING and out.get("reason") == "hash_mismatch":
            raise TransferError(409, "hash_mismatch", "The whole-file check failed; the file will be re-sent.",
                                "Nothing to do; Drop re-sends automatically.", received=out["received"])
        return out

    @staticmethod
    def _failed_error(pub: dict) -> TransferError:
        # Never a 200: a failed file must not look like a finished one to any client.
        return TransferError(409, "failed", pub.get("reason") or "The Mac could not save this file.", "Tap Retry.")

    async def _verify_and_publish(self, tid: str) -> None:
        try:
            await self._verify_and_publish_inner(tid)
        except Exception as e:  # never leave a file stuck in verifying silently
            log.exception("verify_crash", extra={"tid": tid})
            if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                await self._fail(tid, "Not enough space on the destination drive. Free up space, then tap Retry.")
            else:
                await self._fail(tid, f"Internal error while saving: {e}")
        finally:
            self._verify_tasks.pop(tid, None)

    async def _verify_and_publish_inner(self, tid: str) -> None:
        row = await self.db.run(lambda c: self._row(c, tid))
        if row is None or row["state"] != S.VERIFYING:
            return
        staging = Path(row["staging_path"])
        if not staging.exists():
            await self._reset_to_uploading(tid, "staging_missing")
            return
        if row["size"] == 0 and staging.stat().st_size != 0:
            await asyncio.to_thread(os.truncate, staging, 0)
        # Make sure everything (incl. a 0-byte file) is on disk, then hash what is actually on disk.
        await asyncio.to_thread(storage.fsync_path, staging)
        if staging.stat().st_size != row["size"]:
            await asyncio.to_thread(os.truncate, staging, row["size"])
            await asyncio.to_thread(storage.fsync_path, staging)
        actual = await asyncio.to_thread(storage.sha256_file, staging)
        if actual != row["expected_sha256"]:
            log.warning("whole_file_mismatch", extra={"tid": tid})
            if row["mismatch_count"] + 1 >= 3:
                await self._fail(tid, "The file kept arriving different from the phone's copy.", delete_staging=True)
            else:
                await self._reset_to_uploading(tid, "hash_mismatch", bump=True)
            return
        await self._publish(tid, actual)

    async def _reset_to_uploading(self, tid: str, reason: str, bump: bool = False) -> None:
        def _r(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._row(conn, tid)
                conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (tid,))
                self._set_state(conn, tid, S.UPLOADING, reason=reason,
                                mismatch_count=row["mismatch_count"] + (1 if bump else 0),
                                expected_sha256=None, publish_target=None, last_progress_at=time.time())
                conn.execute("COMMIT")
                return row
            except Exception:
                conn.execute("ROLLBACK")
                raise

        row = await self.db.run(_r)
        if row and row["staging_path"]:
            self._unlink(row["staging_path"])

    def _target_root(self) -> tuple[Path | None, bool]:
        """Returns (root, held). root None + held True means keep on internal disk."""
        if self.dest_available():
            return Path(self.cfg.dest_root), False
        if self.cfg.missing_drive == "fallback":
            return Path(self.cfg.fallback_root), False
        return None, True

    async def _publish(self, tid: str, sha: str) -> None:
        async with self._publish_lock:
            row = await self.db.run(lambda c: self._row(c, tid))
            staging = Path(row["staging_path"])
            if row["diagnostic"]:
                # Speed-test upload from the diagnostics page: verified, then discarded (never published).
                await self._finish(tid, S.DONE, "", sha, staging, index=False, quiet=True)
                return
            # Duplicate detection (FR-18): same content already delivered by Drop and still present.
            dup = await self.db.run(
                lambda c: c.execute("SELECT path, size FROM delivered WHERE sha256 = ?", (sha,)).fetchone()
            )
            if dup is not None and os.path.isfile(dup["path"]) and os.path.getsize(dup["path"]) == row["size"] and \
                    await asyncio.to_thread(storage.sha256_file, Path(dup["path"])) == sha:
                # Re-hashed: a Mac copy edited in place (same size) no longer counts as "already on Mac".
                await self._finish(tid, S.ALREADY, dup["path"], sha, staging, index=False)
                return
            root, held = self._target_root()
            if held:
                held_dir = Path(self.cfg.held_dir)
                await asyncio.to_thread(held_dir.mkdir, parents=True, exist_ok=True)
                target = held_dir / f"{tid}.held"
                if staging != target:
                    await self._move_into(staging, target, sha, row)
                await self.db.run(self._mark_held, tid, str(target), sha)
                log.info("held_until_drive_returns", extra={"tid": tid})
                if self.notifier:
                    self.notifier.held(row["name"])
                return
            final = await self._place(row, staging, root, sha)
            if final is None:
                return
            kind, path = final
            await self._finish(tid, kind, path, sha, None, index=(kind == S.DONE))

    def _mark_held(self, conn, tid: str, path: str, sha: str) -> None:
        t = time.time()
        conn.execute("BEGIN IMMEDIATE")
        try:
            self._set_state(conn, tid, S.DONE, held=1, staging_path=path, sha256=sha, final_path=None,
                            finished_at=t, reason="Held on the Mac until the destination drive returns.")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        self.stats.files_done += 1

    async def _place(self, row, src: Path, root: Path, sha: str):
        """Publish src into root/YYYY-MM-DD/ (or root/ without day folders), never overwriting.
        Returns (state, path)."""
        tid = row["transfer_id"]
        # The day it was received: a held file published days later still goes into that day's folder.
        held_at = row["finished_at"] if "held" in row.keys() and row["held"] else None
        day = time.strftime("%Y-%m-%d", time.localtime(held_at or time.time()))
        folder = root / day if self.cfg.day_folders else root
        await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        if row["mtime_ms"]:
            mt = row["mtime_ms"] / 1000.0
            if 315532800 < mt < time.time() + 86400:  # after 1980, not in the future
                await asyncio.to_thread(os.utime, src, (time.time(), mt))
        cross = not storage.same_volume(src, folder)
        if cross:
            # Staged on the internal disk, destination is another drive: copy to a temp name on the
            # destination drive, flush, verify again, then rename (reliability principle 4).
            tmp_dir = root / ".drop-staging"
            await asyncio.to_thread(tmp_dir.mkdir, parents=True, exist_ok=True)
            tmp = tmp_dir / f"{tid}.copy"
            self._unlink(str(tmp))
            if storage.free_bytes(tmp_dir) - row["size"] < self.cfg.reserve_bytes:
                raise OSError(errno.ENOSPC, "Not enough space on the destination drive")
            copied_sha = await asyncio.to_thread(storage.copy_file_synced, src, tmp)
            if copied_sha != sha:
                self._unlink(str(tmp))
                raise OSError(errno.EIO, "copy to destination drive did not verify")
            if row["mtime_ms"]:
                mt = row["mtime_ms"] / 1000.0
                if 315532800 < mt < time.time() + 86400:
                    await asyncio.to_thread(os.utime, tmp, (time.time(), mt))
            src_for_rename = tmp
        else:
            src_for_rename = src
        n = 1
        while True:
            name = numbered(row["name"], n)
            target = folder / name
            if os.path.lexists(target):
                # Same name: identical content means it's already there; different content gets "(n)".
                if os.path.isfile(target) and os.path.getsize(target) == row["size"]:
                    existing_sha = await asyncio.to_thread(storage.sha256_file, target)
                    if existing_sha == sha:
                        # The verified copy is redundant: an identical file is already there.
                        if cross:
                            self._unlink(str(src_for_rename))
                        self._unlink(str(src))
                        return (S.ALREADY, str(target))
                n += 1
                continue
            await self.db.run(
                lambda c: c.execute("UPDATE uploads SET publish_target = ?, updated_at = ? WHERE transfer_id = ?",
                                    (str(target), time.time(), tid))
            )
            try:
                await asyncio.to_thread(storage.rename_no_replace, src_for_rename, target)
            except FileExistsError:
                n += 1
                continue
            await asyncio.to_thread(storage.fsync_dir, folder)
            if cross:
                self._unlink(str(src))
            return (S.DONE, str(target))

    async def _move_into(self, src: Path, dst: Path, sha: str, row) -> None:
        if storage.same_volume(src, dst.parent):
            await asyncio.to_thread(os.replace, src, dst)
            await asyncio.to_thread(storage.fsync_dir, dst.parent)
        else:
            self._unlink(str(dst))
            copied = await asyncio.to_thread(storage.copy_file_synced, src, dst)
            if copied != sha:
                self._unlink(str(dst))
                raise OSError(errno.EIO, "copy to internal disk did not verify")
            await asyncio.to_thread(storage.fsync_dir, dst.parent)
            self._unlink(str(src))

    async def _finish(self, tid: str, state: str, path: str, sha: str, staging_to_delete: Path | None,
                      index: bool, quiet: bool = False) -> None:
        def _f(conn):
            t = time.time()
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._row(conn, tid)
                self._set_state(conn, tid, state, final_path=path, sha256=sha, finished_at=t, held=0,
                                reason=None, publish_target=None)
                if index:
                    conn.execute(
                        "INSERT OR REPLACE INTO delivered(sha256, path, size, delivered_at) VALUES (?,?,?,?)",
                        (sha, path, row["size"], t),
                    )
                conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (tid,))
                conn.execute("COMMIT")
                return row
            except Exception:
                conn.execute("ROLLBACK")
                raise

        row = await self.db.run(_f)
        if staging_to_delete is not None:
            self._unlink(str(staging_to_delete))
        if state == S.DONE:
            self.stats.files_done += 1
        else:
            self.stats.files_already += 1
        log.info("file_" + state, extra={"tid": tid, "path": path, "size": row["size"]})
        if self.notifier and not quiet:
            self.notifier.saved(row["name"], path, already=(state == S.ALREADY))

    # ------------------------------------------------------------------ cancel
    async def cancel(self, tid: str) -> dict:
        def _c(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._row(conn, tid)
                if row is None:
                    conn.execute("ROLLBACK")
                    return {"transfer_id": tid, "state": "cancelled"}
                if row["state"] in S.SAFE_STATES and not row["held"]:
                    pub = self._public(conn, row)
                    conn.execute("ROLLBACK")
                    return pub
                if row["state"] == S.VERIFYING or (row["state"] == S.DONE and row["held"]):
                    pub = self._public(conn, row)
                    conn.execute("ROLLBACK")
                    return pub
                conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (tid,))
                conn.execute("DELETE FROM uploads WHERE transfer_id = ?", (tid,))
                conn.execute("COMMIT")
                return {"transfer_id": tid, "state": "cancelled", "_staging": row["staging_path"]}
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        out = await self.db.run(_c)
        staging = out.pop("_staging", None)
        if staging:
            self._unlink(staging)
            log.info("upload_cancelled", extra={"tid": tid})
        return out

    # ------------------------------------------------------------------ recovery & housekeeping
    async def recover(self) -> dict:
        """Reconcile SQLite with staging after a start-up (reliability principle 9)."""
        report = {"reset": 0, "reverify": 0, "finished_publish": 0, "orphans_removed": 0, "held_published": 0}

        def _load(conn):
            return [dict(r) for r in conn.execute("SELECT * FROM uploads WHERE state IN (?, ?)",
                                                  (S.UPLOADING, S.VERIFYING))]

        rows = await self.db.run(_load)
        for row in rows:
            tid = row["transfer_id"]
            staging = row["staging_path"]
            if row["state"] == S.VERIFYING:
                target = row["publish_target"]
                if target and os.path.exists(target) and (not staging or not os.path.exists(staging) or
                                                          Path(staging).suffix == ".copy"):
                    sha = await asyncio.to_thread(storage.sha256_file, Path(target))
                    if sha == row["expected_sha256"]:
                        await self._finish(tid, S.DONE, target, sha, None, index=True)
                        report["finished_publish"] += 1
                        continue
                if target and os.path.exists(target) and staging and os.path.exists(staging):
                    sha = await asyncio.to_thread(storage.sha256_file, Path(target))
                    if sha == row["expected_sha256"]:
                        # Cross-drive publish finished the rename but not the clean-up.
                        await self._finish(tid, S.DONE, target, sha, Path(staging), index=True)
                        report["finished_publish"] += 1
                        continue
                if staging and os.path.exists(staging):
                    self._verify_tasks[tid] = asyncio.create_task(self._verify_and_publish(tid))
                    report["reverify"] += 1
                else:
                    await self._reset_to_uploading(tid, "staging_missing")
                    report["reset"] += 1
            else:
                if staging and not os.path.exists(staging):
                    has_chunks = await self.db.run(
                        lambda c: c.execute("SELECT 1 FROM chunks WHERE transfer_id = ? LIMIT 1", (tid,)).fetchone()
                    )
                    if has_chunks and self._staging_usable(staging):
                        await self.db.run(
                            lambda c: c.execute("DELETE FROM chunks WHERE transfer_id = ?", (tid,))
                        )
                        report["reset"] += 1
        report["orphans_removed"] = await self._remove_orphans()
        report["held_published"] = await self.publish_held()
        log.info("recovery", extra=report)
        return report

    async def _remove_orphans(self) -> int:
        def _known(conn):
            paths = set()
            for r in conn.execute("SELECT staging_path FROM uploads WHERE staging_path IS NOT NULL"):
                paths.add(os.path.realpath(r[0]))
            return paths

        known = await self.db.run(_known)
        removed = 0
        dirs = [Path(self.cfg.internal_staging), Path(self.cfg.held_dir)]
        if self.dest_available():
            dirs.append(Path(self.cfg.dest_root) / ".drop-staging")
        if Path(self.cfg.fallback_root) != Path(self.cfg.dest_root):
            dirs.append(Path(self.cfg.fallback_root) / ".drop-staging")
        for d in dirs:
            if not d.is_dir():
                continue
            # Never clean a folder that received files are saved into (a hand-edited dest_root pointing at
            # Drop's own staging or held folder): those files are not staging files.
            if any(overlaps(d, r) for r in (self.cfg.dest_root, self.cfg.fallback_root)) \
                    and d.name != ".drop-staging":
                log.error("orphan_sweep_skipped", extra={"dir": str(d)})
                continue
            for p in d.iterdir():
                if p.is_file() and os.path.realpath(p) not in known:
                    # In-flight verify tasks (.copy temp files) are protected by their upload's state.
                    if p.suffix == ".copy":
                        tid = p.stem
                        busy = tid in self._verify_tasks
                        if busy:
                            continue
                    self._unlink(str(p))
                    removed += 1
        return removed

    async def publish_held(self) -> int:
        # Called from both the housekeeping loop and the drive watcher: one at a time.
        async with self._held_lock:
            return await self._publish_held()

    async def _publish_held(self) -> int:
        if not self.dest_available():
            return 0
        rows = await self.db.run(
            lambda c: [dict(r) for r in c.execute("SELECT * FROM uploads WHERE state = ? AND held = 1", (S.DONE,))]
        )
        count = 0
        now = time.time()
        for row in rows:
            tid = row["transfer_id"]
            tries, next_at = self._held_backoff.get(tid, (0, 0.0))
            if now < next_at:
                continue
            try:
                src = Path(row["staging_path"])
                if not src.exists():
                    # A crash after the move but before the row update: the recorded target holds the file.
                    target = row["publish_target"]
                    if target and os.path.isfile(target) and \
                            await asyncio.to_thread(storage.sha256_file, Path(target)) == row["sha256"]:
                        kind, path = S.DONE, target
                    else:
                        raise OSError(f"the held copy is missing ({src})")
                else:
                    async with self._publish_lock:
                        kind, path = await self._place(row, src, Path(self.cfg.dest_root), row["sha256"])
            except Exception as e:
                # One file that can't move (drive full, read-only, copy did not verify) must not stop the
                # others, must be said once, and must not be re-copied every 5 seconds.
                self._held_backoff[tid] = (tries + 1, now + min(3600.0, 30.0 * 2 ** tries))
                log.exception("held_publish_failed", extra={"tid": tid})
                if tries == 0 and self.notifier:
                    self.notifier.info(f"{row['name']} is safe on the Mac but could not be moved to the drive "
                                       f"({getattr(e, 'strerror', None) or e}). Drop keeps trying.")
                continue
            self._held_backoff.pop(tid, None)

            def _upd(conn, tid=row["transfer_id"], path=path, sha=row["sha256"], size=row["size"], kind=kind):
                t = time.time()
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("UPDATE uploads SET held = 0, final_path = ?, reason = NULL, updated_at = ?,"
                             " staging_path = NULL WHERE transfer_id = ?", (path, t, tid))
                if kind == S.DONE:
                    conn.execute("INSERT OR REPLACE INTO delivered(sha256, path, size, delivered_at) VALUES (?,?,?,?)",
                                 (sha, path, size, t))
                conn.execute("COMMIT")

            await self.db.run(_upd)
            count += 1
            log.info("held_published", extra={"tid": row["transfer_id"], "path": path})
        if count and self.notifier:
            self.notifier.info(f"{count} held file(s) moved to the destination drive.")
        return count

    async def expire_sweep(self) -> int:
        """Remove partial uploads with no progress for `expiry_seconds` (reliability principle 10)."""
        cutoff = time.time() - self.cfg.expiry_seconds

        expired_names: list[str] = []

        def _e(conn):
            out = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT transfer_id, staging_path, state, name, diagnostic FROM uploads"
                    " WHERE state IN (?, ?) AND last_progress_at < ?",
                    (S.UPLOADING, S.FAILED, cutoff),
                ).fetchall()
                for r in rows:
                    if r["transfer_id"] in self._verify_tasks:
                        continue
                    conn.execute("DELETE FROM chunks WHERE transfer_id = ?", (r["transfer_id"],))
                    if r["state"] == S.UPLOADING:
                        self._set_state(conn, r["transfer_id"], S.EXPIRED, reason="No progress for 7 days.",
                                        finished_at=time.time())
                        if not r["diagnostic"]:
                            expired_names.append(r["name"])
                    else:
                        conn.execute("UPDATE uploads SET staging_path = NULL WHERE transfer_id = ?",
                                     (r["transfer_id"],))
                    out.append(r["staging_path"])
                # Prune old finished rows (the duplicate index in `delivered` is kept).
                conn.execute("DELETE FROM uploads WHERE state IN (?, ?, ?, ?) AND held = 0 AND finished_at < ?",
                             (S.DONE, S.ALREADY, S.EXPIRED, S.FAILED, time.time() - self.cfg.history_seconds))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
            return out

        paths = await self.db.run(_e)
        for p in paths:
            self._unlink(p)
        if paths:
            log.info("expired", extra={"count": len(paths)})
        if expired_names and self.notifier:
            what = expired_names[0] if len(expired_names) == 1 else f"{len(expired_names)} unfinished files"
            self.notifier.failed(what, "Removed after 7 days without progress. Tap Retry in Drop on the phone.")
        return len(paths)

    async def held_count(self) -> int:
        return await self.db.run(
            lambda c: c.execute("SELECT COUNT(*) FROM uploads WHERE state = ? AND held = 1", (S.DONE,)).fetchone()[0]
        )

    async def active_count(self) -> int:
        return await self.db.run(
            lambda c: c.execute("SELECT COUNT(*) FROM uploads WHERE state IN (?, ?)", (S.UPLOADING, S.VERIFYING))
            .fetchone()[0]
        )


def _pwrite_hash(fd: int, data: bytes, offset: int, h) -> None:
    view = memoryview(data)
    written = 0
    while written < len(data):
        written += os.pwrite(fd, view[written:], offset + written)
    h.update(data)


async def _drain(body) -> int:
    n = 0
    try:
        async for piece in body:
            n += len(piece)
    except Exception:
        pass
    return n


def _fmt(n: int) -> str:
    x = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if x < 1024 or unit == "TB":
            return f"{x:.0f} {unit}" if unit == "B" else f"{x:.1f} {unit}"
        x /= 1024
    return f"{n} B"


def new_transfer_id() -> str:
    return uuid.uuid4().hex
