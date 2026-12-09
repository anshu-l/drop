// Outbox record schema and migrations. Bump CURRENT_SCHEMA and add a step to MIGRATIONS whenever the record
// shape changes, so an app update never strands pending transfers. Pure.

import { S } from './states.js';

export const CURRENT_SCHEMA = 1;
export const DB_NAME = 'drop';
export const DB_VERSION = 1;

export function newRecord(fields, now = Date.now()) {
  return {
    schema: CURRENT_SCHEMA,
    id: fields.id,
    transferId: fields.transferId,
    kind: fields.kind || 'file', // 'file' | 'note'
    name: fields.name || 'file',
    size: fields.size || 0,
    type: fields.type || '',
    lastModified: fields.lastModified ?? null,
    fingerprint: fields.fingerprint || null,
    sha256: null, // whole-file SHA-256 computed by the phone, checked against the Mac's answer
    state: S.QUEUED,
    reason: null,
    nextStep: null,
    bytesConfirmed: 0,
    copy: fields.copy || 'none', // none | copying | complete | skipped
    opfsName: null,
    direct: false, // true when the file could not be copied and uploads only while the app is open
    noteText: fields.noteText ?? null,
    shareId: fields.shareId || null,
    origin: fields.origin || 'share', // share | picker | note
    attempts: 0,
    restarts: 0,
    nextAttemptAt: 0,
    path: null,
    held: false,
    likelyDuplicate: false,
    resumed: false,
    retryRequested: false,
    diagnostic: false,
    cancelPending: false,
    createdAt: now,
    updatedAt: now,
    finishedAt: null,
  };
}

// Migration steps from version N-1 to N. Example for the future:
//   2: (r) => ({ ...r, newField: default })
export const MIGRATIONS = {
  // 0 -> 1: records written before schemas existed (none shipped) get defaults for every field.
  1: (r) => ({ ...newRecord({ ...r }, r.createdAt || Date.now()), ...r, schema: 1 }),
};

export function migrateRecord(rec) {
  let r = { ...rec };
  let v = r.schema || 0;
  if (v > CURRENT_SCHEMA) return r; // written by a newer app version; leave untouched
  while (v < CURRENT_SCHEMA) {
    v += 1;
    r = MIGRATIONS[v](r);
    r.schema = v;
  }
  return r;
}
