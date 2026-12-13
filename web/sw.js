// Drop service worker (module): Web Share Target + offline app shell (FR-1, FR-3, FR-23).
import { recordShared, newId } from './js/outbox.js';
import { noteFromShare } from './js/notes.js';

const SHELL_VERSION = '1.3.1-1';
const CACHE = `drop-shell-${SHELL_VERSION}`;
const SHELL = [
  '/',
  '/index.html',
  '/diagnostics.html',
  '/app.css',
  '/manifest.webmanifest',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/vendor/hash-wasm-sha256.umd.min.js',
  '/js/app.js',
  '/js/api.js',
  '/js/backoff.js',
  '/js/diag.js',
  '/js/engine.js',
  '/js/errors.js',
  '/js/format.js',
  '/js/hasher.js',
  '/js/notes.js',
  '/js/opfs.js',
  '/js/outbox.js',
  '/js/schema.js',
  '/js/states.js',
  '/js/ui.js',
];

// Shared File objects waiting for the page: shareId -> { at, files: [{ recordId, file }] }.
// Records are already in IndexedDB; if this map is lost (worker killed) the page marks them "needs re-share".
const pending = new Map();

self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(SHELL.map((u) => new Request(u, { cache: 'reload' })));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith('drop-shell-') && key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  if (event.request.method === 'POST' && url.pathname === '/share-target') {
    event.respondWith(handleShare(event));
    return;
  }
  if (event.request.method !== 'GET' || url.pathname.startsWith('/api/')) return; // API always goes to the network
  if (event.request.mode === 'navigate') {
    event.respondWith(shellNavigate(event, url));
    return;
  }
  event.respondWith(cacheFirst(event));
});

async function shellNavigate(event, url) {
  const cache = await caches.open(CACHE);
  const page = url.pathname.startsWith('/diagnostics') ? '/diagnostics.html' : '/index.html';
  const cached = await cache.match(page);
  if (cached) {
    event.waitUntil(refresh(cache, page));
    return cached;
  }
  return fetch(event.request);
}

async function cacheFirst(event) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(event.request, { ignoreSearch: true });
  if (cached) {
    event.waitUntil(refresh(cache, event.request));
    return cached;
  }
  return fetch(event.request);
}

async function refresh(cache, req) {
  try {
    const res = await fetch(req, { cache: 'no-cache' });
    if (res.ok) await cache.put(req, res);
  } catch (_) { /* offline: keep the cached copy */ }
}

async function handleShare(event) {
  const shareId = newId();
  let files = [];
  let note = null;
  try {
    const form = await event.request.formData();
    // An empty file part (no name, 0 bytes) means "no file" (e.g. a text-only share).
    files = form.getAll('files').filter((f) => f && typeof f === 'object' && 'size' in f && (f.name || f.size > 0));
    if (!files.length) {
      note = noteFromShare({ title: form.get('title') || '', text: form.get('text') || '', url: form.get('url') || '' });
    }
  } catch (err) {
    return Response.redirect(`/?share-error=${encodeURIComponent(String(err && err.message || err))}`, 303);
  }
  const items = files.map((f) => ({ kind: 'file', name: f.name || 'file', size: f.size, type: f.type, lastModified: f.lastModified }));
  if (note) items.push(note);
  try {
    // Durable first: the outbox record exists before the page even loads.
    const recs = await recordShared(items, note && !files.length ? 'note' : 'share', shareId);
    pending.set(shareId, { at: Date.now(), recordIds: recs.map((r) => r.id), files: files.map((file, i) => ({ recordId: recs[i].id, file })) });
  } catch (err) {
    // IndexedDB unavailable: hand the files to the page, which records them itself.
    pending.set(shareId, { at: Date.now(), unrecorded: true, files: files.map((file) => ({ recordId: null, file })), note });
  }
  // Keep this worker alive until the page has taken the files (or 60 s pass).
  event.waitUntil(waitTaken(shareId, 60000));
  // A Drop window that is already running the upload engine takes the files at once; the window this
  // share opens may be waiting for that engine to close (one engine per phone).
  event.waitUntil(self.clients.matchAll({ type: 'window' }).then((cs) => cs.forEach((c) => c.postMessage({ type: 'shares-available' }))));
  return Response.redirect(`/?share=${shareId}`, 303);
}

function waitTaken(shareId, ms) {
  return new Promise((resolve) => {
    const t0 = Date.now();
    const tick = () => {
      if (!pending.has(shareId) || Date.now() - t0 > ms) return resolve();
      setTimeout(tick, 250);
    };
    tick();
  });
}

self.addEventListener('message', (event) => {
  const msg = event.data || {};
  if (msg.type === 'take-shares') {
    const out = [];
    for (const [shareId, entry] of pending) {
      out.push({ shareId, ...entry });
      pending.delete(shareId);
    }
    const port = event.ports && event.ports[0];
    if (port) port.postMessage({ shares: out });
  } else if (msg.type === 'version') {
    const port = event.ports && event.ports[0];
    if (port) port.postMessage({ version: SHELL_VERSION });
  }
});
