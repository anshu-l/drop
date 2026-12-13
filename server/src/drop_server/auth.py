"""Pairing (FR-20) and device tokens (NFR-14).

- `create_pair_code` (run by the CLI on the Mac) stores only a hash of a 6-digit one-time code, valid for
  10 minutes. Wrong guesses count against every live code; after 5 the codes are burned.
- `redeem_pair_code` swaps a valid code for a random 256-bit device token. Only its SHA-256 is stored.
- Tokens are never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import time
import uuid

MAX_PAIR_ATTEMPTS = 5


def _h(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_pair_code(conn: sqlite3.Connection, ttl: float = 600.0) -> str:
    code = f"{secrets.randbelow(1_000_000):06d}"
    t = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DELETE FROM pair_codes WHERE expires_at < ? OR used = 1", (t,))
        conn.execute(
            "INSERT OR REPLACE INTO pair_codes(code_hash, expires_at, attempts, used) VALUES (?,?,0,0)",
            (_h(code), t + ttl),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return code


class PairError(Exception):
    pass


def redeem_pair_code(conn: sqlite3.Connection, code: str, device_name: str | None) -> tuple[str, str]:
    """Returns (device_id, token). Raises PairError on failure."""
    code = (code or "").strip().replace(" ", "")
    t = time.time()
    conn.execute("BEGIN IMMEDIATE")
    try:
        live = conn.execute(
            "SELECT code_hash, attempts FROM pair_codes WHERE used = 0 AND expires_at >= ? AND attempts < ?",
            (t, MAX_PAIR_ATTEMPTS),
        ).fetchall()
        match = None
        for row in live:
            if hmac.compare_digest(row["code_hash"], _h(code)):
                match = row
        if not live:
            conn.execute("COMMIT")
            raise PairError("No pairing code is active. In the Drop app on the Mac, click Pair a Phone… for a new code.")
        if match is None:
            conn.execute("UPDATE pair_codes SET attempts = attempts + 1 WHERE used = 0")
            conn.execute("COMMIT")
            raise PairError("That code is wrong or has expired. Check the code shown on the Mac.")
        token = secrets.token_urlsafe(32)
        device_id = str(uuid.uuid4())
        conn.execute("UPDATE pair_codes SET used = 1 WHERE code_hash = ?", (match["code_hash"],))
        conn.execute(
            "INSERT INTO devices(id, name, token_hash, created_at, last_seen) VALUES (?,?,?,?,?)",
            (device_id, (device_name or "phone")[:100], _h(token), t, t),
        )
        conn.execute("COMMIT")
        return device_id, token
    except PairError:
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise


def device_for_token(conn: sqlite3.Connection, token: str) -> str | None:
    if not token:
        return None
    row = conn.execute("SELECT id FROM devices WHERE token_hash = ? AND revoked = 0", (_h(token),)).fetchone()
    return row["id"] if row else None


def list_devices(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, name, created_at, last_seen, revoked FROM devices")]


def revoke_all(conn: sqlite3.Connection) -> int:
    cur = conn.execute("UPDATE devices SET revoked = 1 WHERE revoked = 0")
    return cur.rowcount
