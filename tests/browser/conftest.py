"""Playwright fixtures: the real server + the system Google Chrome (no browser download) in mobile emulation."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))

from harness import ServerProc  # noqa: E402

pw_sync = pytest.importorskip("playwright.sync_api")

PIXEL = {
    "viewport": {"width": 412, "height": 915},
    "device_scale_factor": 2.625,
    "is_mobile": True,
    "has_touch": True,
    "user_agent": "Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/131.0.0.0 Mobile Safari/537.36",
}


@pytest.fixture(scope="session")
def browser():
    with pw_sync.sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)  # needs `playwright install chromium`
        yield b
        b.close()


@pytest.fixture
def server(tmp_path):
    srv = ServerProc(tmp_path / "srv", chunk_size=1024 * 1024, parallel=3).start()
    yield srv
    srv.stop()


@pytest.fixture
def context(browser):
    ctx = browser.new_context(**PIXEL)
    yield ctx
    ctx.close()


class App:
    """Helpers to drive the Drop page."""

    def __init__(self, page, server):
        self.page = page
        self.server = server
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))

    @property
    def url(self):
        return self.server.url.replace("127.0.0.1", "localhost")

    def open_paired(self):
        code = self.server.pair_code()
        self.page.goto(f"{self.url}/#pair={code}")
        self.page.wait_for_function("() => navigator.serviceWorker.controller !== null || document.readyState === 'complete'")
        self.page.wait_for_selector("#pair[hidden]", state="attached", timeout=10000)
        self.wait_sw()
        return self

    def wait_sw(self):
        self.page.wait_for_function("() => navigator.serviceWorker.ready.then(() => true)", timeout=15000)
        if not self.page.evaluate("!!navigator.serviceWorker.controller"):
            self.page.reload()
            self.page.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=15000)

    def items(self):
        return self.page.eval_on_selector_all(
            "#list li", "els => els.map(e => ({id: e.dataset.id, state: e.dataset.state, "
            "name: e.querySelector('.name').textContent, reason: e.querySelector('.reason').textContent, "
            "meta: e.querySelector('.meta').textContent}))")

    def wait_states(self, states, count=None, timeout=60000):
        states = [states] if isinstance(states, str) else list(states)
        js = """([states, count]) => {
            const lis = [...document.querySelectorAll('#list li')];
            if (count !== null && lis.length !== count) return false;
            return lis.length > 0 && lis.every(li => states.includes(li.dataset.state));
        }"""
        self.page.wait_for_function(js, arg=[states, count], timeout=timeout)
        return self.items()

    def share(self, paths=(), title="", text="", url=""):
        """Simulate Android's share sheet: a multipart POST navigation to the share_target action."""
        self.page.evaluate("""([title, text, url]) => {
            const f = document.createElement('form');
            f.method = 'POST'; f.action = '/share-target'; f.enctype = 'multipart/form-data'; f.id = 'fake-share';
            for (const [k, v] of [['title', title], ['text', text], ['url', url]]) {
                const i = document.createElement('input'); i.type = 'hidden'; i.name = k; i.value = v; f.append(i);
            }
            const fi = document.createElement('input'); fi.type = 'file'; fi.name = 'files'; fi.multiple = true; f.append(fi);
            document.body.append(f);
        }""", [title, text, url])
        if paths:
            self.page.set_input_files("#fake-share input[type=file]", [str(p) for p in paths])
        with self.page.expect_navigation():
            self.page.evaluate("document.getElementById('fake-share').submit()")

    def pick(self, paths):
        self.page.set_input_files("#picker", [str(p) for p in paths])

    def throttle(self, upload_bytes_per_s, latency_ms=20):
        cdp = self.page.context.new_cdp_session(self.page)
        cdp.send("Network.enable")
        cdp.send("Network.emulateNetworkConditions", {
            "offline": False, "latency": latency_ms,
            "downloadThroughput": -1, "uploadThroughput": upload_bytes_per_s,
        })
        return cdp

    @staticmethod
    def cdp_offline(cdp, offline: bool, upload_bytes_per_s=-1):
        cdp.send("Network.emulateNetworkConditions", {
            "offline": offline, "latency": 0, "downloadThroughput": -1, "uploadThroughput": upload_bytes_per_s,
        })

    def records(self):
        return self.page.evaluate("[...window.drop.engine.records.values()]")


@pytest.fixture
def app(context, server):
    page = context.new_page()
    a = App(page, server)
    yield a
    a.server.stop()  # tests may swap in a differently configured server
    assert not [e for e in a.errors if "AbortError" not in e], a.errors
