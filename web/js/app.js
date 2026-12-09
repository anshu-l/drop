// App bootstrap: service worker, pairing, connection monitor, banners, engine wiring.
import { Api } from './api.js';
import { Engine } from './engine.js';
import { diagnose } from './errors.js';
import { fmtBytes, fmtSpeed } from './format.js';
import { kvGet, kvSet } from './outbox.js';
import { S } from './states.js';
import { ListView, renderBanners } from './ui.js';

const $ = (id) => document.getElementById(id);
const APP_VERSION = '1.0.0';
const SLOW_ABS = 3 * 1024 * 1024; // below 3 MB/s on a relayed route counts as slow

let token = null;
let otherWindow = false; // another Drop window holds the upload engine
const api = new Api(async () => token);
const engine = new Engine(api);
window.drop = { engine, api }; // handy for diagnostics and browser tests

const state = {
  conn: { level: 'unknown', text: 'Checking the Mac…' },
  problem: null, // diagnosis when the Mac can't be reached
  route: null,
  destination: null,
  shareError: null,
  baseline: 0,
  paired: false,
};

async function registerSw() {
  if (!('serviceWorker' in navigator)) return;
  try {
    await navigator.serviceWorker.register('/sw.js', { type: 'module', scope: '/' });
  } catch (err) {
    console.warn('drop: service worker registration failed', err);
  }
}

function cleanUrl() {
  const url = new URL(location.href);
  const shareError = url.searchParams.get('share-error');
  if (shareError) state.shareError = shareError;
  let pairCode = null;
  if (url.hash.startsWith('#pair=')) pairCode = decodeURIComponent(url.hash.slice(6));
  if (url.search || url.hash) history.replaceState(null, '', '/');
  return pairCode;
}

// ------------------------------------------------------------------ pairing (FR-20)
async function pair(code) {
  const msg = $('pair-msg');
  msg.textContent = 'Pairing…';
  try {
    const name = (navigator.userAgentData && navigator.userAgentData.platform) || 'phone';
    const res = await api.pair(code.replace(/\s/g, ''), `Drop on ${name}`);
    token = res.token;
    await kvSet('token', token);
    msg.textContent = '';
    state.paired = true;
    $('pair').hidden = true;
    await checkConnection();
    engine.kick(0, true);
  } catch (err) {
    msg.textContent = `${err.message} ${err.nextStep || ''}`;
  }
}

// ------------------------------------------------------------------ connection monitor (FR-23, NFR-11)
async function checkConnection() {
  const t0 = performance.now();
  try {
    if (!token) {
      await api.health();
      state.problem = null;
      setConn('warn', 'Mac found · not paired');
      return;
    }
    const st = await api.status();
    state.problem = null;
    state.route = st.route;
    state.destination = st.destination;
    engine.setTuning(st.tuning || {});
    const route = st.route && st.route.type;
    const label = route === 'direct' ? 'direct' : route === 'relayed' ? `relayed${st.route.relay ? ' (' + st.route.relay + ')' : ''}` : route === 'local' ? 'local' : 'route unknown';
    const sp = engine.speed();
    setConn(route === 'relayed' ? 'warn' : 'ok', `Mac connected · ${label}${sp ? ' · ' + fmtSpeed(sp) : ''}`);
  } catch (err) {
    if (err.kind === 'auth') {
      token = null;
      await kvSet('token', null);
      state.paired = false;
      $('pair').hidden = false;
      setConn('warn', 'Not paired');
    } else {
      state.problem = err.diagnosis
        ? { message: err.message, nextStep: err.nextStep }
        : diagnose({ online: navigator.onLine, elapsedMs: performance.now() - t0 });
      setConn('bad', state.problem.message);
    }
  }
  renderAll();
}

function setConn(level, text) {
  state.conn = { level, text };
  const c = $('conn');
  c.className = `pill pill-${level}`;
  c.textContent = text;
}

