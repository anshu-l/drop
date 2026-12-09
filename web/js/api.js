// Thin client for the Mac's /api/v1. Every failure becomes a DropError with a kind (see errors.js).
import { DropError, KIND, classifyStatus, diagnose } from './errors.js';

export const API = '/api/v1';

export class Api {
  constructor(getToken) {
    this.getToken = getToken;
  }

  async request(method, path, { json, body, headers = {}, timeoutMs = 30000, signal } = {}) {
    const ctrl = new AbortController();
    const onAbort = () => ctrl.abort(signal.reason);
    if (signal) {
      if (signal.aborted) throw new DropError(KIND.CANCELLED, 'Cancelled');
      signal.addEventListener('abort', onAbort, { once: true });
    }
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; ctrl.abort(); }, timeoutMs);
    const token = await this.getToken();
    const h = { ...headers };
    if (token) h.Authorization = `Bearer ${token}`;
    if (json !== undefined) h['Content-Type'] = 'application/json';
    const t0 = performance.now();
    let res;
    try {
      res = await fetch(API + path, {
        method,
        headers: h,
        body: json !== undefined ? JSON.stringify(json) : body,
        signal: ctrl.signal,
        cache: 'no-store',
      });
    } catch (err) {
      if (signal && signal.aborted) throw new DropError(KIND.CANCELLED, 'Cancelled');
      const d = diagnose({ online: navigator.onLine, timedOut, elapsedMs: performance.now() - t0 });
      throw new DropError(KIND.TEMPORARY, d.message, d.nextStep, { diagnosis: d.code, network: true });
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener('abort', onAbort);
    }
    let data = {};
    const text = await res.text().catch(() => '');
    try { data = text ? JSON.parse(text) : {}; } catch (_) { data = { message: text.slice(0, 200) }; }
    if (res.ok) return data;
    const e = classifyStatus(res.status, data);
    if (res.status >= 502 && res.status <= 504) e.diagnosis = 'server_down';
    throw e;
  }

  health(opts) { return this.request('GET', '/health', { timeoutMs: 8000, ...opts }); }
  status(opts) { return this.request('GET', '/status', { timeoutMs: 10000, ...opts }); }
  pair(code, deviceName) { return this.request('POST', '/pair', { json: { code, device_name: deviceName } }); }
  create(meta, opts) { return this.request('POST', '/uploads', { json: meta, ...opts }); }
  get(tid, opts) { return this.request('GET', `/uploads/${tid}`, opts); }
  query(ids, opts) { return this.request('POST', '/uploads/query', { json: { transfer_ids: ids }, ...opts }); }
  cancel(tid, opts) { return this.request('DELETE', `/uploads/${tid}`, opts); }
  complete(tid, sha256, opts) { return this.request('POST', `/uploads/${tid}/complete`, { json: { sha256 }, timeoutMs: 60000, ...opts }); }
  putChunk(tid, idx, buf, sha, opts) {
    return this.request('PUT', `/uploads/${tid}/chunks/${idx}`, {
      body: buf,
      headers: { 'X-Chunk-SHA256': sha, 'Content-Type': 'application/octet-stream' },
      timeoutMs: 180000,
      ...opts,
    });
  }
  sink(body, opts) {
    return this.request('POST', '/diag/sink', { body, headers: { 'Content-Type': 'application/octet-stream' }, timeoutMs: 600000, ...opts });
  }
  route(opts) { return this.request('GET', '/route', { timeoutMs: 10000, ...opts }); }
}
