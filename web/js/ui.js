// Rendering of the transfer list and banners. All user data goes through textContent (no HTML injection).
import { LABELS, S } from './states.js';
import { fmtAgo, fmtBytes, fmtEta, fmtSpeed } from './format.js';

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

export class ListView {
  constructor(engine, listEl, emptyEl, summaryEl) {
    this.engine = engine;
    this.listEl = listEl;
    this.emptyEl = emptyEl;
    this.summaryEl = summaryEl;
    this.nodes = new Map();
    this.pending = false;
  }

  schedule() {
    if (this.pending) return;
    this.pending = true;
    requestAnimationFrame(() => { this.pending = false; this.render(); });
  }

  render() {
    const recs = this.engine.list();
    const seen = new Set();
    let prev = null;
    for (const r of recs) {
      seen.add(r.id);
      let node = this.nodes.get(r.id);
      if (!node) {
        node = this.build(r);
        this.nodes.set(r.id, node);
      }
      this.update(node, r);
      const want = prev ? prev.nextSibling : this.listEl.firstChild;
      if (want !== node.li) this.listEl.insertBefore(node.li, want);
      prev = node.li;
    }
    for (const [id, node] of this.nodes) {
      if (!seen.has(id)) { node.li.remove(); this.nodes.delete(id); }
    }
    this.emptyEl.hidden = recs.length > 0;
    const active = recs.filter((r) => [S.QUEUED, S.UPLOADING, S.PAUSED, S.VERIFYING].includes(r.state));
    if (active.length) {
      const left = active.reduce((a, r) => a + Math.max(0, r.size - (r.bytesConfirmed || 0)), 0);
      const sp = this.engine.speed();
      this.summaryEl.textContent = `${active.length} to send · ${fmtBytes(left)} left${sp ? ' · ' + fmtSpeed(sp) : ''}`;
    } else {
      const safe = recs.filter((r) => r.state === S.DONE || r.state === S.ALREADY).length;
      this.summaryEl.textContent = safe ? `${safe} safe on Mac` : '';
    }
  }

  build(r) {
    const li = el('li', 'item');
    li.dataset.id = r.id;
    const row1 = el('div', 'row1');
    const name = el('div', 'name');
    const state = el('span', 'state');
    row1.append(name, state);
    const meta = el('div', 'meta');
    const bar = el('div', 'bar');
    const fill = el('span');
    bar.append(fill);
    const reason = el('div', 'reason');
    const next = el('div', 'next');
    const btns = el('div', 'btns');
    const retry = el('button', 'small', 'Retry');
    const cancel = el('button', 'small ghost', 'Cancel');
    const clear = el('button', 'small ghost', 'Clear');
    retry.type = cancel.type = clear.type = 'button';
    retry.dataset.action = 'retry';
    cancel.dataset.action = 'cancel';
    clear.dataset.action = 'clear';
    retry.addEventListener('click', () => this.engine.retry(r.id));
    cancel.addEventListener('click', () => this.engine.cancel(r.id));
    clear.addEventListener('click', () => this.engine.clear(r.id));
    btns.append(retry, cancel, clear);
    li.append(row1, meta, bar, reason, next, btns);
    return { li, name, state, meta, bar, fill, reason, next, retry, cancel, clear };
  }

  update(n, r) {
    n.li.dataset.state = r.state;
    n.name.textContent = r.name;
    n.state.textContent = r.state === S.DONE ? 'done · safe on Mac' : LABELS[r.state] || r.state;
    n.state.className = `state st-${r.state}`;
    const pct = r.size ? Math.min(100, Math.floor(((r.bytesConfirmed || 0) / r.size) * 100)) : (r.state === S.DONE ? 100 : 0);
    const bits = [fmtBytes(r.size)];
    if (r.state === S.UPLOADING || r.state === S.PAUSED) {
      bits.push(`${pct}%`);
      const sp = this.engine.speed(r.id);
      if (r.state === S.UPLOADING && sp) {
        bits.push(fmtSpeed(sp));
        bits.push(fmtEta((r.size - (r.bytesConfirmed || 0)) / sp));
      }
    }
    if (r.state === S.VERIFYING) bits.push('Mac is checking the file');
    if (r.direct && !['done', 'already_on_mac', 'cancelled', 'needs_reshare'].includes(r.state)) bits.push('keep Drop open (no copy on phone)');
    if (r.copy === 'copying') bits.push('saving a copy on the phone');
    if (r.resumed) bits.push('resumed');
    if (r.likelyDuplicate && r.state !== S.ALREADY) bits.push('looks like it is already on the Mac');
    if (r.path) bits.push(r.path);
    if (r.finishedAt) bits.push(fmtAgo(r.finishedAt));
    n.meta.textContent = bits.filter(Boolean).join(' · ');
    n.fill.style.width = `${[S.DONE, S.ALREADY].includes(r.state) ? 100 : pct}%`;
    n.bar.className = `bar${[S.DONE, S.ALREADY].includes(r.state) ? ' done' : ''}`;
    n.bar.hidden = [S.CANCELLED, S.NEEDS_RESHARE, S.EXPIRED].includes(r.state);
    n.reason.textContent = r.reason || '';
    n.reason.hidden = !r.reason;
    n.next.textContent = r.nextStep || '';
    n.next.hidden = !r.nextStep;
    n.retry.hidden = ![S.FAILED, S.EXPIRED, S.PAUSED].includes(r.state);
    n.retry.textContent = r.state === S.PAUSED ? 'Try now' : 'Retry';
    n.cancel.hidden = ![S.QUEUED, S.UPLOADING, S.PAUSED, S.VERIFYING].includes(r.state) || r.state === S.VERIFYING;
    n.clear.hidden = ![S.DONE, S.ALREADY, S.FAILED, S.EXPIRED, S.NEEDS_RESHARE, S.CANCELLED].includes(r.state);
    // Screen readers: say which file a button acts on.
    n.retry.setAttribute('aria-label', `${n.retry.textContent} ${r.name}`);
    n.cancel.setAttribute('aria-label', `Cancel ${r.name}`);
    n.clear.setAttribute('aria-label', `Clear ${r.name}`);
  }
}

export function renderBanners(container, banners) {
  // A live region: screen readers announce every change, so touch it only when the banners really change.
  const key = JSON.stringify(banners.map((b) => [b.id, b.level, b.title, b.text]));
  if (container.dataset.key === key) return;
  container.dataset.key = key;
  container.replaceChildren();
  for (const b of banners) {
    const d = el('div', `banner ${b.level || 'info'}`);
    d.dataset.banner = b.id;
    d.append(el('b', null, b.title));
    if (b.text) d.append(el('span', null, b.text));
    container.append(d);
  }
}
