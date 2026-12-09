// Exponential backoff with jitter (reliability rule 7). Pure.

export function backoffDelay(attempt, { base = 1000, cap = 60000, rand = Math.random } = {}) {
  const exp = Math.min(cap, base * 2 ** Math.max(0, attempt));
  // "Equal jitter": at least half the delay, plus a random part, so retries never synchronise.
  return Math.round(exp / 2 + rand() * (exp / 2));
}
