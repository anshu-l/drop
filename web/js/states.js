// File states (shared names with the PRD table) and legal transitions on the phone.
// Pure module: no DOM, usable from the page, the service worker and `node --test`.

export const S = Object.freeze({
  QUEUED: 'queued',
  UPLOADING: 'uploading',
  PAUSED: 'paused',
  VERIFYING: 'verifying',
  DONE: 'done',
  ALREADY: 'already_on_mac',
  FAILED: 'failed',
  EXPIRED: 'expired',
  NEEDS_RESHARE: 'needs_reshare',
  CANCELLED: 'cancelled',
});

export const LABELS = Object.freeze({
  queued: 'queued',
  uploading: 'uploading',
  paused: 'paused',
  verifying: 'verifying',
  done: 'done',
  already_on_mac: 'already on Mac',
  failed: 'failed',
  expired: 'expired',
  needs_reshare: 'needs re-share',
  cancelled: 'cancelled',
});

export const END_STATES = new Set([S.DONE, S.ALREADY, S.FAILED, S.EXPIRED, S.NEEDS_RESHARE, S.CANCELLED]);
export const SAFE_STATES = new Set([S.DONE, S.ALREADY]);
export const ACTIVE_STATES = new Set([S.QUEUED, S.UPLOADING, S.PAUSED, S.VERIFYING]);
// End states where the phone's stored copy is deleted. Failed and expired keep it until retried or cleared:
// Retry must still have the bytes after Drop was closed.
export const RELEASE_COPY_STATES = new Set([S.DONE, S.ALREADY, S.CANCELLED, S.NEEDS_RESHARE]);

const T = {
  queued: [S.UPLOADING, S.PAUSED, S.CANCELLED, S.NEEDS_RESHARE, S.FAILED, S.DONE, S.ALREADY, S.VERIFYING, S.EXPIRED],
  uploading: [S.UPLOADING, S.PAUSED, S.VERIFYING, S.FAILED, S.CANCELLED, S.NEEDS_RESHARE, S.EXPIRED, S.DONE, S.ALREADY, S.QUEUED],
  paused: [S.UPLOADING, S.QUEUED, S.PAUSED, S.CANCELLED, S.NEEDS_RESHARE, S.FAILED, S.EXPIRED, S.DONE, S.ALREADY, S.VERIFYING],
  verifying: [S.VERIFYING, S.DONE, S.ALREADY, S.UPLOADING, S.PAUSED, S.FAILED, S.EXPIRED, S.NEEDS_RESHARE, S.QUEUED],
  done: [],
  already_on_mac: [],
  failed: [S.QUEUED, S.CANCELLED], // Retry re-queues; Clear cancels
  expired: [S.QUEUED, S.CANCELLED],
  needs_reshare: [S.CANCELLED],
  cancelled: [],
};

export function canTransition(from, to) {
  return (T[from] || []).includes(to);
}

export class IllegalTransition extends Error {}

// Returns a new record in state `to`; throws on an illegal transition.
export function transition(rec, to, fields = {}, now = Date.now()) {
  if (!canTransition(rec.state, to)) {
    throw new IllegalTransition(`${rec.state} -> ${to}`);
  }
  const out = { ...rec, ...fields, state: to, updatedAt: now };
  if (END_STATES.has(to)) out.finishedAt = now;
  else out.finishedAt = null;
  if (!('reason' in fields) && !END_STATES.has(to) && to !== S.PAUSED) {
    out.reason = null;
    out.nextStep = null;
  }
  return out;
}

export function isEnd(state) {
  return END_STATES.has(state);
}
