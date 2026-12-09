"""M1 walking skeleton and protocol basics, against the real server process."""

import hashlib
import os
import time
from pathlib import Path

import httpx
import pytest
from harness import files_in, sha256_path

from drop_server.client import BytesSource, GeneratedSource, MiB


@pytest.mark.parametrize("size", [1, 1000, 256 * 1024 - 1, 256 * 1024, 256 * 1024 + 1, 3 * MiB + 17])
def test_byte_identical(server, client, size):
    data = os.urandom(size)
    res = client.upload(BytesSource(data, f"f{size}.bin"), chunk_size=256 * 1024, parallel=3)
    assert res.state == "done"
    p = Path(res.path)
    assert p.read_bytes() == data
    assert p.parent.name == time.strftime("%Y-%m-%d")
    assert p.parent.parent == server.dest
    assert res.sha256 == hashlib.sha256(data).hexdigest()


def test_zero_byte_file(server, client):
    res = client.upload(BytesSource(b"", "empty.txt"))
    assert res.state == "done"
    assert Path(res.path).stat().st_size == 0
    assert Path(res.path).name == "empty.txt"


def test_video_sized_upload_and_mtime_kept(server, client):
    src = GeneratedSource(48 * MiB + 123, seed=7, name="VID_20261209.mp4")
    src.mtime_ms = 1_600_000_000_000
    res = client.upload(src, chunk_size=4 * MiB, parallel=4)
    assert res.state == "done"
    assert sha256_path(Path(res.path)) == src.sha256()
    assert abs(os.stat(res.path).st_mtime - 1_600_000_000) < 2


