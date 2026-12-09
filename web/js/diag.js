// Diagnostics: environment, route, baseline vs engine speed, OPFS large-file test, file dates.
import { Api } from './api.js';
import { Engine } from './engine.js';
import { fmtBytes, fmtSpeed } from './format.js';
import { createFileHasher, fingerprint } from './hasher.js';
import * as outbox from './outbox.js';
import { freeQuota } from './opfs.js';

const $ = (id) => document.getElementById(id);
let token = null;
const api = new Api(async () => token);

function randomBlob(size) {
  // One random 1 MiB block repeated: incompressible on the wire (no HTTP compression), cheap to build.
  const block = new Uint8Array(1024 * 1024);
  for (let i = 0; i < block.length; i += 65536) crypto.getRandomValues(block.subarray(i, i + 65536));
  const parts = [];
  let left = size;
  while (left > 0) {
    const n = Math.min(left, block.length);
    parts.push(n === block.length ? block : block.subarray(0, n));
    left -= n;
  }
  return new Blob(parts, { type: 'application/octet-stream' });
}

async function env() {
  const lines = [];
  const est = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : {};
  const persisted = navigator.storage && navigator.storage.persisted ? await navigator.storage.persisted() : false;
  const reg = navigator.serviceWorker ? await navigator.serviceWorker.getRegistration() : null;
  lines.push(`Installed app (standalone): ${matchMedia('(display-mode: standalone)').matches ? 'yes' : 'no (browser tab)'}`);
  lines.push(`Service worker: ${reg && reg.active ? 'active' : 'not active'} · offline shell ${reg && reg.active ? 'ready' : 'not ready'}`);
  lines.push(`Paired: ${token ? 'yes' : 'no'}`);
  lines.push(`Screen Wake Lock: ${'wakeLock' in navigator ? 'supported' : 'not supported'}`);
  lines.push(`Private file storage (OPFS): ${navigator.storage && navigator.storage.getDirectory ? 'supported' : 'not supported'}`);
  lines.push(`Storage quota: ${fmtBytes(est.quota || 0)} · used ${fmtBytes(est.usage || 0)} · free for copies ≈ ${fmtBytes(await freeQuota())}`);
  lines.push(`Persistent storage granted: ${persisted ? 'yes' : 'no'}`);
  lines.push(`Background Fetch API: ${'BackgroundFetchManager' in self ? 'present (not used; see decisions D-010)' : 'absent'}`);
  lines.push(`Network: ${navigator.onLine ? 'online' : 'offline'}${navigator.connection ? ` · ${navigator.connection.effectiveType || ''} · ~${navigator.connection.downlink || '?'} Mbps down (browser estimate)` : ''}`);
  lines.push(`User agent: ${navigator.userAgent}`);
  $('env').textContent = lines.join('\n');
}

async function route() {
  $('route').textContent = 'Checking…';
  try {
    const t0 = performance.now();
    const st = await api.status();
    const rtt = Math.round(performance.now() - t0);
    const r = st.route || {};
    const lines = [
      `Mac reachable: yes (status round trip ${rtt} ms)`,
      `Tailscale route: ${r.type || 'unknown'}${r.detail ? ' · ' + r.detail : ''}`,
      r.type === 'relayed' ? 'Relayed routes are slower. For big batches, connect the Mac to the phone hotspot.' : '',
      `Destination: ${st.destination.available ? st.destination.path : st.destination.fallback + ' (drive missing)'} · ${fmtBytes(st.destination.free_bytes)} free`,
      `Tuning: chunk ${fmtBytes(st.tuning.chunk_size)} × ${st.tuning.parallel} parallel`,
      `Server version: ${st.version}`,
    ];
    $('route').textContent = lines.filter(Boolean).join('\n');
    return st;
  } catch (err) {
    $('route').textContent = `${err.message}\n${err.nextStep || ''}`;
    return null;
  }
}

export async function baselineUpload(blob) {
  const t0 = performance.now();
  await api.sink(blob);
  const s = (performance.now() - t0) / 1000;
  return { seconds: s, bps: blob.size / s };
}

export async function engineUpload(blob, tuning) {
  const engine = new Engine(api);
  if (tuning) engine.setTuning(tuning);
  const [rec] = await outbox.recordShared([{ kind: 'file', name: 'drop-speedtest.bin', size: blob.size, type: 'application/octet-stream' }], 'diag');
  const r = { ...rec, diagnostic: true, copy: 'skipped' };
  await outbox.putRecord(r);
  engine.records.set(r.id, r);
  engine.sources.set(r.id, blob);
  const t0 = performance.now();
  try {
    await engine.uploadOne(r.id, new AbortController().signal);
  } finally {
    await outbox.deleteRecord(r.id);
  }
  const s = (performance.now() - t0) / 1000;
  return { seconds: s, bps: blob.size / s };
}

