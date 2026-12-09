// Hashing on the phone (NFR-9). The whole-file SHA-256 is streamed with hash-wasm (WebCrypto cannot hash
// incrementally); per-chunk SHA-256 uses native WebCrypto.
import '../vendor/hash-wasm-sha256.umd.min.js';

const MiB = 1024 * 1024;

export async function createFileHasher() {
  const h = await globalThis.hashwasm.createSHA256();
  h.init();
  return {
    update(buf) { h.update(buf instanceof Uint8Array ? buf : new Uint8Array(buf)); },
    hex() { return h.digest('hex'); },
  };
}

export function toHex(buf) {
  const b = new Uint8Array(buf);
  let s = '';
  for (let i = 0; i < b.length; i += 1) s += b[i].toString(16).padStart(2, '0');
  return s;
}

export async function sha256Hex(buf) {
  return toHex(await crypto.subtle.digest('SHA-256', buf));
}

// Resume fingerprint: name + size + SHA-256 of the first and last 1 MiB.
// lastModified is deliberately NOT included: Android may report the share time (decision D-012).
// Must match drop_server.client.fingerprint byte for byte.
export async function fingerprint(blob, name) {
  const head = await blob.slice(0, Math.min(MiB, blob.size)).arrayBuffer();
  const parts = [new Uint8Array(head)];
  if (blob.size > MiB) {
    const start = Math.max(MiB, blob.size - MiB);
    parts.push(new Uint8Array(await blob.slice(start, Math.min(start + MiB, blob.size)).arrayBuffer()));
  }
  const total = parts.reduce((a, p) => a + p.length, 0);
  const joined = new Uint8Array(total);
  let off = 0;
  for (const p of parts) { joined.set(p, off); off += p.length; }
  const content = await sha256Hex(joined);
  const nameHash = (await sha256Hex(new TextEncoder().encode(name))).slice(0, 16);
  return `v1:${blob.size}:${content}:${nameHash}`;
}
