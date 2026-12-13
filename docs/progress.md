# Progress

_Last updated: 2026-12-09_

## Done
- M0 scaffold: repo layout, uv project (Python 3.13), PWA shell, manifest + share target, service worker
  with offline shell, diagnostics page, `scripts/doctor`.
- M1 walking skeleton: share → byte-identical file in `~/Drop/YYYY-MM-DD/`.
- M2 reliability core: chunked resumable protocol, durable outbox, all file states, staging/verify/publish,
  crash recovery, expiry, pairing, launchd install (with deployed copy, D-015), caffeinate, Wake Lock,
  free-space check, file-name rules, fault-injection suite.
- Install round trip on this Mac with a test label (`com.drop.server.test`, temporary port/dirs):
  launchd started the server, restarted it after `kill -9` (new pid, health OK), and `scripts/uninstall --purge`
  removed everything. The real install (`com.drop.server`) is the owner's SETUP step.
- Owner corrections applied: the SW records the share before redirecting (D-011); the fingerprint has no mtime (D-012).

M0–M2 were built together (the protocol, outbox and recovery are tightly linked), so they land as one commit.

- M3 speed: `scripts/bench` (flush cost, chunk × parallel matrix, browser engine vs baseline under
  emulated networks), results in `docs/benchmarks/2026-12-09-loopback.md`; defaults 8 MiB × 4 confirmed;
  live speed/ETA, route pill (direct/relayed), slow-route banner.
- Slow scenarios run: 4.2 GB upload (server peak 86 MB), 1 GB browser upload (JS heap flat).

- M4 (built alongside M2, all covered by tests): status/history UI with retry/cancel/clear, text and link
  notes, Mac notifications, configurable destination and external drive, duplicate index plus early hint.
- M5: security pass (loopback-only bind, input and size limits, hashed tokens and redaction, JSON-only pairing,
  pip-audit: no known vulnerabilities in runtime dependencies), log rotation, install/uninstall,
  docs, requirement map (`docs/requirements-map.md`), independent reviewer subagent; all confirmed findings
  fixed (D-021).
- Final test run: 10 JS unit tests; 105 pytest (server unit, e2e fault injection, Playwright) including the
  slow 4.2 GB and 1 GB scenarios, all passing (`docs/test-reports/2026-12-09.md` has the default run).

## 2026-12-10: first real install
- Installed on the owner's Mac with Tailscale; phone paired and sending (~12 MB/s direct).
- Fixed: re-install failed to restart launchd (D-023) and silently kept stale code (D-024).
- Added `day_folders` (D-022); scripts use the installed copy (D-025); README setup/migration diagrams;
  MIT license; published at github.com/anshu-l/drop.
- Open items and ideas: [FUTURE_WORK.md](../FUTURE_WORK.md).

## 2026-12-12: Mac app
- Owner reported every real-device check passes.
- Built the optional Mac app (`mac/`, D-026): on-demand AppKit window over the CLI; notifications as "Drop"
  with osascript fallback (D-027); Command Line Tools build workaround (D-028). Installed on the owner's Mac
  and clicked through (status, checks, pairing, settings with restart, stop/start). Measured 18 MB while open.

## 2026-12-13: Self-contained Drop.app (1.2.0)
- Drop.app now carries its own Python, the server and the phone app (D-029); Set Up Drop, automatic repair of
  a moved app, and Uninstall Drop… in the app; `drop_server setup` / `uninstall` shared with the scripts.
- On the owner's Mac: switched the running server to the app, tested automatic repair, uninstall + set up
  from scratch (pairing, folder and address kept), Run Checks all ✔.

## 2026-12-13: Independent review and fixes (1.3.1)
- Three reviewers (server, phone app, Mac app/install/security/docs); every confirmed finding fixed with a
  test (D-031). Reviewer repro scripts re-run: notes in a second window, expired copy, unreadable source and
  slow link now all end in "done".

## 2026-12-13: Tailscale key reminders (1.3.0)
- Run Checks, the Mac app (from 30 days) and a daily notification (from 14 days, D-030) watch the Mac's and
  the phone's key expiry (both 8 June 2027 on the owner's tailnet). Checked with a fake Tailscale in the app.

## Not verified here (needs the owner)
- Real phone, share sheet, Chrome background behaviour, OPFS quota, Android file dates.
- Real Tailscale path, route direct/relayed, campus Wi-Fi vs hotspot speeds (the 70% target on the real path).
- The real `com.drop.server` install and `tailscale serve` (Tailscale isn't installed on the build Mac).

## Blocked / needs the owner
- Everything in `OWNER_CHECKLIST.md` (real phone, Tailscale, campus Wi-Fi).
