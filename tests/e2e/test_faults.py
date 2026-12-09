"""Fault-injection scenarios (PRD testing table). Each one must end with zero lost or corrupted files:
every published file's SHA-256 matches its source and nothing partial is ever in the destination."""

import hashlib
import os
import subprocess
import threading
import time
from pathlib import Path

import httpx
import pytest
from harness import DiskImage, FaultProxy, ServerProc, files_in, sha256_path

from drop_server.client import BytesSource, DropClient, GeneratedSource, MiB, Permanent


def assert_no_partials(dest: Path):
    for p in files_in(dest):
        assert not p.name.endswith((".part", ".copy", ".held")), p


def wait_for(fn, timeout=30, interval=0.05):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            return v
        time.sleep(interval)
    raise TimeoutError


# --------------------------------------------------------------------------- network
def test_network_drop_and_recovery(server, tmp_path):
    proxy = FaultProxy(server.port)
    c = server.paired_client(base_url=proxy.url)
    src = GeneratedSource(40 * MiB, seed=11, name="drop.mp4")
    out = {}

    def run():
        out["res"] = c.upload(src, chunk_size=MiB, parallel=4, backoff_cap=0.3)

    t = threading.Thread(target=run)
    t.start()
    wait_for(lambda: proxy.bytes_up > 12 * MiB)
    proxy.set_down(True)  # Wi-Fi off: every connection dies, new ones are refused
    time.sleep(1.5)
    proxy.set_down(False)  # Wi-Fi back
    t.join(120)
    res = out["res"]
    assert res.state == "done"
    assert any(e[0] == "paused" for e in res.events), "the drop was noticed"
    assert sha256_path(Path(res.path)) == src.sha256()
    # Resumed from confirmed progress: at most the chunks in flight were re-sent.
    assert res.chunks_resent <= 4
    assert res.chunks_sent - res.chunks_resent == 40, "every chunk sent, none twice except those in flight"
    assert_no_partials(server.dest)
    proxy.close()


def test_network_cut_mid_chunk_repeatedly(server):
    proxy = FaultProxy(server.port)
    c = server.paired_client(base_url=proxy.url)
    src = GeneratedSource(24 * MiB, seed=12, name="flaky.bin")
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("res", c.upload(src, chunk_size=2 * MiB, parallel=2,
                                                                       backoff_cap=0.2)))
    t.start()
    for cut in (3, 9, 15):
        wait_for(lambda cut=cut: proxy.bytes_up > cut * MiB + 300_000, timeout=60)
        proxy.set_down(True)
        time.sleep(0.3)
        proxy.set_down(False)
    t.join(120)
    assert out["res"].state == "done"
    assert sha256_path(Path(out["res"].path)) == src.sha256()
    assert_no_partials(server.dest)
    proxy.close()


# --------------------------------------------------------------------------- server crash
def test_server_killed_mid_upload(tmp_path):
    srv = ServerProc(tmp_path / "srv").start()
    c = srv.paired_client()
    src = GeneratedSource(48 * MiB, seed=13, name="kill.mov")
    out = {}

    def run():
        try:
            out["res"] = c.upload(src, chunk_size=MiB, parallel=3, backoff_cap=0.3)
        except Exception as e:  # pragma: no cover
            out["err"] = e

    t = threading.Thread(target=run)
    t.start()
    staging = srv.dest / ".drop-staging"
    wait_for(lambda: staging.exists() and any(p.stat().st_size > 10 * MiB for p in staging.glob("*.part")))
    srv.kill()  # kill -9: no clean shutdown
    time.sleep(1)
    srv.start()  # launchd would restart it (KeepAlive); see scripts/install
    t.join(120)
    assert "err" not in out, out.get("err")
    res = out["res"]
    assert res.state == "done"
    assert sha256_path(Path(res.path)) == src.sha256()
    assert res.chunks_resent <= 3, "confirmed chunks survived the crash"
    assert list(staging.glob("*.part")) == []
    assert_no_partials(srv.dest)
    srv.stop()