async function speedTest() {
  const out = $('speed');
  const size = Number($('speed-size').value);
  out.textContent = `Preparing ${fmtBytes(size)} of test data…`;
  const st = await api.status().catch(() => null);
  if (!st) { out.textContent = 'The Mac is not reachable or this phone is not paired.'; return; }
  const blob = randomBlob(size);
  out.textContent += '\nBaseline (plain upload)…';
  const base = await baselineUpload(blob);
  out.textContent += ` ${fmtSpeed(base.bps)} (${base.seconds.toFixed(1)} s)`;
  out.textContent += '\nDrop engine (chunks + checksums + flush + verify)…';
  const eng = await engineUpload(blob, st.tuning);
  const ratio = eng.bps / base.bps;
  out.textContent += ` ${fmtSpeed(eng.bps)} (${eng.seconds.toFixed(1)} s)`;
  const pass = ratio >= 0.7;
  out.textContent += `\n\nDrop reaches ${(ratio * 100).toFixed(0)}% of the baseline → ${pass ? 'PASS' : 'BELOW TARGET'} (target 70%)`;
  out.textContent += `\nRoute: ${st.route.type}${st.route.detail ? ' · ' + st.route.detail : ''}`;
  out.textContent += `\nTuning: chunk ${fmtBytes(st.tuning.chunk_size)} × ${st.tuning.parallel}`;
  const result = { at: new Date().toISOString(), size, baselineBps: base.bps, engineBps: eng.bps, ratio, route: st.route, tuning: st.tuning };
  await outbox.kvSet('baseline', base.bps);
  const hist = (await outbox.kvGet('speedResults')) || [];
  hist.push(result);
  await outbox.kvSet('speedResults', hist.slice(-20));
  out.textContent += `\n\nCopy this line into docs/benchmarks (OWNER_CHECKLIST step):\n${JSON.stringify(result)}`;
  return result;
}

async function storageTest() {
  const out = $('store');
  const size = Number($('store-size').value);
  const free = await freeQuota();
  out.textContent = `Free for copies ≈ ${fmtBytes(free)}. Writing ${fmtBytes(size)}…`;
  const root = await navigator.storage.getDirectory();
  const name = 'drop-storage-test.bin';
  const piece = new Uint8Array(8 * 1024 * 1024);
  const wHash = await createFileHasher();
  const t0 = performance.now();
  try {
    const fh = await root.getFileHandle(name, { create: true });
    const w = await fh.createWritable();
    let written = 0;
    while (written < size) {
      for (let i = 0; i < piece.length; i += 65536) crypto.getRandomValues(piece.subarray(i, i + 65536));
      const n = Math.min(piece.length, size - written);
      const part = piece.subarray(0, n);
      wHash.update(part);
      await w.write(part);
      written += n;
      if (written % (256 * 1024 * 1024) === 0) out.textContent = `Writing… ${fmtBytes(written)}`;
    }
    await w.close();
    const t1 = performance.now();
    const f = await fh.getFile();
    const rHash = await createFileHasher();
    for (let off = 0; off < f.size; off += piece.length) rHash.update(await f.slice(off, off + piece.length).arrayBuffer());
    const ok = f.size === size && rHash.hex() === wHash.hex();
    const t2 = performance.now();
    out.textContent = `${ok ? 'PASS' : 'FAIL'}: wrote ${fmtBytes(size)} in ${((t1 - t0) / 1000).toFixed(1)} s, read back and verified in ${((t2 - t1) / 1000).toFixed(1)} s.\n`
      + (ok ? `Drop can keep copies of files up to about this size, so they survive the app closing.` : 'Read-back did not match.');
  } catch (err) {
    out.textContent = `FAIL at this size: ${err.name}: ${err.message}\nLarger files will upload only while Drop stays open (FR-3 fallback).`;
  } finally {
    try { await root.removeEntry(name); } catch (_) { /* ignore */ }
  }
}

async function dateCheck(file) {
  const fp = await fingerprint(file, file.name);
  $('date').textContent = [
    `Name: ${file.name}`,
    `Size: ${fmtBytes(file.size)} (${file.size} bytes)`,
    `Type: ${file.type || 'unknown'}`,
    `lastModified: ${new Date(file.lastModified).toString()}`,
    `Now:          ${new Date().toString()}`,
    Math.abs(Date.now() - file.lastModified) < 120000 ? 'The date is "just now": Android is probably reporting the share time, not the original date.' : '',
    `Fingerprint: ${fp}`,
  ].filter(Boolean).join('\n');
}

async function main() {
  token = (await outbox.kvGet('token')) || null;
  window.dropDiag = { baselineUpload, engineUpload, randomBlob, api };
  await env();
  await route();
  $('route-btn').addEventListener('click', route);
  $('speed-btn').addEventListener('click', () => speedTest().catch((e) => { $('speed').textContent += `\nError: ${e.message}`; }));
  $('store-btn').addEventListener('click', () => storageTest());
  $('date-file').addEventListener('change', (e) => { if (e.target.files[0]) dateCheck(e.target.files[0]); });
}

main();
