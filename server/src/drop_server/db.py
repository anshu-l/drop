"""SQLite state store. WAL + synchronous=FULL + fullfsync so a committed row survives power loss.

All access from the async server goes through one dedicated thread (Database.run) so writes are serialised
and the event loop never blocks on an fsync. The CLI (pairing) opens its own short-lived connection; WAL and
busy_timeout make that safe while the server runs.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCHEMA_VERSION = 1

MIGRATIONS: dict[int, str] = {
    1: """
    CREATE TABLE IF NOT EXISTS uploads(
        transfer_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        orig_name TEXT,
        size INTEGER NOT NULL,
        mtime_ms INTEGER,
        mime TEXT,
        fingerprint TEXT,
        chunk_size INTEGER NOT NULL,
        num_chunks INTEGER NOT NULL,
        state TEXT NOT NULL,
        reason TEXT,
        staging_path TEXT,
        expected_sha256 TEXT,
        sha256 TEXT,
        final_path TEXT,
        publish_target TEXT,
        held INTEGER NOT NULL DEFAULT 0,
        mismatch_count INTEGER NOT NULL DEFAULT 0,
        device_id TEXT,
        diagnostic INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        last_progress_at REAL NOT NULL,
        finished_at REAL
    );
    CREATE INDEX IF NOT EXISTS uploads_fingerprint ON uploads(fingerprint);
    CREATE INDEX IF NOT EXISTS uploads_state ON uploads(state);
    CREATE TABLE IF NOT EXISTS chunks(
        transfer_id TEXT NOT NULL,
        idx INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        size INTEGER NOT NULL,
        PRIMARY KEY(transfer_id, idx)
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS delivered(
        sha256 TEXT PRIMARY KEY,
        path TEXT NOT NULL,
        size INTEGER NOT NULL,
        delivered_at REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS devices(
        id TEXT PRIMARY KEY,
        name TEXT,
        token_hash TEXT NOT NULL UNIQUE,
        created_at REAL NOT NULL,
        last_seen REAL,
        revoked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS pair_codes(
        code_hash TEXT PRIMARY KEY,
        expires_at REAL NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        used INTEGER NOT NULL DEFAULT 0
    );
    """,
}


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("PRAGMA fullfsync=ON")
    conn.execute("PRAGMA checkpoint_fullfsync=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for version in sorted(MIGRATIONS):
        if version > current:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in MIGRATIONS[version].split(";"):
                    if stmt.strip():
                        conn.execute(stmt)
                conn.execute(f"PRAGMA user_version={version}")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="drop-db")
        self.conn = self._pool.submit(connect, path).result()

    async def run(self, fn, *args):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._pool, fn, self.conn, *args)

    def run_sync(self, fn, *args):
        return self._pool.submit(fn, self.conn, *args).result()

    def close(self) -> None:
        def _close(conn):
            conn.close()

        try:
            self._pool.submit(_close, self.conn).result()
        finally:
            self._pool.shutdown(wait=True)


def now() -> float:
    return time.time()
