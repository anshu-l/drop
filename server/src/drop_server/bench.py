"""`scripts/bench`: measure what limits Drop's speed and pick chunk size / parallelism.

Parts:
  1. fsync cost: write N MiB chunks with and without F_FULLFSYNC on the destination disk.
  2. protocol matrix: chunk size x parallel uploads through the real server (diagnostic uploads: verified,
     then discarded), compared with a plain single-request upload (the baseline).
  3. --browser: the real phone engine (web/js/engine.js) in Chrome vs a plain browser upload, under emulated
     network conditions (Chrome DevTools throttling), i.e. the 70% target on a Tailscale-like path.

Results are written to docs/benchmarks/<date>-<label>.md. Against the real path, run on the Mac:
  DROP_TOKEN=<token> scripts/bench --url https://<mac>.ts.net --label campus-wifi
(the token is the one stored by a paired phone; easier: use the phone's Diagnostics -> Speed test).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from . import storage

MiB = 1024 * 1024
REPO = Path(__file__).resolve().parents[3]


def fsync_bench(folder: Path, chunk_mb: int = 8, count: int = 32) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    data = os.urandom(chunk_mb * MiB)
    out = {}
    for mode in ("none", "fsync", "full_fsync"):
        p = folder / f"bench-{mode}.bin"
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        times = []
        t0 = time.perf_counter()
        for i in range(count):
            os.pwrite(fd, data, i * len(data))
            t1 = time.perf_counter()
            if mode == "fsync":
                os.fsync(fd)
            elif mode == "full_fsync":
                storage.full_fsync(fd)
            times.append((time.perf_counter() - t1) * 1000)
        total = time.perf_counter() - t0
        os.close(fd)
        p.unlink()
        out[mode] = {"flush_ms_median": statistics.median(times), "flush_ms_p95": sorted(times)[int(0.95 * count) - 1],
                     "MBps": chunk_mb * count / total}
    return out


def sha_bench(mb: int = 256) -> float:
    data = os.urandom(mb * MiB)
    t0 = time.perf_counter()
    hashlib.sha256(data).hexdigest()
    return mb / (time.perf_counter() - t0)


class _Server:
    def __init__(self, root: Path, port: int):
        self.root = root
        self.port = port
        env = {**os.environ, "DROP_DATA_DIR": str(root / "data"), "DROP_DEST_ROOT": str(root / "dest"),
               "DROP_FALLBACK_ROOT": str(root / "dest"), "DROP_LOG_DIR": str(root / "logs"), "DROP_PORT": str(port),
               "DROP_NOTIFY": "0", "DROP_CAFFEINATE": "0", "DROP_RESERVE_BYTES": "0", "DROP_TAILSCALE_BIN": "/nonexistent"}
        self.env = env
        self.proc = subprocess.Popen([sys.executable, "-m", "drop_server", "serve", "--quiet"], env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        import httpx

        for _ in range(100):
            try:
                httpx.get(f"http://127.0.0.1:{port}/api/v1/health", timeout=1)
                return
            except httpx.HTTPError:
                time.sleep(0.1)
        raise RuntimeError("bench server did not start")

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def token(self) -> str:
        from .client import DropClient

        out = subprocess.run([sys.executable, "-m", "drop_server", "pair", "--no-qr", "--json"], env=self.env,
                             capture_output=True, text=True, check=True)
        code = json.loads(out.stdout.strip().splitlines()[-1])["code"]
        c = DropClient(self.url)
        t = c.pair(code, "bench")
        c.close()
        return t

    def stop(self):
        self.proc.terminate()
        self.proc.wait(20)


def _free_port() -> int:
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def protocol_matrix(url: str, token: str, size_mb: int, chunks: list[int], parallels: list[int],
                    verify: bool = True) -> dict:
    import httpx

    from .client import BytesSource, DropClient

    data = os.urandom(size_mb * MiB)
    c = DropClient(url, token=token, verify=verify, timeout=600)
    # Baseline: one plain upload of the same bytes, read and discarded by the server.
    base = []
    for _ in range(2):
        t0 = time.perf_counter()
        r = c.http.post("/api/v1/diag/sink", content=data, headers=c._h({"Content-Type": "application/octet-stream"}))
        r.raise_for_status()
        base.append(size_mb / (time.perf_counter() - t0))
    baseline = max(base)
    rows = []
    for cs in chunks:
        for par in parallels:
            src = BytesSource(data, "bench.bin")
            tid = uuid.uuid4().hex
            orig_create = c.create

            def create(src_, transfer_id, chunk_size, retry=False, _o=orig_create):
                r = c._req("POST", "/uploads", json={"transfer_id": transfer_id, "name": src_.name, "size": src_.size,
                                                     "chunk_size": chunk_size, "diagnostic": True})
                return r.json()

            c.create = create
            t0 = time.perf_counter()
            res = c.upload(src, transfer_id=tid, chunk_size=cs * MiB, parallel=par)
            secs = time.perf_counter() - t0
            c.create = orig_create
            assert res.state == "done"
            rows.append({"chunk_mb": cs, "parallel": par, "MBps": size_mb / secs, "ratio": size_mb / secs / baseline})
    c.close()
    _ = httpx
    return {"baseline_MBps": baseline, "rows": rows}


def browser_bench(url: str, token: str, size_mb: int, profiles: list[dict], combos: list[tuple[int, int]]) -> list:
    from playwright.sync_api import sync_playwright

    results = []
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(channel="chrome", headless=True)
        except Exception:
            b = p.chromium.launch(headless=True)
        ctx = b.new_context()
        page = ctx.new_page()
        page.goto(url + "/diagnostics.html")
        page.evaluate("""async (t) => { const m = await import('/js/outbox.js'); await m.kvSet('token', t); }""", token)
        page.reload()
        page.wait_for_function("() => !!window.dropDiag")
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")
        for prof in profiles:
            cdp.send("Network.emulateNetworkConditions", {
                "offline": False, "latency": prof["latency_ms"], "downloadThroughput": -1,
                "uploadThroughput": prof["MBps"] * MiB})
            base = page.evaluate("""async (mb) => { const b = window.dropDiag.randomBlob(mb*1024*1024);
                const r = await window.dropDiag.baselineUpload(b); return r.bps; }""", size_mb)
            for cs, par in combos:
                eng = page.evaluate("""async ([mb, cs, par]) => { const b = window.dropDiag.randomBlob(mb*1024*1024);
                    const r = await window.dropDiag.engineUpload(b, {chunk_size: cs*1024*1024, parallel: par});
                    return r.bps; }""", [size_mb, cs, par])
                results.append({"profile": prof["name"], "chunk_mb": cs, "parallel": par,
                                "baseline_MBps": base / MiB, "engine_MBps": eng / MiB, "ratio": eng / base})
        b.close()
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts/bench")
    ap.add_argument("--url", help="Drop server URL (default: start a temporary local server)")
    ap.add_argument("--token", default=os.environ.get("DROP_TOKEN"),
                    help="device token (with --url); prefer the DROP_TOKEN environment variable, which stays out of "
                         "`ps` and shell history")
    ap.add_argument("--label", default=None, help="network/route label for the report, e.g. campus-wifi-relayed")
    ap.add_argument("--size-mb", type=int, default=256)
    ap.add_argument("--chunks", default="2,4,8,16,32")
    ap.add_argument("--parallel", default="1,2,4,6")
    ap.add_argument("--browser", action="store_true", help="also run the Chrome engine-vs-baseline bench")
    ap.add_argument("--browser-size-mb", type=int, default=48)
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)
    chunks = [int(x) for x in args.chunks.split(",")]
    pars = [int(x) for x in args.parallel.split(",")]
    tmp = Path(tempfile.mkdtemp(prefix="drop-bench-"))
    srv = None
    url, token = args.url, args.token
    if not url:
        srv = _Server(tmp, _free_port())
        url, token = srv.url, srv.token()
    label = args.label or ("loopback" if srv else "remote")
    report = {"date": time.strftime("%Y-%m-%d %H:%M"), "label": label, "url": "local temporary server" if srv else url,
              "machine": f"{platform.machine()} macOS {platform.mac_ver()[0]}, Python {platform.python_version()}"}
    try:
        print("fsync cost (8 MiB chunks on the destination disk)…", flush=True)
        report["fsync"] = fsync_bench(tmp / "fsync")
        report["sha256_MBps"] = sha_bench()
        print(f"protocol matrix ({args.size_mb} MB)…", flush=True)
        report["matrix"] = protocol_matrix(url, token, args.size_mb, chunks, pars, verify=not url.startswith("https://127"))
        if args.browser:
            print("browser engine vs baseline under emulated networks…", flush=True)
            profiles = [
                {"name": "wifi-direct ~20 MB/s, 15 ms", "MBps": 20, "latency_ms": 15},
                {"name": "relayed ~4 MB/s, 80 ms", "MBps": 4, "latency_ms": 80},
            ]
            combos = [(4, 2), (8, 2), (8, 4), (16, 4)]
            report["browser"] = browser_bench(url.replace("127.0.0.1", "localhost"), token, args.browser_size_mb,
                                              profiles, combos)
    finally:
        if srv:
            srv.stop()
    md = render(report)
    print(md)
    if not args.no_write:
        out = REPO / "docs" / "benchmarks" / f"{time.strftime('%Y-%m-%d')}-{label}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md)
        (out.with_suffix(".json")).write_text(json.dumps(report, indent=2))
        print(f"\nWritten to {out}")
    return 0


def render(r: dict) -> str:
    lines = [f"# Benchmark: {r['label']}", "", f"- Date: {r['date']}", f"- Route/network: {r['label']} ({r['url']})",
             f"- Machine: {r['machine']}", ""]
    f = r["fsync"]
    lines += ["## Disk flush cost (8 MiB chunks)", "", "| mode | median flush ms | p95 ms | MB/s |", "|---|---|---|---|"]
    for k, v in f.items():
        lines.append(f"| {k} | {v['flush_ms_median']:.1f} | {v['flush_ms_p95']:.1f} | {v['MBps']:.0f} |")
    lines += ["", f"SHA-256 (hashlib, one core): {r['sha256_MBps']:.0f} MB/s", ""]
    m = r["matrix"]
    lines += ["## Protocol: chunk size x parallel (Python client, diagnostic uploads)", "",
              f"Baseline (plain single upload, discarded): **{m['baseline_MBps']:.0f} MB/s**", "",
              "| chunk MiB | parallel | MB/s | % of baseline |", "|---|---|---|---|"]
    for row in m["rows"]:
        lines.append(f"| {row['chunk_mb']} | {row['parallel']} | {row['MBps']:.0f} | {row['ratio'] * 100:.0f}% |")
    if r.get("browser"):
        lines += ["", "## Phone engine in Chrome vs plain browser upload (emulated network)", "",
                  "| profile | chunk MiB | parallel | baseline MB/s | engine MB/s | % of baseline |", "|---|---|---|---|---|---|"]
        for row in r["browser"]:
            lines.append(f"| {row['profile']} | {row['chunk_mb']} | {row['parallel']} | {row['baseline_MBps']:.1f} | "
                         f"{row['engine_MBps']:.1f} | {row['ratio'] * 100:.0f}% |")
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
