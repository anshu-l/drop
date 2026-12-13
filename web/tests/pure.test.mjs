// Unit tests for the phone app's pure modules. Run with: node --test web/tests
import test from 'node:test';
import assert from 'node:assert/strict';

import { S, LABELS, END_STATES, canTransition, transition, IllegalTransition, RELEASE_COPY_STATES } from '../js/states.js';
import { backoffDelay } from '../js/backoff.js';
import { classifyStatus, classifyReadError, diagnose, KIND } from '../js/errors.js';
import { CURRENT_SCHEMA, migrateRecord, newRecord } from '../js/schema.js';
import { noteFromShare } from '../js/notes.js';
import { fmtBytes, SpeedMeter } from '../js/format.js';
import { fingerprint, createFileHasher } from '../js/hasher.js';

test('state names match the PRD table', () => {
  assert.deepEqual(Object.values(S).sort(), ['already_on_mac', 'cancelled', 'done', 'expired', 'failed', 'needs_reshare', 'paused', 'queued', 'uploading', 'verifying']);
  assert.equal(LABELS.already_on_mac, 'already on Mac');
  assert.equal(LABELS.needs_reshare, 'needs re-share');
  for (const s of ['done', 'already_on_mac', 'failed', 'expired', 'needs_reshare', 'cancelled']) assert.ok(END_STATES.has(s));
  assert.ok(!RELEASE_COPY_STATES.has('failed'), 'failed keeps its copy until retried or cleared');
});

test('legal and illegal transitions', () => {
  assert.ok(canTransition('queued', 'uploading'));
  assert.ok(canTransition('uploading', 'paused'));
  assert.ok(canTransition('paused', 'uploading'));
  assert.ok(canTransition('verifying', 'done'));
  assert.ok(canTransition('failed', 'queued'), 'Retry re-queues');
  assert.ok(canTransition('expired', 'queued'));
  assert.ok(!canTransition('done', 'uploading'), 'done is final');
  assert.ok(!canTransition('already_on_mac', 'queued'));
  assert.ok(!canTransition('cancelled', 'queued'));
  assert.ok(!canTransition('needs_reshare', 'uploading'));
  const r = newRecord({ id: 'a', transferId: 't', name: 'x', size: 1 });
  const u = transition(r, 'uploading', {}, 5);
  assert.equal(u.state, 'uploading');
  assert.equal(u.updatedAt, 5);
  const d = transition(transition(u, 'verifying'), 'done', {}, 9);
  assert.equal(d.finishedAt, 9);
  assert.throws(() => transition(d, 'uploading'), IllegalTransition);
});

test('backoff grows, is capped, and has jitter', () => {
  const lo = (a) => backoffDelay(a, { rand: () => 0 });
  const hi = (a) => backoffDelay(a, { rand: () => 1 });
  assert.equal(lo(0), 500);
  assert.equal(hi(0), 1000);
  assert.equal(hi(3), 8000);
  assert.equal(hi(20), 60000);
  assert.equal(lo(20), 30000);
  const xs = new Set(Array.from({ length: 50 }, () => backoffDelay(4)));
  assert.ok(xs.size > 10, 'jittered');
});

test('error classification', () => {
  assert.equal(classifyStatus(507, { error: 'disk_full', message: 'full' }).kind, KIND.PERMANENT);
  assert.equal(classifyStatus(410, {}).kind, KIND.EXPIRED);
  assert.equal(classifyStatus(401, {}).kind, KIND.AUTH);
  assert.equal(classifyStatus(422, {}).kind, KIND.TEMPORARY);
  assert.ok(classifyStatus(422, {}).retryNow);
  assert.equal(classifyStatus(503, {}).kind, KIND.TEMPORARY);
  assert.equal(classifyStatus(502, {}).kind, KIND.TEMPORARY);
  assert.equal(classifyStatus(409, { error: 'hash_mismatch' }).kind, KIND.RESTART);
  assert.equal(classifyStatus(409, { error: 'chunk_conflict' }).kind, KIND.UNREADABLE);
  assert.equal(classifyStatus(400, { error: 'bad' }).kind, KIND.PERMANENT);
  assert.equal(classifyReadError({ name: 'NotReadableError' }).kind, KIND.UNREADABLE);
  assert.equal(classifyReadError({ name: 'NotFoundError' }).kind, KIND.UNREADABLE);
});

test('FR-23 diagnosis explains why the Mac is unreachable', () => {
  assert.equal(diagnose({ online: false }).code, 'phone_offline');
  assert.equal(diagnose({ status: 502 }).code, 'server_down');
  assert.equal(diagnose({ timedOut: true }).code, 'mac_unreachable');
  assert.equal(diagnose({ elapsedMs: 100 }).code, 'tailscale_off');
  assert.match(diagnose({}).nextStep, /Tailscale/);
});

