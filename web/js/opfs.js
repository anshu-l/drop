// Copies of shared files in the Origin Private File System, so uploads survive the app closing (FR-3).

const DIR = 'outbox';
const MARGIN = 64 * 1024 * 1024; // leave room for IndexedDB and the app shell

export function opfsSupported() {
  return !!(navigator.storage && navigator.storage.getDirectory);
}

async function dir() {
  const root = await navigator.storage.getDirectory();
  return root.getDirectoryHandle(DIR, { create: true });
}

// Test hook: Playwright can force "storage full" by setting localStorage['drop.testQuota'].
export async function freeQuota() {
  const forced = globalThis.localStorage && localStorage.getItem('drop.testQuota');
  if (forced != null) return Number(forced);
  if (!navigator.storage || !navigator.storage.estimate) return 0;
  const { quota = 0, usage = 0 } = await navigator.storage.estimate();
  return Math.max(0, quota - usage - MARGIN);
}

export async function canStore(size) {
  if (!opfsSupported()) return false;
  return size <= (await freeQuota());
}

// Stream `blob` into OPFS as `name`. Calls onProgress(bytes). Rejects on quota errors or abort.
export async function copyIn(blob, name, { signal, onProgress } = {}) {
  const d = await dir();
  const fh = await d.getFileHandle(name, { create: true });
  const w = await fh.createWritable({ keepExistingData: false });
  let copied = 0;
  const reader = blob.stream().getReader();
  try {
    for (;;) {
      if (signal && signal.aborted) throw new DOMException('aborted', 'AbortError');
      const { done, value } = await reader.read();
      if (done) break;
      await w.write(value);
      copied += value.byteLength;
      if (onProgress) onProgress(copied);
    }
    await w.close();
  } catch (err) {
    try { await w.abort(); } catch (_) { /* ignore */ }
    try { await d.removeEntry(name); } catch (_) { /* ignore */ }
    throw err;
  } finally {
    try { reader.releaseLock(); } catch (_) { /* ignore */ }
  }
  const f = await fh.getFile();
  if (f.size !== blob.size) {
    await remove(name);
    throw new Error(`copy incomplete: ${f.size} of ${blob.size} bytes`);
  }
  return copied;
}

export async function getFile(name) {
  try {
    const d = await dir();
    const fh = await d.getFileHandle(name);
    return await fh.getFile();
  } catch (_) {
    return null;
  }
}

export async function remove(name) {
  if (!name) return;
  try {
    const d = await dir();
    await d.removeEntry(name);
  } catch (_) { /* already gone */ }
}

export async function list() {
  const out = [];
  try {
    const d = await dir();
    for await (const [name] of d.entries()) out.push(name);
  } catch (_) { /* unsupported */ }
  return out;
}