def test_server_killed_during_verification_recovers(tmp_path):
    """Kill the server right after /complete; start-up recovery finishes the publish exactly once."""
    srv = ServerProc(tmp_path / "srv").start()
    c = srv.paired_client()
    src = GeneratedSource(64 * MiB, seed=14, name="verify.bin")
    tid = "verifykill001"
    info = c.create(src, tid, 8 * MiB)
    full = hashlib.sha256()
    for i in range(info["num_chunks"]):
        d = src.read(i * 8 * MiB, 8 * MiB)
        full.update(d)
        assert c.put_chunk(tid, i, d).status_code == 200
    threading.Thread(target=lambda: c.complete(tid, full.hexdigest()), daemon=True).start()
    time.sleep(0.05)
    srv.kill()
    srv.start()
    c2 = DropClient(srv.url, token=c.token)
    st = wait_for(lambda: (lambda b: b if b["state"] in ("done", "already_on_mac") else None)(c2.get(tid).json()))
    assert st["state"] == "done"
    assert len(files_in(srv.dest)) == 1
    assert sha256_path(files_in(srv.dest)[0]) == src.sha256()
    srv.stop()


# --------------------------------------------------------------------------- chunk faults
def test_duplicate_chunk_is_stored_once(server, client):
    src = GeneratedSource(10 * MiB + 5, seed=15, name="dup.bin")
    res = client.upload(src, chunk_size=MiB, parallel=3, duplicate={0, 4, 10})
    assert res.state == "done"
    assert sha256_path(Path(res.path)) == src.sha256()
    assert client.status()["stats"]["chunks_duplicate"] == 3


def test_duplicate_chunk_concurrent(server, client):
    src = BytesSource(os.urandom(3 * MiB), "conc.bin")
    tid = "concurrent01"
    client.create(src, tid, MiB)
    data = src.read(MiB, MiB)
    results = []
    ths = [threading.Thread(target=lambda: results.append(client.put_chunk(tid, 1, data).status_code)) for _ in range(4)]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    assert results == [200] * 4
    assert client.get(tid).json()["received"] == [[1, 1]]


def test_corrupted_chunk_only_that_chunk_resent(server, client):
    src = GeneratedSource(12 * MiB, seed=16, name="corrupt.bin")
    res = client.upload(src, chunk_size=MiB, parallel=4, corrupt={5})
    assert res.state == "done"
    assert res.chunks_resent == 1, "only the damaged chunk was re-sent"
    assert res.chunks_sent == 13
    assert client.status()["stats"]["chunks_rejected"] == 1
    assert sha256_path(Path(res.path)) == src.sha256()


def test_corrupted_chunk_never_marked_done(server, client):
    data = os.urandom(MiB)
    src = BytesSource(data, "x.bin")
    client.create(src, "neverdone001", MiB)
    bad = bytearray(data)
    bad[100] ^= 1
    r = client.put_chunk("neverdone001", 0, bytes(bad), hashlib.sha256(data).hexdigest())
    assert r.status_code == 422
    r = client.complete("neverdone001", hashlib.sha256(data).hexdigest())
    assert r.status_code == 409 and r.json()["error"] == "missing_chunks"
    assert files_in(server.dest) == []


# --------------------------------------------------------------------------- disk
@pytest.fixture
def small_disk(tmp_path):
    d = DiskImage(tmp_path / "img", size_mb=40).attach()
    yield d
    d.cleanup()


def test_disk_nearly_full_refused_up_front(tmp_path, small_disk):
    dest = small_disk.mount / "Drop"
    srv = ServerProc(tmp_path / "srv", dest_root=dest, dest_volume=small_disk.mount,
                     reserve_bytes=4 * MiB).start()
    c = srv.paired_client()
    with pytest.raises(Permanent) as e:
        c.upload(GeneratedSource(80 * MiB, seed=1, name="toobig.mov"))
    assert e.value.status == 507
    assert e.value.body["error"] == "disk_full"
    assert "space" in e.value.body["message"].lower()
    assert files_in(dest) == []
    wait_for(lambda: any(e.get("event") == "notify" and "toobig.mov" in e.get("text", "")
                         for e in srv.log_events()), timeout=5)  # also fails loudly on the Mac
    # A file that fits still works on the same disk.
    res = c.upload(GeneratedSource(5 * MiB, seed=2, name="fits.jpg"), chunk_size=MiB)
    assert res.state == "done" and Path(res.path).is_relative_to(dest)
    srv.stop()


