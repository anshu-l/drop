"""Browser tests: the real PWA in Chrome (mobile emulation) against the real server."""

import hashlib
import os
import time
from pathlib import Path

import pytest
from conftest import App
from harness import ServerProc, files_in, sha256_path

pytestmark = pytest.mark.browser


def make_file(path: Path, size: int, seed: int = 0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        left = size
        block = hashlib.sha256(str(seed).encode()).digest() * 32768  # 1 MiB pattern
        i = 0
        while left > 0:
            b = bytes([i % 256]) + block[1:]
            f.write(b[:min(left, len(b))])
            left -= len(b)
            i += 1
    return path


def test_share_target_records_and_uploads(app, tmp_path):
    app.open_paired()
    a = make_file(tmp_path / "in" / "IMG_0001.jpg", 300_000, 1)
    b = make_file(tmp_path / "in" / "डॉक्यूमेंट 😀.pdf", 2_500_000, 2)
    app.share([a, b])
    assert "/?share=" not in app.page.url  # URL cleaned
    items = app.wait_states(["done"], count=2)
    assert {i["name"] for i in items} == {"IMG_0001.jpg", "डॉक्यूमेंट 😀.pdf"}
    out = {p.name: p for p in files_in(app.server.dest)}
    assert sha256_path(out["IMG_0001.jpg"]) == sha256_path(a)
    assert sha256_path(out["डॉक्यूमेंट 😀.pdf"]) == sha256_path(b)
    # Stored copies are released once done.
    assert app.page.evaluate("import('/js/opfs.js').then(m => m.list())") == []


def test_share_into_second_window_is_sent_by_the_window_holding_the_engine(app, tmp_path):
    """Drop open twice: the share lands in the waiting window; the window that runs the engine sends it."""
    app.open_paired()
    second = App(app.page.context.new_page(), app.server)
    second.page.goto(app.url + "/")
    second.page.wait_for_selector('[data-banner="other-window"]', timeout=10000)
    f = make_file(tmp_path / "in" / "second-window.jpg", 400_000, 7)
    second.share([f])
    second.page.wait_for_selector('[data-banner="other-window"]', timeout=10000)  # still waiting
    items = app.wait_states(["done"], count=1, timeout=30000)
    assert items[0]["name"] == "second-window.jpg"
    out = {p.name: p for p in files_in(app.server.dest)}
    assert sha256_path(out["second-window.jpg"]) == sha256_path(f)
    # The first window closes: the second takes over the engine and drops the banner.
    app.page.close()
    second.page.wait_for_selector('[data-banner="other-window"]', state="detached", timeout=10000)
    assert second.wait_states(["done"], count=1)
    assert not second.errors, second.errors


def test_share_record_written_by_service_worker_before_page(app, tmp_path):
    """The SW writes the outbox record before redirecting, so a share survives the page never loading."""
    app.open_paired()
    app.page.route("**/?share=*", lambda route: route.abort())  # the page never loads after the share
    f = make_file(tmp_path / "in" / "lost.bin", 10_000)
    try:
        app.share([f])
    except Exception:
        pass
    app.page.unroute("**/?share=*")
    app.page.goto(app.url + "/")
    # Record exists; the SW may still hold the file (then it uploads), or the file is gone: then the item waits
    # for the hand-over (paused, up to 65 s) and becomes needs re-share. Never forgotten.
    items = app.wait_states(["done", "needs_reshare", "paused"], count=1, timeout=20000)
    assert items[0]["name"] == "lost.bin"
    if items[0]["state"] == "paused":
        assert "Waiting for the shared file" in items[0]["reason"]


def test_shared_text_becomes_note(app):
    app.open_paired()
    app.share(title="Cool article", text="Have a look", url="https://example.com/x")
    items = app.wait_states(["done"], count=1)
    assert items[0]["name"].startswith("Cool article ") and items[0]["name"].endswith(".txt")
    [note] = files_in(app.server.dest)
    assert note.read_text() == "Cool article\n\nHave a look\n\nhttps://example.com/x\n"


def test_choose_files_picker(app, tmp_path):
    app.open_paired()
    paths = [make_file(tmp_path / "p" / f"photo{i}.jpg", 50_000 + i, i) for i in range(5)]
    app.pick(paths)
    app.wait_states(["done"], count=5)
    assert len(files_in(app.server.dest)) == 5


def test_zero_byte_and_same_file_twice(app, tmp_path):
    app.open_paired()
    z = tmp_path / "z" / "empty.txt"
    z.parent.mkdir()
    z.write_bytes(b"")
    app.pick([z])
    app.wait_states(["done"], count=1)
    app.pick([z])
    items = app.wait_states(["done", "already_on_mac"], count=2)
    assert sorted(i["state"] for i in items) == ["already_on_mac", "done"]
    assert len(files_in(app.server.dest)) == 1


def test_offline_shell_and_diagnosis_then_resume(app, tmp_path, context):
    app.open_paired()
    app.server.stop()
    app.page.reload()  # served from the service worker cache: the Mac is unreachable
    app.page.wait_for_selector("[data-banner=offline]", timeout=20000)
    text = app.page.inner_text("[data-banner=offline]")
    assert "Tailscale" in text or "not answering" in text
    f = make_file(tmp_path / "o" / "waiting.mov", 500_000)
    app.pick([f])
    app.wait_states(["paused"], count=1, timeout=20000)
    context.set_offline(True)
    app.page.evaluate("window.dispatchEvent(new Event('offline'))")
    app.page.wait_for_function("() => document.querySelector('[data-banner=offline]')?.textContent.includes('offline')")
    context.set_offline(False)
    app.server.start()
    app.page.click("#conn")  # same as the app noticing the network is back
    app.wait_states(["done"], count=1, timeout=60000)
    assert sha256_path(files_in(app.server.dest)[0]) == sha256_path(f)


def test_reload_mid_upload_resumes_from_phone_copy(app, tmp_path):
    app.open_paired()
    f = make_file(tmp_path / "r" / "VID_big.mp4", 24 * 1024 * 1024, 5)
    cdp = app.throttle(3 * 1024 * 1024)
    app.pick([f])
    app.page.wait_for_function(
        "() => [...window.drop.engine.records.values()].some(r => r.copy === 'complete' && r.bytesConfirmed >= 4*1024*1024)",
        timeout=60000)
    cdp.detach()
    before = app.server.paired_client().status()["stats"]["chunks_ok"]
    app.page.reload()
    items = app.wait_states(["done"], count=1, timeout=90000)
    assert "resumed" in items[0]["meta"] or before > 0
    st = app.server.paired_client().status()["stats"]
    assert st["chunks_ok"] <= 24 + 3  # at most the chunks in flight were re-sent
    assert sha256_path(files_in(app.server.dest)[0]) == sha256_path(f)


def test_server_killed_mid_upload(app, tmp_path):
    app.open_paired()
    f = make_file(tmp_path / "k" / "clip.mp4", 16 * 1024 * 1024, 9)
    cdp = app.throttle(2 * 1024 * 1024)
    app.pick([f])
    app.page.wait_for_function("() => [...window.drop.engine.records.values()].some(r => r.bytesConfirmed >= 3*1024*1024)",
                               timeout=60000)
    app.server.kill()
    app.wait_states(["paused"], count=1, timeout=30000)
    app.server.start()
    cdp.detach()
    app.page.click("#conn")
    app.wait_states(["done"], count=1, timeout=90000)
    assert sha256_path(files_in(app.server.dest)[0]) == sha256_path(f)
    assert not list((app.server.dest / ".drop-staging").glob("*.part"))


def test_cancel_deletes_partial_on_mac(app, tmp_path):
    app.open_paired()
    f = make_file(tmp_path / "c" / "cancel.bin", 12 * 1024 * 1024, 3)
    cdp = app.throttle(1024 * 1024)
    app.pick([f])
    app.page.wait_for_function("() => [...window.drop.engine.records.values()].some(r => r.bytesConfirmed >= 1024*1024)",
                               timeout=60000)
    app.page.click("#list li button[data-action=cancel]")
    app.wait_states(["cancelled"], count=1)
    cdp.detach()
    app.page.wait_for_function("() => [...window.drop.engine.records.values()].every(r => !r.cancelPending)", timeout=20000)
    assert list((app.server.dest / ".drop-staging").glob("*.part")) == []
    assert files_in(app.server.dest) == []
    app.page.click("#clear-finished")
    app.page.wait_for_function("() => document.querySelectorAll('#list li').length === 0")


def test_storage_full_direct_mode_then_reshare_resumes(app, tmp_path):
    app.open_paired()
    app.page.evaluate("localStorage.setItem('drop.testQuota', '0')")
    f = make_file(tmp_path / "d" / "huge.mkv", 12 * 1024 * 1024, 4)
    cdp = app.throttle(2 * 1024 * 1024)
    app.pick([f])
    app.page.wait_for_selector("[data-banner=storage]")
    app.page.wait_for_function("() => [...window.drop.engine.records.values()].some(r => r.direct && r.bytesConfirmed >= 3*1024*1024)",
                               timeout=60000)
    assert "keep Drop open" in app.items()[0]["meta"]
    cdp.detach()
    app.page.reload()  # the app closed: no copy on the phone
    items = app.wait_states(["needs_reshare"], count=1, timeout=20000)
    assert "Share the file" in app.page.inner_text("#list li .next")
    # Re-share the same file: the Mac matches it by fingerprint and resumes instead of starting over.
    app.share([f])
    app.page.wait_for_function("() => document.querySelectorAll('#list li[data-state=done]').length === 1", timeout=60000)
    rec = [r for r in app.records() if r["state"] == "done"][0]
    assert rec["resumed"] is True
    assert sha256_path(files_in(app.server.dest)[0]) == sha256_path(f)
    assert items[0]["name"] == "huge.mkv"


def test_failed_disk_full_then_retry(app, tmp_path):
    app.server.stop()
    root = app.server.root
    port = app.server.port
    full = ServerProc(root, port=port, chunk_size=1024 * 1024, reserve_bytes=10**15).start()
    app.server = full
    app.open_paired()
    f = make_file(tmp_path / "f" / "big.raw", 2_000_000)
    app.pick([f])
    items = app.wait_states(["failed"], count=1, timeout=30000)
    assert "space" in items[0]["reason"].lower()
    full.stop()
    ok = ServerProc(root, port=port, chunk_size=1024 * 1024).start()
    app.server = ok
    app.page.click("#list li button[data-action=retry]")
    app.wait_states(["done"], count=1, timeout=30000)
    ok.stop()


def test_expired_shows_retry(app, tmp_path):
    app.server.stop()
    root, port = app.server.root, app.server.port
    srv = ServerProc(root, port=port, chunk_size=1024 * 1024, expiry_seconds=4, sweep_interval=0.3).start()
    app.server = srv
    app.open_paired()
    f = make_file(tmp_path / "e" / "slow.bin", 8 * 1024 * 1024)
    cdp = app.throttle(2 * 1024 * 1024)
    app.pick([f])
    app.page.wait_for_function("() => [...window.drop.engine.records.values()].some(r => r.bytesConfirmed >= 1024*1024)",
                               timeout=60000)
    app.cdp_offline(cdp, True)  # no progress -> the Mac expires the partial
    time.sleep(6)
    app.cdp_offline(cdp, False)
    cdp.detach()
    app.page.click("#conn")
    try:
        items = app.wait_states(["expired"], count=1, timeout=30000)
    except Exception:
        print("RECORDS", app.records(), "LOG", [e for e in srv.log_events() if e.get("event") not in ("notify",)][-15:])
        raise
    assert items[0]["state"] == "expired"
    app.page.click("#list li button[data-action=retry]")
    app.wait_states(["done"], count=1, timeout=60000)
    assert sha256_path(files_in(srv.dest)[0]) == sha256_path(f)
    srv.stop()


@pytest.mark.slow
def test_memory_flat_with_large_file(app, tmp_path):
    app.open_paired()
    f = make_file(tmp_path / "m" / "large.mp4", 1024 * 1024 * 1024, 8)
    app.page.evaluate("localStorage.setItem('drop.testQuota', '0')")  # direct mode: no 1 GB copy in the test profile
    app.pick([f])
    peak = 0
    t0 = time.time()
    while time.time() - t0 < 600:
        used = app.page.evaluate("performance.memory ? performance.memory.usedJSHeapSize : 0")
        peak = max(peak, used)
        st = app.items()[0]["state"]
        if st == "done":
            break
        time.sleep(0.5)
    assert app.items()[0]["state"] == "done"
    assert peak < 150 * 1024 * 1024, f"JS heap peaked at {peak / 1e6:.0f} MB"
    assert sha256_path(files_in(app.server.dest)[0]) == sha256_path(f)
    os.unlink(f)
