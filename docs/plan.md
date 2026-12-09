# Build plan

Source of truth: `docs/PRD.md` (transcribed from `docs/PRD.pdf`) plus the build prompt, which wins where
they differ. Decisions are in `docs/decisions.md`, status in `docs/progress.md`.

## Milestones
| # | Scope | Exit |
|---|---|---|
| M0 | Repo layout, uv project, server skeleton, PWA skeleton (manifest, service worker, share target, offline shell, Choose files), `scripts/doctor`, diagnostics page (baseline upload, OPFS large-file test, route, file dates). Every fallback designed in. | Health check, static shell, doctor parses Tailscale fixtures |
| M1 | Walking skeleton: share → upload → byte-identical file in `~/Drop/YYYY-MM-DD/` with progress | e2e round trip + Playwright share-target test |
| M2 | Reliability core: chunked resumable protocol, durable outbox, all file states, staging/verify/publish, crash recovery, expiry, pairing, offline shell + diagnosis, launchd, caffeinate, Wake Lock, free-space check, name rules, fault-injection suite | All fault scenarios pass with zero lost or corrupted files |
| M3 | `scripts/bench`, tuned defaults, live speed, route indicator, slow-route banner | Results committed in `docs/benchmarks/` |
| M4 | Status/history polish, text/link notes, notifications, external drive, duplicates | Auto tests + owner checklist items |
| M5 | Security pass, dependency audit, log rotation, clean-up review, install/uninstall/start/stop, docs, PRD walk-through, independent review | Fresh install from SETUP.md |

## Key technical choices (details in decisions.md)
- Custom `/api/v1` chunked protocol (D-001); SHA-256 per chunk + whole file, method A (D-002).
- F_FULLFSYNC before acknowledging a chunk; SQLite WAL with synchronous=FULL and fullfsync (D-003).
- Staging on the destination drive; atomic no-replace rename; recorded publish target for recovery (D-004).
- IndexedDB outbox written by the service worker before redirecting; OPFS copy in parallel with the upload;
  needs re-share plus fingerprint resume when no copy exists (D-006, D-011, D-012).
- Pairing code from a Mac-only CLI; hashed tokens (D-009).

## Open risks
1. **Chrome background behaviour on the S23 Ultra.** Uploads may pause when the screen locks or the app is
   backgrounded. Mitigation: Wake Lock, per-chunk progress, resume on reopen. Owner checklist items 6–8.
2. **OPFS quota for multi-GB videos.** Unknown until measured on the phone (diagnostics → storage test).
   The direct-upload fallback is built in and tested.
3. **Android file dates.** `File.lastModified` from a share may be the share time. The fingerprint doesn't
   use it (D-012). The owner checks this with diagnostics → file date check. The README says EXIF stays the
   source of truth.
4. **Real network speed.** No Tailscale on the build machine, so the 70% target over the real path is
   measured only by the owner (diagnostics → speed test). Loopback and emulated-network benchmarks are
   committed.
5. **Share-target navigation while uploading.** A new share navigates the open app window. A file that is
   still uploading without a finished OPFS copy then becomes needs re-share (resumable by fingerprint).
   Owner checklist item 9 measures how often this matters.