def test_disk_fills_during_upload_fails_cleanly(tmp_path, small_disk):
    dest = small_disk.mount / "Drop"
    # Lie about the reserve so the up-front check passes and the disk really runs out mid-upload (ENOSPC).
    srv = ServerProc(tmp_path / "srv", dest_root=dest, dest_volume=small_disk.mount,
                     reserve_bytes=-(10 ** 9)).start()
    c = srv.paired_client()
    with pytest.raises(Permanent) as e:
        c.upload(GeneratedSource(60 * MiB, seed=3, name="fills.mov"), chunk_size=MiB, parallel=2)
    assert e.value.status in (507, 200)
    st = c.get(e.value.body.get("transfer_id") or "x").json() if e.value.body.get("transfer_id") else None
    assert files_in(dest) == [], "nothing half-written in the destination"
    assert list((dest / ".drop-staging").glob("*.part")) == [], "space given back"
    if st:
        assert st["state"] == "failed"
    events = [ev["event"] for ev in srv.log_events()]
    assert "upload_failed" in events
    srv.stop()


# --------------------------------------------------------------------------- names, sizes
HOSTILE = {
    "../../etc/passwd": "etc_passwd",
    "/abs/path.jpg": "abs_path.jpg",
    "..": "file",
    ".hidden.txt": "hidden.txt",
    "a\x00b\x07c.txt": "abc.txt",
    "con‮gpj.exe": "congpj.exe",
    "back\\slash:colon.png": "back_slash_colon.png",
    "  spaced   name .mp4": "spaced name.mp4",
    "फ़ोटो दिवाली 2026.jpg": "फ़ोटो दिवाली 2026.jpg",
    "family 👨‍👩‍👧 trip 🏖️.heic": "family 👨‍👩‍👧 trip 🏖️.heic",
    "x" * 400 + ".jpeg": None,
}


def test_hostile_and_unusual_names(server, client):
    for raw, expect in HOSTILE.items():
        res = client.upload(BytesSource(raw.encode("utf-8", "surrogatepass")[:50] + b"!", raw))
        p = Path(res.path)
        assert res.state == "done"
        assert p.parent.parent == server.dest, f"{raw!r} escaped to {p}"
        assert p.parent.name == time.strftime("%Y-%m-%d")
        if expect is not None:
            assert p.name == expect, (raw, p.name)
        else:
            assert len(p.name.encode()) <= 255 and p.name.endswith(".jpeg")
    assert len(files_in(server.dest)) == len(HOSTILE)


def test_zero_byte(server, client):
    res = client.upload(BytesSource(b"", "zero.bin"))
    assert res.state == "done" and Path(res.path).stat().st_size == 0


@pytest.mark.slow
def test_file_over_4gb_flat_memory(tmp_path):
    srv = ServerProc(tmp_path / "srv").start()
    c = srv.paired_client()
    size = 4 * 1024 * MiB + 12345
    src = GeneratedSource(size, seed=99, name="VID_8K.mp4")
    rss = []
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            rss.append(srv.rss_kb())
            time.sleep(0.5)

    th = threading.Thread(target=sample, daemon=True)
    th.start()
    res = c.upload(src, chunk_size=8 * MiB, parallel=4)
    stop.set()
    th.join()
    assert res.state == "done"
    p = Path(res.path)
    assert p.stat().st_size == size
    assert sha256_path(p) == res.sha256  # the hash the client computed while streaming
    peak_mb = max(rss) / 1024
    import resource

    client_peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    print(f"server peak RSS {peak_mb:.0f} MB, harness peak RSS {client_peak_mb:.0f} MB")
    assert peak_mb < 150, f"server memory not flat: {peak_mb:.0f} MB"
    assert client_peak_mb < 300, "harness memory must stay flat too"
    p.unlink()
    srv.stop()


def test_200_files_one_batch(server, client):
    from concurrent.futures import ThreadPoolExecutor

    srcs = [BytesSource(os.urandom(2000 + i * 37), f"IMG_{i:04d}.jpg") for i in range(200)]
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda s: client.upload(s, parallel=2), srcs))
    assert all(r.state == "done" for r in results)
    got = {p.name: p for p in files_in(server.dest)}
    assert len(got) == 200
    for s in srcs:
        assert got[s.name].read_bytes() == s.data


# --------------------------------------------------------------------------- expiry, re-share, duplicates
def test_partial_upload_expires(tmp_path):
    srv = ServerProc(tmp_path / "srv", expiry_seconds=1.5, sweep_interval=0.3).start()
    c = srv.paired_client()
    src = GeneratedSource(6 * MiB, seed=17, name="abandoned.mp4")
    tid = "abandoned0001"
    c.create(src, tid, MiB)
    assert c.put_chunk(tid, 0, src.read(0, MiB)).status_code == 200
    wait_for(lambda: c.get(tid).json()["state"] == "expired", timeout=10)
    wait_for(lambda: any(e.get("event") == "notify" and "abandoned.mp4" in e.get("text", "")
                         for e in srv.log_events()), timeout=5)
    assert list((srv.dest / ".drop-staging").glob("*.part")) == [], "partial removed"
    r = c.put_chunk(tid, 1, src.read(MiB, MiB))
    assert r.status_code == 410
    # Asking again (without Retry) keeps reporting expired so the phone can show it.
    assert c.create(src, tid, MiB)["state"] == "expired"
    # Retry starts it again.
    res = c.upload(src, transfer_id=tid, chunk_size=MiB, retry=True)
    assert res.state == "done" and sha256_path(Path(res.path)) == src.sha256()
    srv.stop()


