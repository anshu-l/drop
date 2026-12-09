// Formatting helpers. Pure.

export function fmtBytes(n) {
  if (n == null || Number.isNaN(n)) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let x = n;
  let i = 0;
  while (x >= 1024 && i < units.length - 1) { x /= 1024; i += 1; }
  return i === 0 ? `${x} B` : `${x.toFixed(x < 10 ? 1 : 0)} ${units[i]}`;
}

export function fmtSpeed(bps) {
  if (!bps || bps < 1) return '';
  return `${fmtBytes(bps)}/s`;
}

export function fmtEta(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '';
  if (seconds < 60) return `${Math.ceil(seconds)} s left`;
  if (seconds < 3600) return `${Math.ceil(seconds / 60)} min left`;
  return `${(seconds / 3600).toFixed(1)} h left`;
}

export function fmtAgo(ts, now = Date.now()) {
  const s = Math.max(0, Math.round((now - ts) / 1000));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

// Moving speed estimate: bytes confirmed in the last `windowMs`, divided by the time covered.
export class SpeedMeter {
  constructor(windowMs = 5000) {
    this.windowMs = windowMs;
    this.samples = [];
    this.start = null;
  }
  add(bytes, t = performance.now()) {
    if (this.start === null || (this.samples.length && t - this.samples[this.samples.length - 1][0] > this.windowMs)) {
      this.start = t;
      this.samples = [];
    }
    this.samples.push([t, bytes]);
    while (this.samples.length && this.samples[0][0] < t - this.windowMs) this.samples.shift();
  }
  rate(t = performance.now()) {
    if (this.start === null) return 0;
    const live = this.samples.filter((s) => s[0] >= t - this.windowMs);
    if (!live.length) return 0;
    const span = Math.min(this.windowMs, t - this.start) / 1000;
    if (span < 0.25) return 0;
    return live.reduce((a, s) => a + s[1], 0) / span;
  }
}
