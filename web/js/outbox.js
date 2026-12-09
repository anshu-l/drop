// Durable outbox in IndexedDB (FR-3, rule 1). Used by both the page and the service worker.

import { DB_NAME, DB_VERSION, migrateRecord, newRecord } from './schema.js';
import { RELEASE_COPY_STATES, transition } from './states.js';

let dbPromise = null;

export function openDb() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = (ev) => {
      const db = req.result;
      // Version 1 layout. Future versions add steps keyed on ev.oldVersion; never drop the outbox store.
      if (ev.oldVersion < 1) {
        const os = db.createObjectStore('outbox', { keyPath: 'id' });
        os.createIndex('state', 'state');
        db.createObjectStore('kv');
      }
    };
    req.onsuccess = () => {
      const db = req.result;
      db.onversionchange = () => { db.close(); dbPromise = null; };
      resolve(db);
    };
    req.onerror = () => { dbPromise = null; reject(req.error); };
    req.onblocked = () => reject(new Error('IndexedDB upgrade blocked by another tab'));
  });
  return dbPromise;
}

function done(tx) {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('transaction aborted'));
  });
}

function reqP(r) {
  return new Promise((resolve, reject) => {
    r.onsuccess = () => resolve(r.result);
    r.onerror = () => reject(r.error);
  });
}

export async function putRecords(recs) {
  const db = await openDb();
  const tx = db.transaction('outbox', 'readwrite', { durability: 'strict' });
  for (const r of recs) tx.objectStore('outbox').put(r);
  await done(tx);
}

export async function putRecord(rec) {
  return putRecords([rec]);
}

export async function getRecord(id) {
  const db = await openDb();
  const r = await reqP(db.transaction('outbox').objectStore('outbox').get(id));
  return r ? migrateRecord(r) : null;
}

export async function allRecords() {
  const db = await openDb();
  const rows = await reqP(db.transaction('outbox').objectStore('outbox').getAll());
  const migrated = rows.map(migrateRecord);
  const changed = migrated.filter((r, i) => r.schema !== rows[i].schema);
  if (changed.length) await putRecords(changed);
  return migrated.sort((a, b) => a.createdAt - b.createdAt);
}

export async function deleteRecord(id) {
  const db = await openDb();
  const tx = db.transaction('outbox', 'readwrite', { durability: 'strict' });
  tx.objectStore('outbox').delete(id);
  await done(tx);
}

// Atomically read-modify-write one record. fn(rec) returns the new record (or null to skip).
export async function update(id, fn) {
  const db = await openDb();
  const tx = db.transaction('outbox', 'readwrite', { durability: 'strict' });
  const store = tx.objectStore('outbox');
  const cur = await reqP(store.get(id));
  let out = null;
  if (cur) {
    out = fn(migrateRecord(cur));
    if (out) store.put(out);
  }
  await done(tx);
  return out;
}

export async function setState(id, to, fields = {}) {
  return update(id, (r) => (r.state === to && !Object.keys(fields).length ? null : transition(r, to, fields)));
}

export async function kvGet(key) {
  const db = await openDb();
  return reqP(db.transaction('kv').objectStore('kv').get(key));
}

export async function kvSet(key, value) {
  const db = await openDb();
  const tx = db.transaction('kv', 'readwrite', { durability: 'strict' });
  tx.objectStore('kv').put(value, key);
  await done(tx);
}

export function newId() {
  return crypto.randomUUID().replace(/-/g, '');
}

// Record shared items durably before anything else happens (called by the service worker).
export async function recordShared(items, origin = 'share', shareId = null) {
  const now = Date.now();
  const recs = items.map((it, i) => newRecord({
    id: newId(),
    transferId: newId(),
    kind: it.kind || 'file',
    name: it.name,
    size: it.size,
    type: it.type,
    lastModified: it.lastModified,
    noteText: it.noteText ?? null,
    shareId,
    origin,
  }, now + i));
  await putRecords(recs);
  return recs;
}

export { RELEASE_COPY_STATES };