def test_reshare_resumes_by_fingerprint(server, client):
    src = GeneratedSource(20 * MiB, seed=18, name="VID_reshare.mp4")
    with pytest.raises(Exception):
        client.upload(src, transfer_id="firstshare001", chunk_size=MiB, parallel=2, stop_after_chunks=8,
                      max_attempts=1)
    held = client.get("firstshare001").json()["received_bytes"]
    assert held >= 6 * MiB
    # Re-share: new transfer ID, and a different mtime (Android may report the share time).
    src.mtime_ms = int(time.time() * 1000)
    res = client.upload(src, transfer_id="secondshare01", chunk_size=MiB, parallel=2)
    assert res.adopted and res.transfer_id == "firstshare001"
    assert res.chunks_skipped * MiB >= held - 2 * MiB
    assert res.state == "done" and sha256_path(Path(res.path)) == src.sha256()
    assert len(files_in(server.dest)) == 1


def test_same_file_shared_twice(server, client):
    data = os.urandom(3 * MiB)
    a = client.upload(BytesSource(data, "IMG_7777.jpg"), chunk_size=MiB)
    b = client.upload(BytesSource(data, "IMG_7777.jpg"), chunk_size=MiB)
    c = client.upload(BytesSource(data, "renamed copy.jpg"), chunk_size=MiB)
    assert a.state == "done"
    assert b.state == "already_on_mac" and b.path == a.path
    assert c.state == "already_on_mac"
    assert len(files_in(server.dest)) == 1
    # If the user deletes the Mac copy, sending again saves it again.
    Path(a.path).unlink()
    d = client.upload(BytesSource(data, "IMG_7777.jpg"), chunk_size=MiB)
    assert d.state == "done" and Path(d.path).read_bytes() == data
    # If the Mac copy was edited in place (same size), it no longer counts, and nothing is overwritten.
    with open(d.path, "r+b") as f:
        f.write(b"edited!")
    e = client.upload(BytesSource(data, "IMG_7777.jpg"), chunk_size=MiB)
    assert e.state == "done" and e.path != d.path and Path(e.path).read_bytes() == data
    assert Path(d.path).read_bytes()[:7] == b"edited!"


def test_early_duplicate_hint(server, client):
    data = os.urandom(MiB + 10)
    client.upload(BytesSource(data, "hint.jpg"))
    info = client.create(BytesSource(data, "hint.jpg"), "hintcheck001", MiB)
    assert info["likely_duplicate"] is True


# --------------------------------------------------------------------------- destination drive
def test_destination_drive_unavailable_fallback(tmp_path):
    img = DiskImage(tmp_path / "img", size_mb=40).attach()
    try:
        dest = img.mount / "Drop"
        srv = ServerProc(tmp_path / "srv", dest_root=dest, dest_volume=img.mount).start()
        c = srv.paired_client()
        r1 = c.upload(BytesSource(b"on drive", "a.txt"))
        assert Path(r1.path).is_relative_to(dest)
        img.detach()  # unplugged
        r2 = c.upload(BytesSource(b"while unplugged", "b.txt"))
        assert Path(r2.path).is_relative_to(srv.fallback), "fallback folder used"
        assert Path(r2.path).read_bytes() == b"while unplugged"
        st = c.status()
        assert st["destination"]["available"] is False
        srv.stop()
    finally:
        img.cleanup()