def test_requires_pairing(server):
    r = httpx.post(server.url + "/api/v1/uploads", json={})
    assert r.status_code == 401
    assert r.json()["error"] == "not_paired"
    r = httpx.post(server.url + "/api/v1/uploads", json={}, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


def test_wrong_pair_code_and_burn(server):
    server.pair_code()
    for _ in range(5):
        r = httpx.post(server.url + "/api/v1/pair", json={"code": "000000x"}, timeout=10)
        assert r.status_code == 403
    # Codes are burned after 5 wrong guesses.
    r = httpx.post(server.url + "/api/v1/pair", json={"code": "123456"}, timeout=10)
    assert r.status_code == 403
    assert "No pairing code is active" in r.json()["message"]


def test_pair_requires_json(server):
    # A form POST (what any web page can send without CORS) is refused before any code is checked.
    r = httpx.post(server.url + "/api/v1/pair", data={"code": "123456"})
    assert r.status_code == 415


def test_pair_code_single_use(server):
    code = server.pair_code()
    r = httpx.post(server.url + "/api/v1/pair", json={"code": code, "device_name": "phone"})
    assert r.status_code == 200 and len(r.json()["token"]) > 30
    r = httpx.post(server.url + "/api/v1/pair", json={"code": code}, timeout=10)
    assert r.status_code == 403


def test_token_never_logged(server, client):
    client.upload(BytesSource(b"hello", "a.txt"))
    text = (server.logs / "drop.log").read_text()
    assert client.token not in text


def test_complete_is_idempotent(server, client):
    res = client.upload(BytesSource(b"abc" * 1000, "x.txt"))
    r = client.complete(res.transfer_id, res.sha256)
    assert r.status_code == 200 and r.json()["state"] == "done"
    assert len(files_in(server.dest)) == 1


def test_same_name_different_content_numbered(server, client):
    a = client.upload(BytesSource(b"one", "IMG_001.jpg"))
    b = client.upload(BytesSource(b"two", "IMG_001.jpg"))
    c = client.upload(BytesSource(b"three", "IMG_001.jpg"))
    assert Path(a.path).name == "IMG_001.jpg"
    assert Path(b.path).name == "IMG_001 (2).jpg"
    assert Path(c.path).name == "IMG_001 (3).jpg"
    assert Path(a.path).read_bytes() == b"one"


def test_whole_file_mismatch_resets(server, client):
    data = os.urandom(300_000)
    src = BytesSource(data, "m.bin")
    info = client.create(src, "mismatch0001", 256 * 1024)
    for i in range(info["num_chunks"]):
        part = data[i * 256 * 1024:(i + 1) * 256 * 1024]
        assert client.put_chunk("mismatch0001", i, part).status_code == 200
    r = client.complete("mismatch0001", "0" * 64)
    assert r.status_code == 409 and r.json()["error"] == "hash_mismatch"
    st = client.get("mismatch0001").json()
    assert st["state"] == "uploading" and st["received"] == []
    assert files_in(server.dest) == []
    # A normal retry with the same transfer ID then succeeds.
    res = client.upload(src, transfer_id="mismatch0001", chunk_size=256 * 1024)
    assert res.state == "done" and Path(res.path).read_bytes() == data


def test_failed_file_is_never_reported_as_success(server, client):
    """After repeated whole-file mismatches the Mac gives up; every later answer must say failed (never 200)."""
    data = os.urandom(300_000)
    src = BytesSource(data, "f.bin")
    tid = "failedfile01"
    client.create(src, tid, 256 * 1024)
    for attempt in range(3):
        for i in range(2):
            assert client.put_chunk(tid, i, data[i * 256 * 1024:(i + 1) * 256 * 1024]).status_code == 200
        r = client.complete(tid, "0" * 64)
    assert r.status_code == 409 and r.json()["error"] == "failed", r.text
    again = client.complete(tid, "0" * 64)
    assert again.status_code == 409 and again.json()["error"] == "failed"
    assert files_in(server.dest) == []


def test_complete_with_different_hash_after_done_is_refused(server, client):
    data = os.urandom(200_000)
    res = client.upload(BytesSource(data, "d.bin"), transfer_id="donefile0001")
    assert res.state == "done"
    assert client.complete("donefile0001", res.sha256).status_code == 200  # idempotent repeat
    r = client.complete("donefile0001", "1" * 64)
    assert r.status_code == 409 and r.json()["error"] == "sha_conflict"


def test_cancel_removes_partial(server, client):
    src = GeneratedSource(5 * MiB, seed=3, name="c.bin")
    info = client.create(src, "cancel000001", MiB)
    client.put_chunk("cancel000001", 0, src.read(0, MiB))
    staging = list((server.dest / ".drop-staging").iterdir())
    assert len(staging) == 1
    r = client.cancel("cancel000001")
    assert r.json()["state"] == "cancelled"
    assert list((server.dest / ".drop-staging").iterdir()) == []
    assert client.get("cancel000001").status_code == 404
    assert info["state"] == "uploading"


def test_cancel_after_done_keeps_file(server, client):
    res = client.upload(BytesSource(b"keep me", "k.txt"))
    r = client.cancel(res.transfer_id)
    assert r.json()["state"] == "done"
    assert Path(res.path).exists()


def test_input_validation(server, client):
    h = {"Authorization": f"Bearer {client.token}"}
    u = server.url + "/api/v1/uploads"
    assert httpx.post(u, json={"transfer_id": "../../etc", "size": 1}, headers=h).status_code == 400
    assert httpx.post(u, json={"transfer_id": "abcdefgh1", "size": -1}, headers=h).status_code == 413
    assert httpx.post(u, content=b"not json", headers=h).status_code == 400
    assert httpx.post(u, content=b"x" * 300_000, headers=h).status_code == 413
    client.create(BytesSource(b"abc", "v.txt"), "valid0000001", 256 * 1024)
    r = httpx.put(server.url + "/api/v1/uploads/valid0000001/chunks/5", content=b"abc",
                  headers={**h, "X-Chunk-SHA256": hashlib.sha256(b"abc").hexdigest()})
    assert r.status_code == 400
    r = httpx.put(server.url + "/api/v1/uploads/valid0000001/chunks/0", content=b"abcd",
                  headers={**h, "X-Chunk-SHA256": hashlib.sha256(b"abcd").hexdigest()})
    assert r.status_code == 400
    r = httpx.put(server.url + "/api/v1/uploads/valid0000001/chunks/0", content=b"abc", headers=h)
    assert r.status_code == 400  # checksum missing


def test_static_shell_and_headers(server):
    r = httpx.get(server.url + "/")
    assert r.status_code == 200 and "<html" in r.text.lower()
    assert "default-src 'self'" in r.headers["content-security-policy"]
    r = httpx.get(server.url + "/manifest.webmanifest")
    assert r.headers["content-type"].startswith("application/manifest+json")
    r = httpx.get(server.url + "/sw.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_status_endpoint(server, client):
    st = client.status()
    assert st["tuning"]["chunk_size"] > 0
    assert st["destination"]["available"] is True
    assert st["route"]["type"] in ("local", "unknown")
