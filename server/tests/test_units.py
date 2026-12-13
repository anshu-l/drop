"""Unit tests: names, state machine, chunk bookkeeping, resume lookup, hashing, recovery, clean-up, parsing."""

import asyncio
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from drop_server import auth, states as S, storage, tailscale
from drop_server.config import Config, load_config
from drop_server.db import Database, connect
from drop_server.names import numbered, sanitize_name, split_ext
from drop_server.transfers import TransferError, TransferService, chunk_len, num_chunks, to_ranges

MiB = 1024 * 1024
FIX = Path(__file__).parent / "fixtures"


# --------------------------------------------------------------------------- names
@pytest.mark.parametrize("raw,expected", [
    ("IMG_001.jpg", "IMG_001.jpg"),
    ("../../etc/passwd", "etc_passwd"),
    ("/Users/x/.ssh/id_rsa", "Users_x_.ssh_id_rsa"),
    ("..", "file"),
    (".", "file"),
    ("", "file"),
    (None, "file"),
    (".bashrc", "bashrc"),
    ("a\x00b\nc\td.txt", "abcd.txt"),
    ("evil\u202egnp.exe", "evilgnp.exe"),
    ("dots...", "dots"),
    ("name.", "name"),
    ("C:\\Windows\\x.dll", "C__Windows_x.dll"),
    ("फ़ोटो.jpg", "फ़ोटो.jpg"),
    ("👨‍👩‍👧.png", "👨‍👩‍👧.png"),
    ("❤️ love.jpg", "❤️ love.jpg"),
    ("e\u0301.txt", "\u00e9.txt"),  # NFC
])
def test_sanitize(raw, expected):
    assert sanitize_name(raw) == expected


def test_sanitize_long_names_keep_extension_and_fit():
    n = sanitize_name("😀" * 200 + ".jpeg")
    assert n.endswith(".jpeg")
    assert len(n.encode()) <= 255 - len(" (9999)")
    assert "\ufffd" not in n
    n2 = sanitize_name("क" * 300)
    assert len(n2.encode()) <= 255


def test_split_and_numbered():
    assert split_ext("a.tar.gz") == ("a.tar", ".gz")
    assert split_ext(".hidden") == (".hidden", "")
    assert split_ext("noext") == ("noext", "")
    assert split_ext("weird.ext with space") == ("weird.ext with space", "")
    assert numbered("IMG_001.jpg", 1) == "IMG_001.jpg"
    assert numbered("IMG_001.jpg", 2) == "IMG_001 (2).jpg"
    assert numbered("README", 3) == "README (3)"


# --------------------------------------------------------------------------- state machine
def test_server_state_machine():
    S.check_transition(S.UPLOADING, S.VERIFYING)
    S.check_transition(S.VERIFYING, S.DONE)
    S.check_transition(S.VERIFYING, S.UPLOADING)  # mismatch resets
    S.check_transition(S.FAILED, S.UPLOADING)  # retry
    S.check_transition(S.EXPIRED, S.UPLOADING)
    for bad in [(S.DONE, S.UPLOADING), (S.ALREADY, S.DONE), (S.UPLOADING, S.DONE), (S.EXPIRED, S.DONE)]:
        with pytest.raises(S.IllegalTransition):
            S.check_transition(*bad)
    assert S.SERVER_STATES == {"uploading", "verifying", "done", "already_on_mac", "failed", "expired"}


# --------------------------------------------------------------------------- bookkeeping
def test_chunk_math():
    assert num_chunks(0, MiB) == 0
    assert num_chunks(1, MiB) == 1
    assert num_chunks(MiB, MiB) == 1
    assert num_chunks(MiB + 1, MiB) == 2
    assert chunk_len(MiB + 1, MiB, 0) == MiB
    assert chunk_len(MiB + 1, MiB, 1) == 1
    assert chunk_len(MiB + 1, MiB, 2) == 0
    assert to_ranges([]) == []
    assert to_ranges([3, 0, 1, 2, 7, 9, 8]) == [[0, 3], [7, 9]]


