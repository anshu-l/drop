"""Low-level, crash-safe file operations (macOS first, POSIX fallback)."""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import fcntl
import hashlib
import os
import shutil
import threading
from pathlib import Path

HASH_READ = 1024 * 1024
_libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
RENAME_EXCL = 0x00000004  # <stdio.h> on macOS
_rename_lock = threading.Lock()


def full_fsync(fd: int) -> None:
    """Flush file data to stable storage. On macOS plain fsync() does not flush the drive cache."""
    if hasattr(fcntl, "F_FULLFSYNC"):
        try:
            fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
            return
        except OSError:
            pass  # some filesystems (e.g. network/FUSE) refuse F_FULLFSYNC; fall back
    os.fsync(fd)


def fsync_path(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        full_fsync(fd)
    finally:
        os.close(fd)


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        full_fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def rename_no_replace(src: Path, dst: Path) -> None:
    """Atomically rename src to dst, failing with FileExistsError if dst exists. Never overwrites."""
    renamex = getattr(_libc, "renamex_np", None)
    if renamex is not None:
        res = renamex(os.fsencode(src), os.fsencode(dst), ctypes.c_uint(RENAME_EXCL))
        if res == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(errno.EEXIST, "destination exists", str(dst))
        if err not in (errno.ENOTSUP, errno.EINVAL, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)):
            raise OSError(err, os.strerror(err), str(src))
    # Filesystems without RENAME_EXCL (e.g. exFAT): only this process writes here, so a lock + check is safe
    # against ourselves; a concurrent user action between the check and the rename is the residual risk.
    with _rename_lock:
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "destination exists", str(dst))
        os.rename(src, dst)


def free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def same_volume(a: Path, b: Path) -> bool:
    def dev(p: Path) -> int:
        p = Path(p)
        while not p.exists() and p != p.parent:
            p = p.parent
        return os.stat(p).st_dev

    return dev(a) == dev(b)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb", buffering=0) as fh:
        buf = bytearray(HASH_READ)
        view = memoryview(buf)
        while True:
            n = fh.readinto(buf)
            if not n:
                break
            h.update(view[:n])
    return h.hexdigest()


def copy_file_synced(src: Path, dst: Path) -> str:
    """Copy src to dst (which must not exist), full-fsync it, and return the SHA-256 of what was written
    as read back from dst."""
    with open(src, "rb", buffering=0) as fin:
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            buf = bytearray(HASH_READ)
            view = memoryview(buf)
            while True:
                n = fin.readinto(buf)
                if not n:
                    break
                off = 0
                while off < n:
                    off += os.write(fd, view[off:n])
            full_fsync(fd)
        finally:
            os.close(fd)
    return sha256_file(dst)


def is_mount_available(volume: Path | None) -> bool:
    if volume is None:
        return True
    return os.path.ismount(volume)
