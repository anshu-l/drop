// The upload engine (FR-3, FR-4, FR-5, FR-7, NFR-8, NFR-9).
//
// Per file: resume handshake (POST /uploads returns what the Mac already holds) -> read the file in slices,
// strictly in order, feeding every slice to the whole-file SHA-256 (also slices the Mac already has, so the
// hash is right after a resume) -> send missing chunks with their own SHA-256, several in flight ->
// POST /complete with the whole-file hash -> wait for "done" / "already on Mac".
// Memory stays at about `parallel` chunk buffers whatever the file size.

import * as outbox from './outbox.js';
import * as opfs from './opfs.js';
import { S, ACTIVE_STATES, END_STATES, RELEASE_COPY_STATES, canTransition, transition } from './states.js';
import { DropError, KIND, classifyReadError } from './errors.js';
import { backoffDelay } from './backoff.js';
import { createFileHasher, fingerprint, sha256Hex } from './hasher.js';
import { SpeedMeter } from './format.js';

const MiB = 1024 * 1024;
const HISTORY_MS = 30 * 24 * 3600 * 1000;
const MAX_RESTARTS = 5;

class Semaphore {
  constructor(n) { this.n = n; this.q = []; }
  setLimit(n) { this.n = n; this._drain(); }
  acquire(signal) {
    return new Promise((resolve, reject) => {
      const entry = { resolve, reject };
      this.q.push(entry);
      if (signal) signal.addEventListener('abort', () => {
        const i = this.q.indexOf(entry);
        if (i >= 0) { this.q.splice(i, 1); reject(new DropError(KIND.CANCELLED, 'Cancelled')); }
      }, { once: true });
      this._drain();
    });
  }
  release() { this.n += 1; this._drain(); }
  _drain() {
    while (this.n > 0 && this.q.length) { this.n -= 1; this.q.shift().resolve(); }
  }
}

function sleep(ms, signal) {
  return new Promise((resolve, reject) => {
    const t = setTimeout(resolve, ms);
    if (signal) signal.addEventListener('abort', () => { clearTimeout(t); reject(new DropError(KIND.CANCELLED, 'Cancelled')); }, { once: true });
  });
}

function rangesToSet(ranges) {
  const s = new Set();
  for (const [a, b] of ranges || []) for (let i = a; i <= b; i += 1) s.add(i);
  return s;
}

const SHARE_HANDOFF_MS = 65000; // the service worker holds shared files for up to 60 s

export class Engine extends EventTarget {
  constructor(api, { fileConcurrency = 3 } = {}) {
    super();
    this.api = api;
    this.records = new Map();
    this.sources = new Map(); // record id -> Blob (live shared File, OPFS copy, or note text)
    this.running = new Map(); // record id -> AbortController
    this.copies = new Map(); // record id -> AbortController
    this.opfsSourced = new Set(); // record ids whose source is the OPFS copy (not a live shared File)
    this.meters = new Map(); // record id -> SpeedMeter
    this.total = new SpeedMeter(5000);
    this.tuning = { chunkSize: 8 * MiB, parallel: 4 };
    this.slots = new Semaphore(this.tuning.parallel);
    this.fileConcurrency = fileConcurrency;
    this.timer = null;
    this.started = false;
    this.wakeLock = null;
    this.lastNetworkError = null;
    this.notice = null; // e.g. storage-full note shown by the UI
  }

  // ------------------------------------------------------------------ state helpers
  emit(id) { this.dispatchEvent(new CustomEvent('change', { detail: { id } })); }

  list() { return [...this.records.values()].sort((a, b) => b.createdAt - a.createdAt); }

  async patch(id, fields) {
    const r = await outbox.update(id, (cur) => ({ ...cur, ...fields, updatedAt: Date.now() }));
    if (r) { this.records.set(id, r); this.emit(id); }
    return r;
  }

  async move(id, to, fields = {}) {
    const r = await outbox.update(id, (cur) => {
      if (cur.state === to) return { ...cur, ...fields, updatedAt: Date.now() };
      if (!canTransition(cur.state, to)) return null;
      return transition(cur, to, fields);
    });
    if (r) {
      this.records.set(id, r);
      if (RELEASE_COPY_STATES.has(to)) await this.releaseCopy(r);
      if (END_STATES.has(to)) this.meters.delete(id);
      this.emit(id);
    }
    return r || this.records.get(id);
  }