def test_full_fsync_and_rename_no_replace(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_bytes(b"1")
    b.write_bytes(b"2")
    with pytest.raises(FileExistsError):
        storage.rename_no_replace(a, b)
    assert b.read_bytes() == b"2", "never overwrites"
    storage.rename_no_replace(a, tmp_path / "c")
    assert (tmp_path / "c").read_bytes() == b"1"
    fd = os.open(tmp_path / "c", os.O_RDONLY)
    storage.full_fsync(fd)
    os.close(fd)
    storage.fsync_dir(tmp_path)


def test_sha256_file(tmp_path):
    p = tmp_path / "x"
    data = os.urandom(3 * MiB + 7)
    p.write_bytes(data)
    assert storage.sha256_file(p) == hashlib.sha256(data).hexdigest()
    assert storage.copy_file_synced(p, tmp_path / "y") == hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- service-level helpers
class Body:
    def __init__(self, data: bytes, piece=65536):
        self.data, self.piece = data, piece

    def __aiter__(self):
        async def gen():
            for i in range(0, len(self.data), self.piece):
                yield self.data[i:i + self.piece]
        return gen()


def make_svc(tmp_path, **over) -> TransferService:
    cfg = Config(data_dir=tmp_path / "data", dest_root=tmp_path / "dest", fallback_root=tmp_path / "fb",
                 log_dir=tmp_path / "logs", reserve_bytes=0, notify=False, caffeinate=False, **over)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return TransferService(cfg, Database(cfg.db_path))


def run(coro):
    return asyncio.run(coro)


async def send_all(svc, tid, data, cs, skip=()):
    for i in range(num_chunks(len(data), cs)):
        if i in skip:
            continue
        part = data[i * cs:(i + 1) * cs]
        await svc.put_chunk(tid, i, hashlib.sha256(part).hexdigest(), Body(part))


def test_create_is_idempotent_and_reports_progress(tmp_path):
    svc = make_svc(tmp_path)
    data = os.urandom(3 * MiB)

    async def go():
        a = await svc.create(None, {"transfer_id": "tid000000001", "name": "a.bin", "size": len(data), "chunk_size": MiB})
        await send_all(svc, "tid000000001", data, MiB, skip={1})
        b = await svc.create(None, {"transfer_id": "tid000000001", "name": "a.bin", "size": len(data), "chunk_size": MiB})
        return a, b

    a, b = run(go())
    assert a["received"] == [] and a["state"] == "uploading"
    assert b["received"] == [[0, 0], [2, 2]]
    assert b["received_bytes"] == 2 * MiB


def test_resume_lookup_by_fingerprint_ignores_other_files(tmp_path):
    svc = make_svc(tmp_path)

    async def go():
        await svc.create(None, {"transfer_id": "orig00000001", "name": "v.mp4", "size": 10, "fingerprint": "FP1"})
        await svc.create(None, {"transfer_id": "other0000001", "name": "w.mp4", "size": 10, "fingerprint": "FP2"})
        same = await svc.create(None, {"transfer_id": "new000000001", "name": "v.mp4", "size": 10, "fingerprint": "FP1"})
        diff_size = await svc.create(None, {"transfer_id": "new000000002", "name": "v.mp4", "size": 11, "fingerprint": "FP1"})
        return same, diff_size

    same, diff_size = run(go())
    assert same["transfer_id"] == "orig00000001" and same["adopted"] is True
    assert diff_size["transfer_id"] == "new000000002" and diff_size["adopted"] is False


def test_bad_chunk_rejected_and_not_recorded(tmp_path):
    svc = make_svc(tmp_path)
    data = os.urandom(MiB)

    async def go():
        await svc.create(None, {"transfer_id": "badchunk0001", "name": "a", "size": MiB, "chunk_size": MiB})
        with pytest.raises(TransferError) as e:
            await svc.put_chunk("badchunk0001", 0, "0" * 64, Body(data))
        assert e.value.status == 422
        with pytest.raises(TransferError) as e:
            await svc.put_chunk("badchunk0001", 0, hashlib.sha256(data[:10]).hexdigest(), Body(data[:10]))
        assert e.value.status == 400
        return await svc.get("badchunk0001")

    assert run(go())["received"] == []


def test_publish_never_overwrites_foreign_file(tmp_path):
    svc = make_svc(tmp_path)
    day = tmp_path / "dest" / time.strftime("%Y-%m-%d")
    day.mkdir(parents=True)
    (day / "a.txt").write_bytes(b"user's own file")

    async def go():
        await svc.create(None, {"transfer_id": "publish00001", "name": "a.txt", "size": 3, "chunk_size": MiB})
        await send_all(svc, "publish00001", b"new", MiB)
        return await svc.complete("publish00001", hashlib.sha256(b"new").hexdigest())

    out = run(go())
    assert out["state"] == "done"
    assert Path(out["path"]).name == "a (2).txt"
    assert (day / "a.txt").read_bytes() == b"user's own file"


def test_day_folders_off_publishes_straight_into_dest_root(tmp_path):
    svc = make_svc(tmp_path, day_folders=False)
    dest = tmp_path / "dest"
    dest.mkdir(parents=True)
    (dest / "a.txt").write_bytes(b"user's own file")

    async def go():
        await svc.create(None, {"transfer_id": "flatdest0001", "name": "a.txt", "size": 3, "chunk_size": MiB})
        await send_all(svc, "flatdest0001", b"new", MiB)
        return await svc.complete("flatdest0001", hashlib.sha256(b"new").hexdigest())

    out = run(go())
    assert out["state"] == "done"
    assert Path(out["path"]) == dest / "a (2).txt"
    assert (dest / "a.txt").read_bytes() == b"user's own file"


def test_identical_file_already_at_target_counts_as_already(tmp_path):
    svc = make_svc(tmp_path)
    day = tmp_path / "dest" / time.strftime("%Y-%m-%d")
    day.mkdir(parents=True)
    (day / "same.txt").write_bytes(b"abc")

    async def go():
        await svc.create(None, {"transfer_id": "identical001", "name": "same.txt", "size": 3})
        await send_all(svc, "identical001", b"abc", MiB)
        return await svc.complete("identical001", hashlib.sha256(b"abc").hexdigest())

    out = run(go())
    assert out["state"] == "already_on_mac"
    assert sorted(p.name for p in day.iterdir()) == ["same.txt"]


def test_recovery_finishes_publish_after_crash_between_rename_and_commit(tmp_path):
    svc = make_svc(tmp_path)
    data = b"hello world"
    sha = hashlib.sha256(data).hexdigest()

    async def setup():
        await svc.create(None, {"transfer_id": "crashpub0001", "name": "c.txt", "size": len(data)})
        await send_all(svc, "crashpub0001", data, MiB)

    run(setup())
    # Simulate: state verifying, target recorded, rename done, crash before the DB update.
    conn = svc.db.conn
    row = svc.db.run_sync(lambda c: dict(c.execute("SELECT * FROM uploads").fetchone()))
    target = tmp_path / "dest" / "2026-01-01" / "c.txt"
    target.parent.mkdir(parents=True)
    os.rename(row["staging_path"], target)
    svc.db.run_sync(lambda c: c.execute("UPDATE uploads SET state='verifying', expected_sha256=?, publish_target=?",
                                        (sha, str(target))))
    svc.db.close()
    svc2 = make_svc(tmp_path)
    report = run(svc2.recover())
    assert report["finished_publish"] == 1
    st = run(svc2.get("crashpub0001"))
    assert st["state"] == "done" and st["path"] == str(target)
    assert target.read_bytes() == data
    assert conn is not None


def test_recovery_reverifies_when_staging_still_there(tmp_path):
    svc = make_svc(tmp_path)
    data = os.urandom(MiB + 3)

    async def setup():
        await svc.create(None, {"transfer_id": "reverify0001", "name": "r.bin", "size": len(data), "chunk_size": MiB})
        await send_all(svc, "reverify0001", data, MiB)

    run(setup())
    svc.db.run_sync(lambda c: c.execute("UPDATE uploads SET state='verifying', expected_sha256=?",
                                        (hashlib.sha256(data).hexdigest(),)))
    svc.db.close()
    svc2 = make_svc(tmp_path)

    async def rec():
        rep = await svc2.recover()
        for t in list(svc2._verify_tasks.values()):
            await t
        return rep, await svc2.get("reverify0001")

    rep, st = run(rec())
    assert rep["reverify"] == 1
    assert st["state"] == "done" and Path(st["path"]).read_bytes() == data


def test_recovery_resets_chunks_when_staging_lost_and_removes_orphans(tmp_path):
    svc = make_svc(tmp_path)
    data = os.urandom(2 * MiB)

    async def setup():
        await svc.create(None, {"transfer_id": "lostpart0001", "name": "l.bin", "size": len(data), "chunk_size": MiB})
        await send_all(svc, "lostpart0001", data, MiB, skip={1})

    run(setup())
    row = svc.db.run_sync(lambda c: dict(c.execute("SELECT * FROM uploads").fetchone()))
    os.unlink(row["staging_path"])
    orphan = tmp_path / "dest" / ".drop-staging" / "orphan.part"
    orphan.write_bytes(b"junk")
    svc.db.close()
    svc2 = make_svc(tmp_path)
    rep = run(svc2.recover())
    assert rep["reset"] == 1 and rep["orphans_removed"] == 1
    assert not orphan.exists()
    st = run(svc2.get("lostpart0001"))
    assert st["received"] == []


def test_expiry_and_cleanup(tmp_path):
    svc = make_svc(tmp_path, expiry_seconds=10)

    async def go():
        await svc.create(None, {"transfer_id": "expire000001", "name": "e", "size": 5})
        await svc.create(None, {"transfer_id": "fresh0000001", "name": "f", "size": 5})
        svc.db.run_sync(lambda c: c.execute(
            "UPDATE uploads SET last_progress_at = ? WHERE transfer_id = 'expire000001'", (time.time() - 60,)))
        n = await svc.expire_sweep()
        return n, await svc.get("expire000001"), await svc.get("fresh0000001")

    n, e, f = run(go())
    assert n == 1 and e["state"] == "expired" and f["state"] == "uploading"
    assert not (tmp_path / "dest" / ".drop-staging" / "expire000001.part").exists()


def test_free_space_check(tmp_path):
    svc = make_svc(tmp_path)
    svc.cfg.reserve_bytes = storage.free_bytes(tmp_path) + 1024**3  # margin: free space moves during a run

    async def go():
        with pytest.raises(TransferError) as e:
            await svc.create(None, {"transfer_id": "space0000001", "name": "s", "size": 1})
        return e.value

    err = run(go())
    assert err.status == 507 and err.code == "disk_full" and err.next_step


def test_free_space_counts_other_unfinished_uploads(tmp_path):
    svc = make_svc(tmp_path)
    free = storage.free_bytes(tmp_path)
    svc.cfg.reserve_bytes = 0
    big = int(free * 0.6)

    async def go():
        a = await svc.create(None, {"transfer_id": "spaceA000001", "name": "a.mov", "size": big})
        assert a["state"] == "uploading"
        # Each file fits alone, but not both: the second is refused up front.
        with pytest.raises(TransferError) as e:
            await svc.create(None, {"transfer_id": "spaceB000001", "name": "b.mov", "size": big})
        return e.value

    err = run(go())
    assert err.status == 507
    assert not list(tmp_path.rglob("spaceB000001*")), "refused upload leaves no staging file"
    assert list(tmp_path.rglob("spaceA000001.part"))


def test_cancel(tmp_path):
    svc = make_svc(tmp_path)

    async def go():
        await svc.create(None, {"transfer_id": "cancel000001", "name": "c", "size": 5})
        out = await svc.cancel("cancel000001")
        with pytest.raises(TransferError):
            await svc.get("cancel000001")
        return out

    assert run(go())["state"] == "cancelled"


# --------------------------------------------------------------------------- auth
def test_pairing_codes_and_tokens(tmp_path):
    conn = connect(tmp_path / "d.db")
    code = auth.create_pair_code(conn)
    assert len(code) == 6 and code.isdigit()
    with pytest.raises(auth.PairError):
        auth.redeem_pair_code(conn, "999999" if code != "999999" else "000000", "x")
    dev, token = auth.redeem_pair_code(conn, code, "phone")
    assert auth.device_for_token(conn, token) == dev
    assert auth.device_for_token(conn, token + "x") is None
    stored = conn.execute("SELECT token_hash FROM devices").fetchone()[0]
    assert token not in stored, "only the hash is stored"
    with pytest.raises(auth.PairError):
        auth.redeem_pair_code(conn, code, "again")  # single use
    auth.revoke_all(conn)
    assert auth.device_for_token(conn, token) is None


def test_pairing_burns_after_five_wrong_guesses(tmp_path):
    conn = connect(tmp_path / "d.db")
    code = auth.create_pair_code(conn)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        with pytest.raises(auth.PairError):
            auth.redeem_pair_code(conn, wrong, "x")
    with pytest.raises(auth.PairError):
        auth.redeem_pair_code(conn, code, "x")


def test_pairing_code_expires(tmp_path):
    conn = connect(tmp_path / "d.db")
    code = auth.create_pair_code(conn, ttl=-1)
    with pytest.raises(auth.PairError):
        auth.redeem_pair_code(conn, code, "x")


# --------------------------------------------------------------------------- db, config
def test_db_pragmas_and_migration(tmp_path):
    conn = connect(tmp_path / "x.db")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
    assert conn.execute("PRAGMA fullfsync").fetchone()[0] == 1
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    conn.close()
    conn = connect(tmp_path / "x.db")  # re-open is a no-op migration
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_config_env_and_toml(tmp_path):
    (tmp_path / "config.toml").write_text('dest_root = "/Volumes/Ext/Drop"\nmissing_drive = "hold"\nport = 9000\n')
    cfg = load_config({"DROP_DATA_DIR": str(tmp_path), "DROP_PORT": "9100", "DROP_NOTIFY": "0"})
    assert cfg.port == 9100
    assert cfg.notify is False
    assert cfg.missing_drive == "hold"
    assert cfg.effective_dest_volume() == Path("/Volumes/Ext")
    assert load_config({"DROP_DATA_DIR": str(tmp_path / "none")}).effective_dest_volume() is None


def test_config_refuses_public_bind(tmp_path):
    with pytest.raises(ValueError):
        load_config({"DROP_DATA_DIR": str(tmp_path), "DROP_HOST": "0.0.0.0"})


# --------------------------------------------------------------------------- tailscale parsing
def test_route_direct_relayed_unknown():
    st = json.loads((FIX / "tailscale_status.json").read_text())
    assert tailscale.route_for_ip(st, "100.101.102.103")["type"] == "direct"
    r = tailscale.route_for_ip(st, "100.90.1.2")
    assert r["type"] == "relayed" and r["relay"] == "blr"
    assert tailscale.route_for_ip(st, "100.1.1.1")["type"] == "unknown"
    assert tailscale.route_for_ip(st, "127.0.0.1")["type"] == "local"
    assert tailscale.route_for_ip(None, "100.1.1.1")["type"] == "unknown"
    info = tailscale.self_info(st)
    assert info["dns_name"] == "macbook.tail1234.ts.net" and info["backend_state"] == "Running"


def test_serve_summary_detects_publish_and_funnel():
    serve = json.loads((FIX / "serve_status.json").read_text())
    s = tailscale.serve_summary(serve, 8765)
    assert s["published"] and s["https"] and not s["funnel"]
    serve["AllowFunnel"] = {"macbook.tail1234.ts.net:443": True}
    assert tailscale.serve_summary(serve, 8765)["funnel"] is True
    assert tailscale.serve_summary(serve, 9999)["published"] is False
    assert tailscale.serve_summary(None, 8765)["published"] is False


# --------------------------------------------------------------------------- Mac app: settings and JSON CLI
def test_set_config_value_keeps_comments_and_other_settings(tmp_path):
    from drop_server.config import set_config_value

    data = tmp_path / "data"
    data.mkdir()
    (data / "config.toml").write_text('# my notes\ndest_root = "/Users/x/Old"\nday_folders = true\nport = 9000\n')
    target = tmp_path / "Sam's phone"  # need not exist yet: Drop creates it
    set_config_value(data, "dest_root", str(target))
    set_config_value(data, "day_folders", "false")
    text = (data / "config.toml").read_text()
    assert text.startswith("# my notes\n")
    assert f'dest_root = "{target}"' in text
    cfg = load_config({"DROP_DATA_DIR": str(data)})
    assert cfg.dest_root == target
    assert cfg.day_folders is False
    assert cfg.port == 9000
    set_config_value(data, "missing_drive", "hold")  # appended when absent
    assert load_config({"DROP_DATA_DIR": str(data)}).missing_drive == "hold"
    (data / "config.toml").write_text('port = 9000\n[extra]\nx = 1\n')  # a table: insert above it
    set_config_value(data, "day_folders", False)
    assert load_config({"DROP_DATA_DIR": str(data)}).day_folders is False
    # Never inside Drop's own folder: staging clean-up and uninstall work there.
    import pytest as _p
    from drop_server.config import ConfigError
    with _p.raises(ConfigError, match="outside Drop's own folder"):
        set_config_value(data, "dest_root", str(data / "held"))
    with _p.raises(ConfigError, match="outside Drop's own folder"):
        set_config_value(data, "fallback_root", str(data))


def test_set_config_value_refuses_bad_values(tmp_path):
    from drop_server.config import ConfigError, check_folder, set_config_value

    (tmp_path / "config.toml").write_text('dest_root = "/Users/x/Drop"\n')
    before = (tmp_path / "config.toml").read_text()
    home = Path.home()
    for bad in ("relative/path", "", str(home / "Desktop"), str(home / "Documents" / "Drop"), str(home / "Downloads/x")):
        with pytest.raises(ConfigError):
            set_config_value(tmp_path, "dest_root", bad)
    with pytest.raises(ConfigError):
        set_config_value(tmp_path, "port", "1")  # not editable from the app
    with pytest.raises(ConfigError):
        set_config_value(tmp_path, "day_folders", "maybe")
    with pytest.raises(ConfigError):
        set_config_value(tmp_path, "missing_drive", "drop")
    assert (tmp_path / "config.toml").read_text() == before
    f = tmp_path / "afile"
    f.write_text("x")
    with pytest.raises(ConfigError):
        check_folder(str(f))
    assert check_folder("/Volumes/Ext/Drop") == Path("/Volumes/Ext/Drop")  # drive unplugged: allowed
    for sneaky in (str(home / "desktop" / "x"), "/System/Volumes/Data" + str(home / "Desktop" / "x")):
        with pytest.raises(ConfigError):  # same folder, other spelling (APFS ignores case)
            check_folder(sneaky)
    with pytest.raises(ConfigError):
        check_folder("/System/Drop")  # not writable
    assert not (tmp_path / "config.toml.tmp").exists()


def test_cli_json_status_pair_and_config(tmp_path, capsys, monkeypatch):
    from drop_server import cli

    monkeypatch.setenv("DROP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DROP_DEST_ROOT", str(tmp_path / "dest"))
    monkeypatch.setenv("DROP_PORT", "1")  # nothing listens there
    monkeypatch.setenv("DROP_TAILSCALE_BIN", "/nonexistent")
    assert cli.main(["pair", "--json"]) == 0
    pair = json.loads(capsys.readouterr().out)  # JSON only, nothing else on stdout
    assert len(pair["code"]) == 6 and pair["url"].endswith(f"#pair={pair['code']}") and pair["expires_in"] == 600
    assert cli.main(["status", "--json", "--url"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["running"] is False and st["paired_devices"] == 0 and st["phone_url"] is None
    assert st["config"]["dest_root"] == str(tmp_path / "dest") and st["config"]["day_folders"] is True
    assert cli.main(["config", "set", "day_folders", "false"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli.main(["config", "set", "dest_root", str(tmp_path / "elsewhere")]) == 1  # DROP_DEST_ROOT wins
    assert "DROP_DEST_ROOT" in json.loads(capsys.readouterr().out)["error"]
    monkeypatch.delenv("DROP_DEST_ROOT")
    assert cli.main(["config", "set", "dest_root", str(Path.home() / "Desktop")]) == 1
    assert "Desktop" in json.loads(capsys.readouterr().out)["error"]
    assert cli.main(["config", "get"]) == 0
    assert json.loads(capsys.readouterr().out)["day_folders"] is False


def test_notification_goes_through_app_and_falls_back_to_osascript(tmp_path, monkeypatch):
    from drop_server import notify

    calls = []
    real_run = notify.subprocess.run

    def fake_run(cmd, **kw):
        calls.append(cmd[0])
        if cmd[0] == "/usr/bin/osascript":
            return real_run(["/usr/bin/true"])
        return real_run(cmd, **kw)

    monkeypatch.setattr(notify.subprocess, "run", fake_run)
    app = tmp_path / "Drop.app"
    exe = app / "Contents" / "MacOS" / "Drop"
    exe.parent.mkdir(parents=True)
    monkeypatch.setattr(notify, "APP_CANDIDATES", [app])
    assert notify.deliver("t", "m") == "osascript"  # no app binary yet
    exe.write_text("#!/bin/sh\n[ \"$1\" = --notify ] && [ \"$2\" = t ] && [ \"$3\" = 'm; x' ] && exit 0\nexit 9\n")
    exe.chmod(0o755)
    calls.clear()
    assert notify.deliver("t", "m; x") == "app"
    assert calls == [str(exe)]
    exe.write_text("#!/bin/sh\nexit 2\n")  # not decided yet (app never opened): fall back
    calls.clear()
    assert notify.deliver("t", "m") == "osascript"
    assert calls == [str(exe), "/usr/bin/osascript"]
    exe.write_text("#!/bin/sh\nexit 4\n")  # "off" in System Settings (or the banner was closed): still delivered
    calls.clear()
    assert notify.deliver("t", "m") == "osascript"
    assert calls == [str(exe), "/usr/bin/osascript"]