function banners() {
  const out = [];
  const active = engine.activeCount();
  if (state.shareError) out.push({ id: 'share-error', level: 'bad', title: 'A share could not be read.', text: `${state.shareError}. Try sharing again, or use Choose files.` });
  if (otherWindow) out.push({ id: 'other-window', level: 'warn', title: 'Drop is open in another window.', text: 'That window is sending your files, including new shares. Close it to use this one; this window takes over automatically.' });
  if (!state.paired) out.push({ id: 'pair', level: 'warn', title: 'Pair this phone with your Mac to start sending.', text: 'Your shared files are kept in the outbox until then.' });
  if (state.problem) {
    out.push({ id: 'offline', level: 'bad', title: state.problem.message, text: `${state.problem.nextStep}${active ? ` ${active} file(s) waiting in the outbox.` : ''}` });
  }
  if (!state.problem && state.route && state.route.type === 'relayed' && active) {
    const sp = engine.speed();
    const left = engine.list().filter((r) => [S.QUEUED, S.UPLOADING, S.PAUSED].includes(r.state)).reduce((a, r) => a + r.size - (r.bytesConfirmed || 0), 0);
    const slow = sp > 0 && (sp < SLOW_ABS || (state.baseline && sp < state.baseline * 0.5));
    if (slow && left > 50 * 1024 * 1024) {
      out.push({ id: 'slow-route', level: 'warn', title: `Slow route: Tailscale is relaying traffic (${fmtSpeed(sp)}).`, text: `For big batches (${fmtBytes(left)} left), connect the Mac to your phone's hotspot; Drop continues automatically over the faster path.` });
    }
  }
  if (state.destination && !state.destination.available) {
    out.push({ id: 'drive', level: 'info', title: 'The destination drive is not connected to the Mac.', text: state.destination.missing_drive === 'hold' ? 'Files are kept safe on the Mac and move to the drive when it is connected.' : `Files are saved to ${state.destination.fallback} instead.` });
  }
  if (engine.notice) out.push({ id: 'storage', level: 'warn', title: 'Phone storage is low.', text: engine.notice });
  if (state.destination && state.destination.free_bytes < 2 * 1024 ** 3) out.push({ id: 'mac-space', level: 'warn', title: `The Mac has only ${fmtBytes(state.destination.free_bytes)} free.`, text: 'Large files may be refused until space is freed.' });
  return out;
}

let view;
function renderAll() {
  renderBanners($('banners'), banners());
  if (view) view.schedule();
}

async function main() {
  const pairCode = cleanUrl();
  await registerSw();
  token = (await kvGet('token')) || null;
  state.paired = !!token;
  state.baseline = (await kvGet('baseline')) || 0;
  $('version').textContent = `v${APP_VERSION}`;
  $('pair').hidden = state.paired;

  view = new ListView(engine, $('list'), $('empty'), $('summary'));
  engine.addEventListener('change', () => renderAll());
  engine.addEventListener('notice', () => renderAll());
  engine.addEventListener('connection', () => {
    if (engine.lastNetworkError) {
      state.problem = { message: engine.lastNetworkError.message, nextStep: engine.lastNetworkError.nextStep };
      setConn('bad', state.problem.message);
      renderAll();
    }
  });
  engine.addEventListener('auth', () => checkConnection());

  $('pair-form').addEventListener('submit', (e) => { e.preventDefault(); pair($('pair-code').value); });
  $('picker').addEventListener('change', async (e) => {
    const files = [...e.target.files];
    e.target.value = '';
    if (files.length) {
      if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {});
      await engine.addFiles(files, 'picker');
    }
  });
  $('clear-finished').addEventListener('click', () => engine.clearFinished());
  $('conn').addEventListener('click', () => { checkConnection(); engine.kick(0, true); });
  window.addEventListener('online', () => checkConnection());
  window.addEventListener('offline', () => { state.problem = diagnose({ online: false }); setConn('bad', state.problem.message); renderAll(); });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') checkConnection(); });

  if (pairCode) { $('pair-code').value = pairCode; await pair(pairCode); }

  const startEngine = async () => {
    await engine.start();
    if (navigator.storage && navigator.storage.persist && engine.activeCount()) navigator.storage.persist().catch(() => {});
    renderAll();
  };
  if (navigator.locks) {
    // One engine per phone, even if Drop is open twice (tab + installed app). If another window has it,
    // say so: that window sends the files (the service worker tells it about new shares).
    const held = await navigator.locks.query().then((q) => q.held.some((l) => l.name === 'drop-engine')).catch(() => false);
    if (held) { otherWindow = true; renderBanners($('banners'), banners()); }
    navigator.locks.request('drop-engine', () => new Promise(() => {
      otherWindow = false;
      startEngine();
    }));
  } else {
    await startEngine();
  }
  await checkConnection();
  setInterval(() => { if (document.visibilityState === 'visible') checkConnection(); }, 15000);
  setInterval(() => { if (engine.running.size) { view.schedule(); renderBanners($('banners'), banners()); } }, 1000);
}

main();
