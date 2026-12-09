"""Server-side transfer states (a subset of the shared File states table) and legal transitions.

Phone-only states (queued, paused, needs re-share, cancelled) never appear on the Mac. A cancelled upload is
deleted from the server instead of being recorded.
"""

from __future__ import annotations

UPLOADING = "uploading"
VERIFYING = "verifying"
DONE = "done"
ALREADY = "already_on_mac"
FAILED = "failed"
EXPIRED = "expired"

SERVER_STATES = {UPLOADING, VERIFYING, DONE, ALREADY, FAILED, EXPIRED}
END_STATES = {DONE, ALREADY, FAILED, EXPIRED}
SAFE_STATES = {DONE, ALREADY}

TRANSITIONS: dict[str, set[str]] = {
    UPLOADING: {UPLOADING, VERIFYING, FAILED, EXPIRED},
    # verifying -> uploading happens on a whole-file mismatch (chunks are reset and re-sent).
    VERIFYING: {VERIFYING, DONE, ALREADY, UPLOADING, FAILED},
    DONE: {DONE},
    ALREADY: {ALREADY},
    # Retry from the phone re-opens failed/expired uploads.
    FAILED: {FAILED, UPLOADING},
    EXPIRED: {EXPIRED, UPLOADING},
}


class IllegalTransition(Exception):
    pass


def check_transition(old: str, new: str) -> None:
    if new not in TRANSITIONS.get(old, set()):
        raise IllegalTransition(f"{old} -> {new}")
