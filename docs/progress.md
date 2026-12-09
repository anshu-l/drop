# Progress

_Last updated: 2026-12-09_

## Done
- M0 scaffold: repo layout, uv project (Python 3.13), PWA shell, manifest + share target, service worker
  with offline shell, diagnostics page, `scripts/doctor`.
- M1 walking skeleton: share → byte-identical file in `~/Drop/YYYY-MM-DD/`.
- M2 reliability core: chunked resumable protocol, durable outbox, all file states, staging/verify/publish,
  crash recovery, expiry, pairing, launchd install (with deployed copy, D-015), caffeinate, Wake Lock,
  free-space check, file-name rules, fault-injection suite.
- Owner corrections applied: the SW records the share before redirecting (D-011); the fingerprint has no mtime (D-012).

M0–M2 were built together (the protocol, outbox and recovery are tightly linked), so they land as one commit.

- M3 speed: `scripts/bench` (flush cost, chunk × parallel matrix, browser engine vs baseline under
  emulated networks), results in `docs/benchmarks/2026-12-09-loopback.md`; defaults 8 MiB × 4 confirmed;
  live speed/ETA, route pill (direct/relayed), slow-route banner.
- Slow scenarios run: 4.2 GB upload (server peak 86 MB), 1 GB browser upload (JS heap flat).

## In progress
- M4 polish and M5 hardening, docs, review.

## Blocked / needs the owner
- Everything in `OWNER_CHECKLIST.md` (real phone, Tailscale, campus Wi-Fi).