def test_destination_drive_unavailable_hold_then_publish(tmp_path):
    img = DiskImage(tmp_path / "img", size_mb=40).attach()
    try:
        dest = img.mount / "Drop"
        srv = ServerProc(tmp_path / "srv", dest_root=dest, dest_volume=img.mount, missing_drive="hold").start()
        c = srv.paired_client()
        img.detach()
        data = os.urandom(3 * MiB)
        res = c.upload(BytesSource(data, "held.mov"), chunk_size=MiB)
        assert res.state == "done"
        st = c.get(res.transfer_id).json()
        assert st["held"] is True and st["path"] is None
        assert files_in(srv.fallback) == []
        img.attach()  # plugged back in: the server notices and publishes
        st = wait_for(lambda: (lambda b: b if not b["held"] else None)(c.get(res.transfer_id).json()), timeout=20)
        assert Path(st["path"]).is_relative_to(dest)
        assert Path(st["path"]).read_bytes() == data
        assert list(Path(srv.data / "held").glob("*")) == []
        srv.stop()
    finally:
        img.cleanup()


def test_drive_unplugged_mid_upload(tmp_path):
    img = DiskImage(tmp_path / "img", size_mb=60).attach()
    try:
        dest = img.mount / "Drop"
        srv = ServerProc(tmp_path / "srv", dest_root=dest, dest_volume=img.mount).start()
        c = srv.paired_client()
        src = GeneratedSource(16 * MiB, seed=21, name="mid.mov")
        with pytest.raises(Exception):
            c.upload(src, transfer_id="unplugmid001", chunk_size=MiB, stop_after_chunks=5, max_attempts=1)
        img.detach()
        res = c.upload(src, transfer_id="unplugmid001", chunk_size=MiB, backoff_cap=0.2)
        assert res.state == "done"
        assert Path(res.path).is_relative_to(srv.fallback)
        assert sha256_path(Path(res.path)) == src.sha256()
        srv.stop()
    finally:
        img.cleanup()


# --------------------------------------------------------------------------- power, transport
def test_caffeinate_held_during_transfer_and_released(tmp_path):
    srv = ServerProc(tmp_path / "srv", caffeinate=1, awake_idle=1).start()
    c = srv.paired_client()
    src = GeneratedSource(4 * MiB, seed=22, name="awake.bin")
    tid = "awakecheck01"
    c.create(src, tid, MiB)
    c.put_chunk(tid, 0, src.read(0, MiB))
    assert c.status()["awake"] is True
    out = subprocess.run(["pgrep", "-f", f"caffeinate -i -w {srv.proc.pid}"], capture_output=True, text=True)
    assert out.stdout.strip(), "caffeinate is running, tied to the server pid"
    wait_for(lambda: c.status()["awake"] is False, timeout=15)
    out = subprocess.run(["pgrep", "-f", f"caffeinate -i -w {srv.proc.pid}"], capture_output=True, text=True)
    assert not out.stdout.strip(), "released when idle"
    srv.stop()


def test_https_self_signed_smoke(tmp_path):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                    "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    srv = ServerProc(tmp_path / "srv")
    srv.extra_args = ["--ssl-cert", str(cert), "--ssl-key", str(key)]
    srv.scheme = "https"
    srv.start()
    c = srv.paired_client()
    data = os.urandom(2 * MiB + 1)
    res = c.upload(BytesSource(data, "tls.bin"), chunk_size=MiB)
    assert Path(res.path).read_bytes() == data
    with pytest.raises(httpx.HTTPError):
        httpx.get(srv.url.replace("https", "http") + "/api/v1/health", timeout=2).raise_for_status()
    srv.stop()


def test_binds_loopback_only(server):
    out = subprocess.run(["lsof", "-nP", "-a", "-p", str(server.proc.pid), "-iTCP", "-sTCP:LISTEN"],
                         capture_output=True, text=True)
    lines = [ln for ln in out.stdout.splitlines()[1:] if ln.strip()]
    assert lines, out
    for ln in lines:
        assert "127.0.0.1:" in ln, ln


def test_notifications_batch_and_failure(tmp_path):
    srv = ServerProc(tmp_path / "srv").start()
    c = srv.paired_client()
    for i in range(3):
        c.upload(BytesSource(os.urandom(100), f"n{i}.jpg"))
    wait_for(lambda: any(e.get("event") == "notify" and "3 files saved" in e.get("text", "")
                         for e in srv.log_events()), timeout=10)
    # A failure is announced immediately: three whole-file mismatches make the Mac give up on a file.
    data = os.urandom(1000)
    c.create(BytesSource(data, "broken.bin"), "brokenfile01", 256 * 1024)
    for _ in range(3):
        c.put_chunk("brokenfile01", 0, data)
        c.complete("brokenfile01", "0" * 64)
    wait_for(lambda: any(e.get("event") == "notify" and "broken.bin" in e.get("text", "")
                         and e.get("title") == "Drop: transfer failed" for e in srv.log_events()), timeout=5)
    srv.stop()