  setTuning({ chunk_size: chunkSize, parallel } = {}) {
    if (chunkSize) this.tuning.chunkSize = chunkSize;
    if (parallel && parallel !== this.tuning.parallel) {
      this.slots.setLimit(this.slots.n + (parallel - this.tuning.parallel));
      this.tuning.parallel = parallel;
    }
  }

  speed(id) {
    if (id) { const m = this.meters.get(id); return m ? m.rate() : 0; }
    return this.total.rate();
  }

  // ------------------------------------------------------------------ start-up
  async start() {
    if (this.started) return;
    this.started = true;
    for (const r of await outbox.allRecords()) {
      if (r.diagnostic) { await outbox.deleteRecord(r.id); continue; }  // speed test interrupted on /diagnostics
      this.records.set(r.id, r);
    }
    await this.takeShares();
    await this.housekeeping();
    if (navigator.serviceWorker) {
      navigator.serviceWorker.addEventListener('message', (ev) => {
        if (!ev.data || ev.data.type !== 'shares-available') return;
        // Usually the share navigates *this* window, which then unloads and the new page takes the files.
        // Only a window that is still here a moment later (Drop open twice) takes them itself.
        setTimeout(() => {
          if (!this.unloading) this.takeShares().then(() => this.kick(0, true));
        }, 2500);
      });
    }
    window.addEventListener('pagehide', () => { this.unloading = true; });
    window.addEventListener('online', () => this.kick(0, true));
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') { this.kick(0, true); this.updateWakeLock(); }
    });
    this.kick(0);
    this.dispatchEvent(new Event('ready'));
  }

  // Files handed over by the service worker after a share (records already exist in IndexedDB).
  async takeShares() {
    const reg = navigator.serviceWorker && (await navigator.serviceWorker.getRegistration());
    const sw = navigator.serviceWorker && (navigator.serviceWorker.controller || (reg && reg.active));
    if (!sw) return;
    const shares = await new Promise((resolve) => {
      const ch = new MessageChannel();
      const t = setTimeout(() => resolve([]), 3000);
      ch.port1.onmessage = (ev) => { clearTimeout(t); resolve(ev.data.shares || []); };
      sw.postMessage({ type: 'take-shares' }, [ch.port2]);
    });
    for (const share of shares) {
      if (share.unrecorded) {
        await this.addFiles(share.files.map((f) => f.file), 'share');
        if (share.note) await this.addNote(share.note);
        continue;
      }
      for (const { recordId, file } of share.files) {
        const rec = this.records.get(recordId) || (await outbox.getRecord(recordId));
        if (!rec) continue;
        this.records.set(rec.id, rec);
        this.attach(rec, file);
      }
      // Records without a file (a shared link or text) must reach this window too.
      for (const recordId of share.recordIds || []) {
        if (this.records.has(recordId)) continue;
        const rec = await outbox.getRecord(recordId);
        if (rec) this.records.set(rec.id, rec);
      }
    }
  }

  async housekeeping() {
    const now = Date.now();
    const keepCopies = new Set();
    for (const r of [...this.records.values()]) {
      if (END_STATES.has(r.state) && r.finishedAt && now - r.finishedAt > HISTORY_MS) {
        await outbox.deleteRecord(r.id);
        this.records.delete(r.id);
        continue;
      }
      if (r.opfsName && !RELEASE_COPY_STATES.has(r.state)) keepCopies.add(r.opfsName);
      // A copy that was still being written when the app died is not usable.
      if (r.copy === 'copying' && !this.copies.has(r.id)) {
        await opfs.remove(r.opfsName);
        await this.patch(r.id, { copy: 'skipped', opfsName: null });
      }
    }
    // Copies started while this ran (new shares) are named after their record and tracked in this.copies.
    for (const name of await opfs.list()) {
      const live = this.records.get(name);
      const inUse = this.copies.has(name) || (live && live.opfsName && !RELEASE_COPY_STATES.has(live.state));
      if (!keepCopies.has(name) && !inUse) await opfs.remove(name);
    }
  }

  // ------------------------------------------------------------------ adding work
  async addFiles(files, origin = 'picker') {
    const items = [...files].map((f) => ({ kind: 'file', name: f.name || 'file', size: f.size, type: f.type, lastModified: f.lastModified }));
    const recs = await outbox.recordShared(items, origin);
    recs.forEach((rec, i) => { this.records.set(rec.id, rec); this.attach(rec, files[i]); this.emit(rec.id); });
    this.kick(0);
    return recs;
  }

  async addNote(note) {
    const [rec] = await outbox.recordShared([note], 'note');
    this.records.set(rec.id, rec);
    this.emit(rec.id);
    this.kick(0);
    return rec;
  }

  attach(rec, file) {
    this.sources.set(rec.id, file);
    if (rec.kind === 'file' && rec.copy === 'none') this.startCopy(rec, file);
  }

  // Copy into OPFS in parallel with the upload (the upload reads the live File, never waits for the copy).
  async startCopy(rec, file) {
    const id = rec.id;
    if (!(await opfs.canStore(file.size))) {
      await this.patch(id, { copy: 'skipped', direct: true });
      this.notice = 'Phone storage is too full to keep a copy of some files. They upload while Drop stays open; keep Drop open until they finish.';
      this.dispatchEvent(new Event('notice'));
      return;
    }
    const ctrl = new AbortController();
    this.copies.set(id, ctrl);
    await this.patch(id, { copy: 'copying', opfsName: id });
    try {
      await opfs.copyIn(file, id, { signal: ctrl.signal });
      const r = await this.patch(id, { copy: 'complete' });
      if (r && RELEASE_COPY_STATES.has(r.state)) await opfs.remove(id);
    } catch (err) {
      await opfs.remove(id);
      const r = await this.patch(id, { copy: 'skipped', direct: true, opfsName: null });
      if (err && err.name !== 'AbortError' && r && !END_STATES.has(r.state)) {
        this.notice = 'Phone storage filled up while saving a copy. That file uploads while Drop stays open; keep Drop open until it finishes.';
        this.dispatchEvent(new Event('notice'));
      }
    } finally {
      this.copies.delete(id);
    }
  }

  async releaseCopy(rec) {
    const c = this.copies.get(rec.id);
    if (c) c.abort();
    if (rec.opfsName) await opfs.remove(rec.opfsName);
    if (rec.kind === 'file' && rec.copy !== 'none') {
      await outbox.update(rec.id, (r) => ({ ...r, opfsName: null, copy: r.copy === 'complete' ? 'released' : r.copy }));
      const fresh = await outbox.getRecord(rec.id);
      if (fresh) this.records.set(rec.id, fresh);
    }
    // Forget the bytes: an OPFS-backed source is gone now; a live shared File is kept while the app is open
    // for expired files so Retry can still send it (the PRD deletes only the stored copy).
    if (this.opfsSourced.has(rec.id) || [S.DONE, S.ALREADY, S.CANCELLED].includes(rec.state)) {
      this.sources.delete(rec.id);
      this.opfsSourced.delete(rec.id);
    }
  }

  async sourceFor(rec) {
    if (this.sources.has(rec.id)) return this.sources.get(rec.id);
    if (rec.kind === 'note' && rec.noteText != null) {
      const b = new Blob([rec.noteText], { type: 'text/plain' });
      this.sources.set(rec.id, b);
      return b;
    }
    if (rec.copy === 'complete' && rec.opfsName) {
      const f = await opfs.getFile(rec.opfsName);
      if (f && f.size === rec.size) { this.sources.set(rec.id, f); this.opfsSourced.add(rec.id); return f; }
    }
    return null;
  }

  // ------------------------------------------------------------------ scheduling
  kick(delay = 0, resetBackoff = false) {
    if (resetBackoff) {
      for (const r of this.records.values()) if (r.state === S.PAUSED) r.nextAttemptAt = 0;
    }
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.pump(), delay);
  }

  pump() {
    if (!this.started) return;
    const now = Date.now();
    let nextWake = Infinity;
    const candidates = [...this.records.values()].sort((a, b) => a.createdAt - b.createdAt);
    for (const r of candidates) {
      if (this.running.has(r.id)) continue;
      if (r.cancelPending) { this.sendPendingCancel(r); continue; }
      if (![S.QUEUED, S.PAUSED, S.UPLOADING, S.VERIFYING].includes(r.state)) continue;
      if (r.state === S.PAUSED && r.nextAttemptAt > now) { nextWake = Math.min(nextWake, r.nextAttemptAt); continue; }
      if (this.running.size >= this.fileConcurrency) break;
      this.run(r.id);
    }
    if (nextWake < Infinity) {
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.pump(), Math.max(50, nextWake - now));
    }
    this.updateWakeLock();
  }

  run(id) {
    const ctrl = new AbortController();
    this.running.set(id, ctrl);
    this.uploadOne(id, ctrl.signal)
      .catch((err) => this.handleError(id, err))
      .finally(() => {
        this.running.delete(id);
        this.updateWakeLock();
        this.kick(0);
      });
  }

  // ------------------------------------------------------------------ one file
  async uploadOne(id, signal) {
    let rec = this.records.get(id);
    if (!navigator.onLine) throw new DropError(KIND.TEMPORARY, 'This phone is offline.', 'Turn on Wi-Fi or mobile data. Your files wait in the outbox.', { network: true, diagnosis: 'phone_offline' });
    let src = await this.sourceFor(rec);
    if (!src && rec.origin === 'share' && Date.now() - rec.createdAt < SHARE_HANDOFF_MS) {
      // A fresh share whose file the service worker may still be holding: ask again before giving up.
      await this.takeShares();
      src = await this.sourceFor(this.records.get(id));
      if (!src) throw new DropError(KIND.TEMPORARY, 'Waiting for the shared file…', 'Nothing to do.');
    }
    if (!src) return this.resolveWithoutSource(rec, signal);

    if (!rec.fingerprint && rec.kind === 'file') {
      let fp;
      try { fp = await fingerprint(src, rec.name); } catch (e) { throw classifyReadError(e); }
      rec = await this.patch(id, { fingerprint: fp });
    }
    const info = await this.api.create({
      transfer_id: rec.transferId,
      name: rec.name,
      size: rec.size,
      mtime: rec.lastModified,
      mime: rec.type,
      fingerprint: rec.fingerprint,
      chunk_size: this.tuning.chunkSize,
      diagnostic: !!rec.diagnostic,
      retry: !!rec.retryRequested,
    }, { signal });
    this.lastNetworkError = null;
    if (rec.retryRequested) rec = await this.patch(id, { retryRequested: false });
    if (info.transfer_id !== rec.transferId || info.likely_duplicate !== rec.likelyDuplicate) {
      // Adopted an unfinished upload of the same file (re-share) or got an early duplicate hint.
      rec = await this.patch(id, { transferId: info.transfer_id, likelyDuplicate: !!info.likely_duplicate, resumed: !!info.adopted || rec.resumed });
    }
    if (info.state === 'done' || info.state === 'already_on_mac') return this.finish(id, info);
    if (info.state === 'verifying') {
      await this.move(id, S.VERIFYING, { bytesConfirmed: rec.size });
      return this.finish(id, await this.poll(rec.transferId, signal));
    }
    if (info.state === 'failed') throw new DropError(KIND.PERMANENT, info.reason || 'The Mac could not save this file.', 'Tap Retry.');
    if (info.state === 'expired') throw new DropError(KIND.EXPIRED, 'The Mac removed this partial upload after 7 days.', 'Tap Retry.');

    const cs = info.chunk_size;
    const n = info.num_chunks;
    const have = rangesToSet(info.received);
    let confirmed = info.received_bytes || 0;
    rec = await this.move(id, S.UPLOADING, { bytesConfirmed: confirmed, reason: null, nextStep: null });
    const meter = this.meters.get(id) || new SpeedMeter(5000);
    this.meters.set(id, meter);

    const hasher = await createFileHasher();
    const inflight = new Set();
    let firstErr = null;
    let lastPersist = 0;
    for (let idx = 0; idx < n; idx += 1) {
      if (firstErr) break;
      if (signal.aborted) throw new DropError(KIND.CANCELLED, 'Cancelled');
      const start = idx * cs;
      const end = Math.min(rec.size, start + cs);
      let buf;
      try {
        buf = await src.slice(start, end).arrayBuffer();
      } catch (e) {
        const err = classifyReadError(e);
        if (this.opfsSourced.has(id)) err.fromCopy = true;
        throw err;
      }
      if (buf.byteLength !== end - start) throw new DropError(KIND.UNREADABLE, 'The phone can no longer read this file.', 'Share it to Drop again; it resumes where it stopped.', { fromCopy: this.opfsSourced.has(id) });
      hasher.update(buf);
      if (have.has(idx)) continue;
      while (inflight.size >= (rec.slowLink ? 1 : this.tuning.parallel)) await Promise.race(inflight);
      if (firstErr) break;
      await this.slots.acquire(signal);
      const p = this.sendChunk(rec.transferId, idx, buf, signal)
        .then(async () => {
          const len = end - start;
          confirmed += len;
          meter.add(len);
          this.total.add(len);
          const r = this.records.get(id);
          if (r) r.bytesConfirmed = confirmed;
          // Progress: earlier network blips no longer lengthen the next wait.
          if (r && r.attempts) { lastPersist = Date.now(); await this.patch(id, { bytesConfirmed: confirmed, attempts: 0 }); }
          else if (Date.now() - lastPersist > 1000) { lastPersist = Date.now(); await this.patch(id, { bytesConfirmed: confirmed }); } else this.emit(id);
        })
        .catch((e) => { if (!firstErr) firstErr = e; })
        .finally(() => { this.slots.release(); inflight.delete(p); });
      inflight.add(p);
      buf = null;
    }
    await Promise.all([...inflight]);
    if (firstErr) throw firstErr;
    const sha = hasher.hex();
    rec = await this.move(id, S.VERIFYING, { bytesConfirmed: rec.size, sha256: sha });
    let out = await this.api.complete(rec.transferId, sha, { signal });
    if (out.state === 'verifying') out = await this.poll(rec.transferId, signal);
    if (out.state === 'uploading') throw new DropError(KIND.RESTART, 'The Mac asked for parts again.', '');
    return this.finish(id, out);
  }

  async sendChunk(tid, idx, buf, signal) {
    const sha = await sha256Hex(buf);
    for (let attempt = 0; ; attempt += 1) {
      try {
        await this.api.putChunk(tid, idx, buf, sha, { signal });
        return;
      } catch (e) {
        if (e.kind === KIND.TEMPORARY && e.retryNow && attempt < 5) continue; // damaged chunk: re-send just it
        if (e.kind === KIND.TEMPORARY && !e.network && attempt < 2) { await sleep(backoffDelay(attempt, { base: 500, cap: 4000 }), signal); continue; }
        throw e;
      }
    }
  }

  async poll(tid, signal) {
    for (let i = 0; ; i += 1) {
      const st = await this.api.get(tid, { signal });
      if (st.state !== 'verifying') {
        if (st.state === 'failed') throw new DropError(KIND.PERMANENT, st.reason || 'The Mac could not save this file.', 'Tap Retry.');
        if (st.state === 'expired') throw new DropError(KIND.EXPIRED, 'The Mac removed this partial upload.', 'Tap Retry.');
        if (st.state === 'uploading') throw new DropError(KIND.RESTART, 'The Mac asked for parts again.', '');
        return st;
      }
      await sleep(Math.min(2000, 300 + i * 100), signal);
    }
  }

  // The phone no longer has the bytes (app was closed before the copy finished, or no copy possible).
  // Ask the Mac first: it may already have finished the file.
  async resolveWithoutSource(rec, signal) {
    let st = null;
    try {
      st = await this.api.get(rec.transferId, { signal });
    } catch (e) {
      if (e.kind !== KIND.RESTART) throw e; // unknown transfer -> falls through to needs re-share
    }
    if (st && (st.state === 'done' || st.state === 'already_on_mac')) return this.finish(rec.id, st);
    if (st && st.state === 'verifying') {
      await this.move(rec.id, S.VERIFYING, { bytesConfirmed: rec.size });
      return this.finish(rec.id, await this.poll(rec.transferId, signal));
    }
    const why = rec.direct
      ? 'Drop was closed before this file finished (it was too large to keep a copy on the phone).'
      : 'Drop was closed before it could keep a copy of this file.';
    await this.move(rec.id, S.NEEDS_RESHARE, { reason: why, nextStep: 'Share the file to Drop again; it continues from where it stopped.' });
  }

  async finish(id, info) {
    // Only an explicit success from the Mac, for the content this phone hashed, may mark a file safe:
    // anything else must never release the phone's copy.
    if (info.state === 'failed') throw new DropError(KIND.PERMANENT, info.reason || 'The Mac could not save this file.', 'Tap Retry.');
    if (info.state === 'expired') throw new DropError(KIND.EXPIRED, 'The Mac removed this partial upload.', 'Tap Retry.');
    if (info.state !== 'done' && info.state !== 'already_on_mac') {
      throw new DropError(KIND.TEMPORARY, 'The Mac has not confirmed this file yet.', 'Drop checks again on its own.');
    }
    const mine = this.records.get(id)?.sha256;
    if (mine && info.sha256 && info.sha256 !== mine) {
      throw new DropError(KIND.RESTART, 'The Mac holds a different file under this transfer.', 'Drop sends the file again.', { newTransfer: true });
    }
    const state = info.state === 'already_on_mac' ? S.ALREADY : S.DONE;
    await this.move(id, state, {
      path: info.path || null,
      held: !!info.held,
      bytesConfirmed: info.size ?? this.records.get(id).size,
      reason: info.held ? 'Safe on the Mac; it moves to the destination drive when that is connected.' : null,
      nextStep: null,
    });
  }

  async handleError(id, err) {
    const rec = this.records.get(id);
    if (!rec || END_STATES.has(rec.state)) return;
    const kind = err && err.kind ? err.kind : KIND.TEMPORARY;
    const message = (err && err.message) || 'Something went wrong.';
    const nextStep = (err && err.nextStep) || 'Drop will retry on its own.';
    if (err && err.network) {
      this.lastNetworkError = { message, nextStep, diagnosis: err.diagnosis, at: Date.now() };
      this.dispatchEvent(new Event('connection'));
    }
    switch (kind) {
      case KIND.CANCELLED:
        return;
      case KIND.EXPIRED:
        await this.move(id, S.EXPIRED, { reason: message, nextStep: 'Tap Retry to send it again.' });
        return;
      case KIND.UNREADABLE:
        if (rec.copy === 'complete' && rec.opfsName && !this.opfsSourced.has(id) && !err.fromCopy) {
          this.sources.delete(id);  // sourceFor() now opens the phone's complete copy
          await this.move(id, S.PAUSED, { reason: 'Continuing from the copy Drop kept on the phone.', nextStep: 'Nothing to do.', nextAttemptAt: 0 });
          return;
        }
        await this.move(id, S.NEEDS_RESHARE, { reason: message, nextStep });
        return;
      case KIND.PERMANENT:
        await this.move(id, S.FAILED, { reason: message, nextStep: nextStep || 'Tap Retry.' });
        return;
      case KIND.RESTART: {
        if (err.newTransfer) {
          // Start over under a fresh transfer ID (never adopt by fingerprint again for this item).
          await this.patch(id, { transferId: outbox.newId(), sha256: null });
        }
        const restarts = (rec.restarts || 0) + 1;
        if (restarts > MAX_RESTARTS) {
          await this.move(id, S.FAILED, { reason: 'The Mac kept rejecting this file during verification.', nextStep: 'Tap Retry, or share the file again.', restarts });
        } else {
          await this.move(id, S.PAUSED, { reason: 'Re-sending after a check on the Mac.', nextStep: 'Nothing to do.', restarts, nextAttemptAt: 0 });
        }
        return;
      }
      case KIND.AUTH:
        await this.move(id, S.PAUSED, { reason: message, nextStep, nextAttemptAt: Date.now() + 60000 });
        this.dispatchEvent(new Event('auth'));
        return;
      default: {
        const attempts = (rec.attempts || 0) + 1;
        // A chunk that timed out on a slow link: send this file one chunk at a time from now on.
        if (err && err.network && err.diagnosis === 'mac_unreachable' && err.timedOut && !rec.slowLink) {
          await this.patch(id, { slowLink: true });
        }
        const delay = backoffDelay(Math.min(attempts, 7), { base: 1000, cap: 60000 });
        await this.move(id, S.PAUSED, { reason: message, nextStep, attempts, nextAttemptAt: Date.now() + delay });
        if (!(err && err.kind)) console.error('drop: unexpected error', err);
      }
    }
  }

  // ------------------------------------------------------------------ user actions
  async retry(id) {
    const rec = this.records.get(id);
    if (!rec) return;
    if (rec.state === S.FAILED || rec.state === S.EXPIRED) {
      await this.move(id, S.QUEUED, { reason: null, nextStep: null, attempts: 0, restarts: 0, nextAttemptAt: 0, retryRequested: true });
    } else if (rec.state === S.PAUSED) {
      await this.patch(id, { nextAttemptAt: 0, attempts: 0 });
    }
    this.kick(0);
  }

  async cancel(id) {
    const rec = this.records.get(id);
    if (!rec || !canTransition(rec.state, S.CANCELLED)) return;
    const ctrl = this.running.get(id);
    if (ctrl) ctrl.abort();
    const now = this.records.get(id);
    if (!now || !canTransition(now.state, S.CANCELLED)) {
      // It reached "verifying" while the button was pressed: the Mac has every piece and saves the file.
      if (now) await this.patch(id, { reason: 'Cancelled too late: the Mac was already saving this file, so it will appear on the Mac.' });
      return;
    }
    // Another item of the same file (shared twice) uses this upload on the Mac: don't delete it there.
    const shared = [...this.records.values()].some((r) => r.id !== id && r.transferId === now.transferId && ACTIVE_STATES.has(r.state));
    await this.move(id, S.CANCELLED, { reason: 'Cancelled on the phone.', nextStep: null, cancelPending: !shared });
    if (!shared) await this.sendPendingCancel(this.records.get(id));
  }

  async sendPendingCancel(rec) {
    if (!rec || !rec.cancelPending || this.cancelling?.has(rec.id)) return;
    this.cancelling = this.cancelling || new Set();
    this.cancelling.add(rec.id);
    try {
      const out = await this.api.cancel(rec.transferId);
      if (out && (out.state === 'done' || out.state === 'already_on_mac')) {
        // Too late: the Mac had already saved it. Say so rather than pretending it was cancelled.
        await outbox.update(rec.id, (r) => ({ ...r, cancelPending: false, reason: 'Cancelled, but the Mac had already saved this file.', path: out.path || null }));
      } else if (out && out.state === 'verifying') {
        // The Mac had every piece and was already checking the file; it finishes saving it.
        await outbox.update(rec.id, (r) => ({ ...r, cancelPending: false, reason: 'Cancelled too late: the Mac was already saving this file, so it will appear on the Mac.' }));
      } else {
        await outbox.update(rec.id, (r) => ({ ...r, cancelPending: false }));
      }
      const fresh = await outbox.getRecord(rec.id);
      if (fresh) { this.records.set(rec.id, fresh); this.emit(rec.id); }
    } catch (_) {
      // Offline: try again later. The Mac also removes abandoned partials after 7 days.
    } finally {
      this.cancelling.delete(rec.id);
    }
  }

  async clear(id) {
    const rec = this.records.get(id);
    if (!rec) return;
    if (!END_STATES.has(rec.state)) return;
    if (rec.state === S.FAILED) {
      await this.move(id, S.CANCELLED, { cancelPending: true });
      await this.sendPendingCancel(this.records.get(id));
    }
    const r = this.records.get(id);
    if (r.cancelPending) return; // keep until the Mac has been told
    await this.releaseCopy(r);
    await outbox.deleteRecord(id);
    this.records.delete(id);
    this.emit(id);
  }

  async clearFinished() {
    for (const r of [...this.records.values()]) {
      if ([S.DONE, S.ALREADY, S.CANCELLED, S.EXPIRED, S.NEEDS_RESHARE].includes(r.state) && !r.cancelPending) {
        await this.clear(r.id);
      }
    }
  }

  // ------------------------------------------------------------------ screen wake lock (FR-7)
  async updateWakeLock() {
    const busy = this.running.size > 0;
    try {
      if (busy && !this.wakeLock && 'wakeLock' in navigator && document.visibilityState === 'visible') {
        this.wakeLock = await navigator.wakeLock.request('screen');
        this.wakeLock.addEventListener('release', () => { this.wakeLock = null; });
      } else if (!busy && this.wakeLock) {
        const w = this.wakeLock;
        this.wakeLock = null;
        await w.release();
      }
    } catch (_) {
      this.wakeLock = null; // not allowed right now (e.g. page hidden); retried on visibilitychange
    }
    this.dispatchEvent(new Event('wakelock'));
  }

  activeCount() {
    return [...this.records.values()].filter((r) => [S.QUEUED, S.UPLOADING, S.PAUSED, S.VERIFYING].includes(r.state)).length;
  }
}
