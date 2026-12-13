// Error classification and plain-language diagnosis (FR-4, FR-23, rule 7). Pure.

export const KIND = Object.freeze({
  TEMPORARY: 'temporary', // -> paused, retried automatically
  PERMANENT: 'permanent', // -> failed, Retry button
  EXPIRED: 'expired', // -> expired
  UNREADABLE: 'unreadable', // -> needs re-share
  AUTH: 'auth', // -> paused until paired again
  RESTART: 'restart', // whole-file mismatch etc.: start this file again right away
  CANCELLED: 'cancelled',
});

export class DropError extends Error {
  constructor(kind, message, nextStep = '', extra = {}) {
    super(message);
    this.kind = kind;
    this.nextStep = nextStep;
    Object.assign(this, extra);
  }
}

// Diagnose why the Mac can't be reached (FR-23).
export function diagnose({ online = true, status = 0, elapsedMs = 0, timedOut = false } = {}) {
  if (!online) {
    return {
      code: 'phone_offline',
      message: 'This phone is offline.',
      nextStep: 'Turn on Wi-Fi or mobile data. Your files wait in the outbox.',
    };
  }
  if (status === 502 || status === 503 || status === 504) {
    return {
      code: 'server_down',
      message: 'The Mac is reachable, but the Drop server is not running.',
      nextStep: 'On the Mac, open the Drop app and click Start (it also starts at login). Files wait in the outbox.',
    };
  }
  if (timedOut || elapsedMs > 8000) {
    return {
      code: 'mac_unreachable',
      message: 'The Mac is not answering. It may be asleep, offline, or its lid is closed.',
      nextStep: 'Wake the Mac and check it is online. Drop resumes on its own.',
    };
  }
  return {
    code: 'tailscale_off',
    message: "Can't reach the Mac. Tailscale is probably off on this phone (or on the Mac).",
    nextStep: 'Open the Tailscale app on the phone and switch it on. Drop resumes on its own.',
  };
}

// Map an HTTP response from the Drop API to an error kind.
export function classifyStatus(status, body = {}) {
  const msg = body.message || `The Mac answered ${status}.`;
  const next = body.next_step || '';
  if (status === 401) return new DropError(KIND.AUTH, msg, next || 'Pair this phone again (Drop app on the Mac → Pair a Phone…).', { status, code: body.error });
  if (status === 410) return new DropError(KIND.EXPIRED, msg, next || 'Tap Retry to send it again.', { status, code: body.error });
  if (status === 409 && (body.error === 'hash_mismatch' || body.error === 'missing_chunks' || body.error === 'not_uploading')) {
    return new DropError(KIND.RESTART, msg, next, { status, code: body.error });
  }
  if (status === 409 && body.error === 'sha_conflict') {
    return new DropError(KIND.RESTART, msg, next, { status, code: body.error, newTransfer: true });
  }
  if (status === 409 && body.error === 'failed') {
    return new DropError(KIND.PERMANENT, msg, next || 'Tap Retry.', { status, code: body.error });
  }
  if (status === 409 && body.error === 'chunk_conflict') {
    return new DropError(KIND.UNREADABLE, 'The file changed on the phone while it was being sent.', 'Share the file again.', { status, code: body.error });
  }
  if (status === 404 && body.error === 'unknown_transfer') return new DropError(KIND.RESTART, msg, next, { status, code: body.error });
  if (status === 507) return new DropError(KIND.PERMANENT, msg, next || 'Free up space on the Mac, then tap Retry.', { status, code: body.error });
  if (status === 413) return new DropError(KIND.PERMANENT, msg, next || 'This file is too large for Drop.', { status, code: body.error });
  if (status === 422) return new DropError(KIND.TEMPORARY, msg, next, { status, code: body.error, retryNow: true });
  // A chunk of the wrong length (cut short on the way): the Mac asks for it again.
  if (status === 400 && body.error === 'bad_chunk_length') return new DropError(KIND.TEMPORARY, msg, next, { status, code: body.error, retryNow: true });
  if (status >= 500 || status === 0 || status === 408 || status === 429 || status === 499) {
    const d = diagnose({ status });
    // Drop's own errors (with an error code) say what is wrong; a bare 502-504 means the server is not running.
    const down = status >= 502 && status <= 504 && !body.error;
    return new DropError(KIND.TEMPORARY, down ? d.message : msg, down ? d.nextStep : (next || 'Drop will retry on its own.'), { status, code: body.error });
  }
  if (status >= 400) return new DropError(KIND.PERMANENT, msg, next || 'Tap Retry, or share the file again.', { status, code: body.error });
  return null;
}

// Errors thrown while reading the phone's copy of the file.
export function classifyReadError(err) {
  const name = err && err.name;
  if (name === 'NotFoundError' || name === 'NotReadableError' || name === 'SecurityError' || name === 'InvalidStateError') {
    return new DropError(KIND.UNREADABLE, 'The phone can no longer read this file.', 'Share it to Drop again; it resumes where it stopped.');
  }
  return new DropError(KIND.TEMPORARY, `Could not read the file (${name || 'error'}).`, 'Drop will retry on its own.');
}