test('record schema migration keeps pending transfers', () => {
  const old = { id: 'x', transferId: 'tid', name: 'a.jpg', size: 10, state: 'paused', createdAt: 1 };
  const m = migrateRecord(old);
  assert.equal(m.schema, CURRENT_SCHEMA);
  assert.equal(m.state, 'paused');
  assert.equal(m.transferId, 'tid');
  assert.equal(m.bytesConfirmed, 0);
  assert.equal(m.copy, 'none');
  const future = { ...old, schema: CURRENT_SCHEMA + 5 };
  assert.equal(migrateRecord(future).schema, CURRENT_SCHEMA + 5, 'newer records are left alone');
});

test('shared text and links become a .txt note', () => {
  const n = noteFromShare({ title: 'Article', text: 'Read this', url: 'https://example.com/a' }, new Date(2026, 11, 9, 8, 5, 3));
  assert.equal(n.name, 'Article 2026-12-09 08.05.03.txt');
  assert.equal(n.noteText, 'Article\n\nRead this\n\nhttps://example.com/a\n');
  assert.equal(n.size, new TextEncoder().encode(n.noteText).length);
  const link = noteFromShare({ url: 'https://x.y/z' }, new Date(2026, 0, 1, 0, 0, 0));
  assert.equal(link.name, 'Link 2026-01-01 00.00.00.txt');
  assert.equal(noteFromShare({}), null);
  const weird = noteFromShare({ title: 'a/b\\c:d' }, new Date(2026, 0, 1));
  assert.ok(!/[\\/:]/.test(weird.name.replace('.txt', '')));
});

test('format helpers', () => {
  assert.equal(fmtBytes(0), '0 B');
  assert.equal(fmtBytes(1536), '1.5 KB');
  assert.equal(fmtBytes(5 * 1024 ** 3), '5.0 GB');
  const m = new SpeedMeter(5000);
  m.add(1e6, 0); m.add(1e6, 1000); m.add(1e6, 2000);
  assert.ok(Math.abs(m.rate(2000) - 1.5e6) < 1, 'about 1.5 MB/s');
});

test('fingerprint matches the Python client byte for byte (no mtime)', async () => {
  const data = new Uint8Array(3 * 1024 * 1024 + 5);
  for (let i = 0; i < data.length; i += 1) data[i] = (i * 7 + 3) % 251;
  const a = new Blob([data]);
  assert.equal(await fingerprint(a, 'IMG_2024 फ़ोटो 😀.jpg'), 'v1:3145733:a176fcb9d4ca6a5b28d75b9bc85f4b6fc5eddcf438df3f1ac17adf5a81ba37ae:aeb5cf3f8026418c');
  assert.equal(await fingerprint(new Blob([data.subarray(0, 1500000)]), 'a.bin'), 'v1:1500000:27848af792a66f3741ed4522f0d91b7526c9fdcf9fc55b88d325c8a2cc0976ec:4fef9cffec13baaa');
  assert.equal(await fingerprint(new Blob([]), 'empty.txt'), 'v1:0:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855:78907f14915cf120');
});

test('streaming whole-file hash equals one-shot SHA-256', async () => {
  const data = new Uint8Array(1_000_003).map((_, i) => i % 256);
  const h = await createFileHasher();
  for (let i = 0; i < data.length; i += 65536) h.update(data.subarray(i, i + 65536));
  const one = Buffer.from(await crypto.subtle.digest('SHA-256', data)).toString('hex');
  assert.equal(h.hex(), one);
});

test('review fixes: Drop own errors keep their message; a short chunk is re-sent; expired keeps the copy', () => {
  const unplugged = classifyStatus(503, { error: 'staging_unavailable', message: 'The destination drive is not connected.', next_step: 'Connect it.' });
  assert.equal(unplugged.kind, KIND.TEMPORARY);
  assert.equal(unplugged.message, 'The destination drive is not connected.');
  assert.equal(unplugged.nextStep, 'Connect it.');
  const down = classifyStatus(502, {});
  assert.match(down.message, /server is not running/);
  const short = classifyStatus(400, { error: 'bad_chunk_length', message: 'It will be re-sent.' });
  assert.equal(short.kind, KIND.TEMPORARY);
  assert.equal(short.retryNow, true);
  const unwritable = classifyStatus(403, { error: 'destination_unwritable', message: "The Mac can't save into X.", next_step: 'Choose another folder.' });
  assert.equal(unwritable.kind, KIND.PERMANENT);
  assert.equal(unwritable.nextStep, 'Choose another folder.');
  assert.ok(!RELEASE_COPY_STATES.has(S.EXPIRED) && !RELEASE_COPY_STATES.has(S.FAILED));
  assert.ok(RELEASE_COPY_STATES.has(S.DONE) && RELEASE_COPY_STATES.has(S.CANCELLED));
});
