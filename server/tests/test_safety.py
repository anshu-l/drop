"""Fixes from the 2026-12-13 review: received files are never deleted by Drop's own clean-up, one held file
that can't move doesn't stop the others, and problems the owner must fix are said plainly."""

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from drop_server import cli, service, tailscale
from drop_server.transfers import TransferError
from test_units import MiB, make_svc, send_all


class Said:
    def __init__(self):
        self.lines = []

    def __getattr__(self, name):  # info, held, saved, failed: record the call
        return lambda *a, **k: self.lines.append((name, a))


def hold_two_files(tmp_path, monkeypatch):
    svc = make_svc(tmp_path, missing_drive="hold")
    svc.notifier = Said()
    present = {"drive": False}
    monkeypatch.setattr(svc, "dest_available", lambda: present["drive"])

    async def go():
        for tid, data in (("held00000001", b"first"), ("held00000002", b"second")):
            await svc.create(None, {"transfer_id": tid, "name": f"{tid}.txt", "size": len(data), "chunk_size": MiB})
            await send_all(svc, tid, data, MiB)
            out = await svc.complete(tid, hashlib.sha256(data).hexdigest())
            assert out["state"] == "done" and out["held"]
    asyncio.run(go())
    return svc, present


def test_purge_refuses_while_received_files_wait_for_the_drive(tmp_path, monkeypatch):
    svc, _ = hold_two_files(tmp_path, monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path))
    for k, v in {"DATA_DIR": svc.cfg.data_dir, "LOG_DIR": svc.cfg.log_dir, "DEST_ROOT": svc.cfg.dest_root,
                 "FALLBACK_ROOT": svc.cfg.fallback_root, "MISSING_DRIVE": "hold"}.items():
        monkeypatch.setenv(f"DROP_{k}", str(v))
    monkeypatch.setattr(service, "_launchctl", lambda *a: __import__("subprocess").CompletedProcess(a, 113, "", ""))
    monkeypatch.setattr(tailscale, "find_cli", lambda: None)
    res = service.uninstall(purge=True)
    assert not res["ok"] and "2 received file(s)" in res["error"]
    assert len(list(Path(svc.cfg.held_dir).iterdir())) == 2  # untouched
    assert (Path(svc.cfg.data_dir) / "drop.db").exists()


def test_purge_deletes_only_drops_own_files_even_in_a_shared_folder(tmp_path, monkeypatch):
    shared = tmp_path / "Received"   # data and log folder mistakenly set to the received-files folder
    shared.mkdir()
    (shared / "photo.jpg").write_bytes(b"x")
    for name in ("drop.db", "drop.db-wal", "config.toml", "drop.log", "drop.log.1"):
        (shared / name).write_text("")
    (shared / "staging").mkdir()
    (shared / "staging" / "t.part").write_bytes(b"partial")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("DROP_DATA_DIR", str(shared))
    monkeypatch.setenv("DROP_LOG_DIR", str(shared))
    monkeypatch.setenv("DROP_DEST_ROOT", str(tmp_path / "dest"))
    monkeypatch.setattr(service, "_launchctl", lambda *a: __import__("subprocess").CompletedProcess(a, 113, "", ""))
    monkeypatch.setattr(tailscale, "find_cli", lambda: None)
    assert service.uninstall(purge=True)["ok"]
    assert sorted(p.name for p in shared.iterdir()) == ["photo.jpg"]


def test_one_held_file_that_cannot_move_does_not_stop_the_others(tmp_path, monkeypatch):
    svc, present = hold_two_files(tmp_path, monkeypatch)
    present["drive"] = True
    real_place = svc._place

    async def place(row, src, root, sha):
        if row["transfer_id"] == "held00000001":
            raise OSError(28, "No space left on device")
        return await real_place(row, src, root, sha)

    monkeypatch.setattr(svc, "_place", place)
    assert asyncio.run(svc.publish_held()) == 1          # the second file moved
    said = [a[0] for n, a in svc.notifier.lines if n == "info" and "could not be moved" in a[0]]
    assert len(said) == 1 and "No space left on device" in said[0]
    assert asyncio.run(svc.publish_held()) == 0          # backing off: not re-tried every 5 s
    assert len([1 for n, a in svc.notifier.lines if "could not be moved" in str(a)]) == 1  # said once
    svc._held_backoff["held00000001"] = (1, 0.0)
    monkeypatch.setattr(svc, "_place", real_place)
    assert asyncio.run(svc.publish_held()) == 1          # moves once the drive has room


def test_unwritable_destination_is_a_plain_permanent_error(tmp_path):
    svc = make_svc(tmp_path)
    svc.notifier = Said()
    dest = tmp_path / "dest"
    dest.mkdir()
    dest.chmod(0o500)
    try:
        with pytest.raises(TransferError) as e:
            asyncio.run(svc.create(None, {"transfer_id": "ro0000000001", "name": "a", "size": 1, "chunk_size": MiB}))
        assert e.value.status == 403 and e.value.code == "destination_unwritable"
        assert any("can't write" in a[0] for n, a in svc.notifier.lines)
    finally:
        dest.chmod(0o700)


def test_orphan_sweep_never_deletes_received_files_in_drops_folders(tmp_path):
    svc = make_svc(tmp_path, day_folders=False)
    svc.cfg.dest_root = svc.cfg.held_dir  # a hand-edited config.toml pointing into Drop's own folder
    Path(svc.cfg.held_dir).mkdir(parents=True)
    (Path(svc.cfg.held_dir) / "photo.jpg").write_bytes(b"received")
    asyncio.run(svc.recover())
    assert (Path(svc.cfg.held_dir) / "photo.jpg").read_bytes() == b"received"


def test_config_typo_is_one_plain_line(tmp_path, monkeypatch, capsys):
    (tmp_path / "config.toml").write_text("dest_root = /Volumes/X\n")
    monkeypatch.setenv("DROP_DATA_DIR", str(tmp_path))
    assert cli.main(["status", "--json"]) == 2
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "settings file has a mistake" in err and str(tmp_path / "config.toml") in err


def test_status_counts_only_transfers_moving_now(tmp_path, monkeypatch):
    svc = make_svc(tmp_path, port=1)

    async def go():
        for tid in ("fresh0000001", "stale0000001"):
            await svc.create(None, {"transfer_id": tid, "name": tid, "size": 10, "chunk_size": MiB})
    asyncio.run(go())
    import sqlite3
    c = sqlite3.connect(svc.cfg.db_path)
    c.execute("UPDATE uploads SET updated_at = ? WHERE transfer_id = 'stale0000001'", (time.time() - 3 * 86400,))
    c.commit()
    c.close()
    d = cli.status_data(svc.cfg)
    assert d["counts"]["uploading"] == 2 and d["active"] == 1
