# Decision log

Each entry gives the options, the choice and the reason. IDs are referenced from code comments and docs.

## D-001 Upload protocol: small custom protocol, not tus
- **Options:** (a) tus 1.0 with the creation, checksum and concatenation extensions; (b) a small custom
  chunked protocol under `/api/v1/`.
- **Choice:** (b).
- **Why:** Parallel chunks in tus need the concatenation extension (partial uploads then a final
  concatenation request). On top of that we need per-chunk checksums (checksum extension), a
  "which chunks do you hold" answer (tus only reports a single contiguous `Upload-Offset`), resume by
  fingerprint, a whole-file hash and duplicate detection. Python tus servers are thinly maintained, so we
  would end up writing most of it ourselves anyway. The custom protocol is 6 endpoints, fully specified in
  `README.md#protocol` and exercised by `tests/e2e`. It is versioned (`/api/v1/`) from day one.

## D-002 Whole-file verification: method A (in-order hash on the phone, re-hash on the Mac)
- **Options:** (A) the phone hashes the file in order while reading it for upload; the Mac hashes the
  assembled file once before publishing; (B) a manifest (list/tree) of chunk hashes.
- **Choice:** A, with SHA-256 for the whole file and for every chunk.
- **Why:** The phone reads slices strictly in order anyway (one pass, uploads run in parallel behind the
  reader), so A costs nothing extra on the phone. The Mac's final hash reads the bytes *as they are on
  disk* after a full flush, which is the strongest end-to-end check. The whole-file SHA-256 doesn't depend
  on chunk size, so the same value is the duplicate-detection key (D-008). When resuming, the phone
  re-reads the part the Mac already holds to rebuild the hash state (allowed by the PRD). SHA-256 over
  BLAKE3: SHA-256 is in Python's stdlib (hashlib, hardware-accelerated on Apple silicon), native in
  WebCrypto (per-chunk), and available as a small WASM build (hash-wasm, 18 KB) for streaming. BLAKE3
  would add a compiled Python dependency for no benefit at phone-network speeds.

## D-003 Durability: write, F_FULLFSYNC, then commit the chunk row, then acknowledge
- Every chunk is `pwrite`n at its offset in the staging file, flushed with `fcntl(F_FULLFSYNC)` (plain
  `fsync` on macOS does not flush the drive cache), then recorded in SQLite, then acknowledged. A crash at
  any point leaves either an unrecorded chunk (re-sent, overwritten) or a recorded, durable one.
- SQLite runs in WAL mode with `synchronous=FULL`, `fullfsync=ON`, `checkpoint_fullfsync=ON`.
- Per-chunk flushing, rather than group commit: see the measured cost in `docs/benchmarks/`. With 8 MiB
  chunks the flush is a small fraction of a chunk's transfer time over any phone network.

## D-004 Staging and publish
- Staging lives on the destination drive (`<dest_root>/.drop-staging/<transfer_id>.part`), so publishing is
  a single rename. Publish = record the target path in SQLite → `renamex_np(RENAME_EXCL)` (atomic, refuses
  to overwrite) → F_FULLFSYNC the folder → mark done. On filesystems without `RENAME_EXCL` (e.g. exFAT) a
  process lock plus an existence check is used (only Drop writes there).
- Name clash: the same name with identical content counts as "already on Mac"; different content gets
  `name (2).ext`, `name (3).ext`, …
- Start-up recovery uses the recorded target path to finish or redo an interrupted publish (tested by
  killing the server mid-verification and by simulating a crash between rename and commit).

## D-005 Destination drive missing
- If the destination drive isn't mounted when an upload starts, staging goes to the internal disk
  (`~/Library/Application Support/Drop/staging`).
- When the drive is missing at publish time, config `missing_drive` decides: `"fallback"` (default)
  publishes into `fallback_root` (`~/Drop`); `"hold"` keeps the verified file on the internal disk
  (state done, `held`). The phone shows it as safe on the Mac. It moves to the drive as soon as the drive
  is present, copied to a temporary name on the drive, flushed, re-verified, then renamed.
- If a drive is unplugged mid-upload, the next resume handshake notices the staging file is gone and
  restarts that file on internal staging (tested with a real `hdiutil` disk image).
- "Present" means the mount point is mounted (`os.path.ismount`), never just that the folder exists, so
  Drop never writes into an empty `/Volumes/<name>` folder on the boot disk.

## D-006 Phone storage: IndexedDB outbox + OPFS copies, copy in parallel with upload
- The service worker records each shared item in IndexedDB *before* redirecting (D-011), then hands the
  `File` objects to the page in memory. The page uploads straight from the live `File` while a copy streams
  into the Origin Private File System in parallel, so the copy never delays the upload.
- A copy that completes makes the item survive the app closing. If the app closes before the copy
  finishes, or no copy was possible (not enough quota, or QuotaExceeded mid-copy), the item becomes
  **needs re-share** and the re-share resumes on the Mac by fingerprint (D-012). Before marking needs
  re-share the app asks the Mac, which may already have finished the file.
- Storage-full fallback: `navigator.storage.estimate()` is checked before copying. Files that don't fit
  upload directly while the app is open, and the app shows a banner saying to keep Drop open.
- Copies are deleted at done, already on Mac, cancelled, expired and needs re-share; failed keeps its copy
  until retried or cleared. A live `File` stays in memory while the app is open, so Retry on an expired
  item can still send it.
- Outbox versioning: IndexedDB `drop` v1 with an upgrade hook, plus a `schema` field on every record with
  `migrateRecord()` steps (unit-tested), so an update never strands pending transfers.

## D-007 Server stack
Starlette + uvicorn (httptools) + stdlib sqlite3 on one dedicated DB thread. No FastAPI: we don't use its
validation or OpenAPI, and Starlette alone is a smaller install. Dependencies are starlette, uvicorn,
httptools and qrcode (pure Python, used for the pairing QR in the terminal).

## D-008 Duplicates
- The Mac keeps `delivered(sha256 → path)`. If a completed upload's hash is in the index *and that file
  still exists with the same size*, the result is "already on Mac" and nothing is saved. If the user
  deleted the Mac copy, sending again saves it again.
- Early hint: the create call answers `likely_duplicate` when a delivered upload had the same fingerprint.
  The app shows "looks like it is already on the Mac", but the full hash decides (PRD default).

## D-009 Pairing and tokens
- `scripts/pair` writes the SHA-256 of a random 6-digit code (10 min, single use) to SQLite and prints the
  code and a terminal QR of `https://<mac>.ts.net/#pair=CODE`. Each wrong guess counts against every live
  code, and 5 wrong guesses burn them, with a 1 s delay per failure. The phone swaps the code for a 256-bit
  token, which is stored only as SHA-256 on the Mac and in IndexedDB on the phone, and sent as
  `Authorization: Bearer`.
- There is no admin web page: pairing needs a terminal on the Mac. That is the simplest way to be sure
  nothing in the tailnet can mint tokens.
- Logs never contain headers or tokens (tested).

## D-010 Background behaviour on Android
- Screen Wake Lock is requested whenever an upload is active and re-requested when the page becomes
  visible again. The Mac uses `caffeinate -i -w <server pid>` while chunks arrive (released after 60 s
  idle; it dies with the server).
- Background Fetch was considered and not used: it re-downloads/uploads whole requests, which can't express
  chunked, verified, resumable uploads, and Chrome shows its own UI. Progress is saved per chunk and reopening
  resumes, which covers the cases Chrome suspends. The owner checklist records what the S23 Ultra does.

## D-011 Service worker records the share before redirecting (owner correction, 2026-12-09)
- The service worker writes the outbox record (transfer ID, name, size, type, state `queued`) to IndexedDB
  *before* answering the share POST with the redirect, so a share is recorded even if the page never loads.
  The in-memory file handoff to the page is unchanged. If the worker is killed before the page takes the
  files, the records still exist, and the app shows them as needs re-share by name (never forgotten). If
  IndexedDB fails in the worker, the page records the files itself.
- Covered by `tests/browser/test_app.py::test_share_record_written_by_service_worker_before_page`.

## D-012 Resume fingerprint excludes the modified date (owner correction, 2026-12-09)
- The fingerprint is `v1:<size>:<SHA-256 of first 1 MiB + last 1 MiB>:<first 16 hex of SHA-256(name)>`.
  `lastModified` is **not** part of it, because Android may report the share time as `lastModified`, which
  would stop re-shares from matching. The modified date is kept only as metadata for `os.utime` (FR-13).
- The phone (`web/js/hasher.js`) and the Python client (`drop_server/client.py`) compute identical
  fingerprints (a cross-checked unit test). The server treats the fingerprint as an opaque string,
  matched together with the size.

## D-013 Failed and expired are reported, not silently reopened
A create call for an upload the Mac marked failed or expired returns that state, so the phone shows it
with Retry (PRD rule 10). Only an explicit Retry (`retry: true`) or a fingerprint re-share reopens it.
A retried failed upload keeps its verified chunks; an expired one starts again.

## D-014 Chunk size and parallelism defaults
8 MiB chunks, 4 in flight, chosen from `scripts/bench` (docs/benchmarks/2026-12-09-loopback.md): best
combination on loopback, and the browser engine reaches 70–79% of a plain upload on an emulated 20 MB/s
link (three runs) and ~98% on a relayed-like 4 MB/s link. The flush (7 ms per 8 MiB) is far from limiting. The server
sends the tuning to the phone in `/status`, so it can be changed without an app update (`chunk_size`,
`parallel` in `config.toml`). Phone memory use is bounded by the chunks in flight plus those read ahead: about 7 × chunk size (~56 MB), see the 2026-12-13 review (D-031).

## D-015 The login agent runs a deployed copy outside the repo
- **Found while testing install:** macOS privacy protection (TCC) blocks background processes started by
  launchd from reading `~/Desktop`, `~/Documents` and `~/Downloads`. With the repo on the Desktop, the
  agent's Python hung opening `pyvenv.cfg`.
- **Choice:** `scripts/install` deploys a self-contained copy (a uv-managed venv with the server installed
  non-editable, plus the `web/` folder) to `~/Library/Application Support/Drop/app` and points the agent
  there. Re-run `scripts/install` after updating the code. This needs no Full Disk Access grant.

## D-016 Menu-bar icon (FR-19, Could): not built
`rumps` needs PyObjC, which roughly doubles the install size and idle memory, against the footprint rule.
`scripts/status` and the Mac notifications cover the need. It can be added later as an optional extra.

## D-017 Notifications via osascript
`display notification` runs through `/usr/bin/osascript`, with the text passed as argv (never interpolated
into AppleScript). Successes are batched ("3 files saved to …", after 5 s of quiet); failures and
"held until the drive returns" are immediate. The first notification may need permission (OWNER_CHECKLIST).

## D-018 Phase handoffs
The build prompt replaces the PRD's stop-at-each-gate process with a one-session build. Instead of
`docs/phase-N-handoff.md`, status is in `docs/progress.md`, test results in `docs/test-reports/`, and
device-only checks in `OWNER_CHECKLIST.md`.

## D-019 One engine per phone
The upload engine holds a Web Lock (`drop-engine`), so a browser tab and the installed app can't upload
the same outbox twice. The second instance waits and takes over if the first closes.

## D-020 Tests use the system Chrome
Playwright drives the installed Google Chrome (`channel="chrome"`), so no browser download is needed.
Mobile emulation uses a Galaxy S23-like profile. Network failures are simulated with a TCP fault proxy
(protocol tests) and with Chrome DevTools network emulation and server kills (browser tests).

## D-021 Fixes from the independent review (2026-12-09)
A reviewer subagent read the code against the PRD with fresh context. Confirmed findings and what changed:
1. **Critical:** `complete` answered `200 {state: failed}` for a file the Mac gave up on, and the phone treated
   any 200 that wasn't "already" as done, which released its copy. Now the server answers 409 `failed`,
   and the phone accepts only `done`/`already_on_mac` and checks the Mac's SHA-256 against its own
   (tests: `test_failed_file_is_never_reported_as_success`, `test_complete_with_different_hash_after_done_is_refused`).
2. `complete` on a finished upload now refuses a different whole-file hash (409 `sha_conflict`). The phone
   then starts again under a new transfer ID. This guards against two different files that share name,
   size, first and last MiB being joined by fingerprint adoption.
3. A chunk still in flight during cancel, expiry or a discard-failure could re-create the staging file. It
   is now deleted when its commit is refused (this was the flaky `test_cancel_deletes_partial_on_mac`).
4. "Already on the Mac under the same name" now deletes the redundant staging copy.
5. Drop open twice: the window that waits for the engine shows "Drop is open in another window", and the
   service worker tells the engine window about new shares, so it takes them. A fresh share whose file
   isn't handed over yet waits up to 65 s before it is called needs re-share
   (test: `test_share_into_second_window_is_sent_by_the_window_holding_the_engine`).
6. Fail loudly: Mac notifications are now also sent for an up-front disk-full refusal and for expiry.
   Failures only the phone can see (needs re-share) are shown on the phone.
7. Free space now counts the bytes other unfinished uploads still need, and a cross-drive publish checks
   the destination drive first. If that drive is full, the file is failed with a plain reason, never "done".
8. `publish_held` runs one at a time, and a crash between moving a held file and updating its row is
   recovered from the recorded target.
9. Cancelling while the Mac is already verifying says the file will still appear on the Mac.
10. The duplicate check re-hashes the earlier delivered file, so a Mac copy edited in place no longer counts.
11. `/pair` accepts JSON only (blocks guessing from web pages in the Mac's browser); `scripts/unpair`
    restarts the agent so cached tokens stop working at once; the bench reads the token from `DROP_TOKEN`;
    plist values are XML-escaped.
12. Start-up OPFS clean-up no longer races with copies of brand-new shares.

## D-022 Optional day folders (2026-12-10)
`day_folders = false` in config.toml publishes straight into `dest_root`. Default stays `true` (PRD:
`<dest>/YYYY-MM-DD/`). The no-overwrite rule is unchanged (`name (2).ext`). Test:
`test_day_folders_off_publishes_straight_into_dest_root`.

## D-023 Install waits for launchd to unload (2026-12-10)
`launchctl bootout` returns before the old instance has stopped, so an immediate `bootstrap` failed with
error 5 on every re-install. install now waits for the label to disappear (up to 10 s) and retries
bootstrap up to 5 times.

## D-024 Install always redeploys the current code (2026-12-10)
`uv sync --no-editable` reused a cached `drop-server` wheel with the same version, so re-installs ran
stale code with no warning. Found when a setting had no effect on the real install. install now passes
`--reinstall-package drop-server`, then compares every deployed module with the source and aborts before
restarting if any differs (fail loudly).

## D-025 Scripts use the installed copy (2026-12-10)
`pair`, `status`, `doctor` and `unpair` run the deployed venv's Python when it exists (that is the running
code), falling back to `uv run` from source. The development environment (`server/.venv`, ~180 MB) is then
only needed for `scripts/test` and `scripts/bench`, and can be deleted.

## D-026 Mac app: a window opened on demand, AppKit, driven through the CLI (2026-12-12)
- **Options:** (a) a menu-bar icon (always running); (b) a normal app whose window is opened when needed and
  that quits when it is closed; UI toolkit: AppKit, SwiftUI, Python `rumps`, Electron/Tauri.
- **Choice:** (b) in Swift with AppKit, built with `swiftc` from Apple's free Command Line Tools (no Xcode).
- **Why:** the owner asked for the least memory. Day to day nothing on the Mac needs attention (Share → Drop
  works on its own), so an always-running icon would cost memory for nothing. Measured: 18 MB physical
  footprint (peak 19 MB) while the window is open, 0% CPU idle, **0 MB when closed**. AppKit is the lightest
  native option (SwiftUI and `rumps`/PyObjC cost roughly 2–3×; Electron 100+ MB). This relaxes the PRD's
  "no Swift" rule with the owner's approval; "no Xcode" still holds, and the app is optional: Drop works
  fully without it.
- **One source of truth:** the app has no logic about transfers. It runs the deployed Python CLI
  (`status --json`, `pair --json`, `config get|set`, `unpair`, `doctor`) and launchctl, the same commands as
  the Terminal scripts, so it can't disagree with the server. There is still no admin web endpoint (D-009):
  anything on the tailnet reaches the server through `tailscale serve` as 127.0.0.1, so a local-only HTTP
  endpoint couldn't be told apart from the phone.
- **Refresh:** every 3 s, and only while the app is in front (a status call costs ~0.05 s CPU and a 28 MB
  child process that exits at once). Nothing runs in the background.
- **Settings:** `config set` edits one line of `config.toml` in place (comments kept), checks the result
  parses, writes atomically, then the app restarts Drop. Folders in Desktop, Documents and Downloads are
  refused with a plain reason, because the launchd agent can't write there (D-015); the check is done by
  name first so it never triggers a privacy prompt itself, case-insensitively and through the
  `/System/Volumes/Data` alias (APFS spellings of the same folder). The nearest existing folder must be
  writable (an unplugged `/Volumes/<drive>` is allowed: that is what `missing_drive` is for). A setting fixed
  by a `DROP_*` variable in the login item is refused with that reason, since the variable would override
  the file. New keys go above any `[table]`, and the result must parse to the new value before it replaces
  the file.
- **Restarts** wait for a *new* server process (launchd pid changes, answers health, still the same pid a
  second later), because `launchctl kickstart -k` returns before the old process exits; a crash-looping
  server after a bad setting is reported, not shown as success. Remove Phones restarts only a running Drop.
- **Independent review** (a fresh reviewer agent, like D-021) found no data-loss or exposure problems; its
  confirmed findings (the items above, a stale status overwriting the state after an action, an explicit
  "status unknown" state, the stop wait loop, a double-clicked Pair, install's swiftc check and leftovers)
  were all fixed.
- Tests: `test_set_config_value_*`, `test_cli_json_status_pair_and_config`; the app was clicked through on
  the real install (status, checks, pairing sheet, day-folders on/off with restart, stop/start), and the
  pairing QR code was decoded back to the pairing link with Apple's QR reader.

## D-027 Notifications as "Drop", falling back to osascript (2026-12-12)
- The server runs `Drop.app/Contents/MacOS/Drop --notify <title> <message>` on a short thread. That process
  posts through `UNUserNotificationCenter` (so macOS shows "Drop", and clicking a notification opens Drop)
  and exits. Any failure (no app, not allowed yet, timeout) falls back to `osascript` (shown as "Script
  Editor"), so a notification is never lost (rule 11, fail loudly).
- The permission prompt is only ever requested when the owner opens the app, never from the background, so
  a background notification can't stall on a prompt.
- "Off" in System Settings also falls back. Considered respecting it, but on the owner's Mac macOS recorded
  "off" when its permission banner was merely closed, so it isn't a reliable choice, and FR-15 makes
  notifications a Must. To silence Drop on purpose: `notify = false` in config.toml. While Drop isn't allowed,
  its window shows "Notifications come from Script Editor" with an **Allow…** button (opens the System
  Settings page). A timeout (8 s) also falls back, which in a rare race can show one notification twice: a
  duplicate is preferred over a lost alert.
- Bundle id `io.github.anshu-l.drop` (reverse DNS of the project's home), so its notification settings
  can't collide with another app's.
- Test: `test_notification_goes_through_app_and_falls_back_to_osascript`.

## D-028 Build workaround for a broken Command Line Tools install (2026-12-12)
On the owner's Mac every Swift build failed with "redefinition of module 'SwiftBridging'": a stale 2023
`usr/include/swift/module.modulemap` sits next to the newer `bridging.modulemap`. `mac/build.sh` detects
exactly that case and hides the stale file from the compiler with a `-vfsoverlay` (no `sudo`, no system
change). The permanent fix is `sudo rm /Library/Developer/CommandLineTools/usr/include/swift/module.modulemap`
or reinstalling the Command Line Tools; the build then works without the overlay.

## D-029 Drop.app is self-contained: its own Python, the server and the phone app inside (2026-12-13)
The owner wants to use Drop on the Mac without Claude or Terminal ever again, "like a published app, not a
fully published one". Before this, the login agent ran a venv in `~/Library/Application Support/Drop/app`
whose Python lived in uv's cache (`~/.local/share/uv`): cleaning or upgrading uv would have stopped Drop
starting, with no visible reason, and setting up needed Terminal.

- **Layout:** `Drop.app/Contents/Resources/runtime/python` is a copy of uv's python-build-standalone
  CPython 3.13 (relocatable; links only system libraries), trimmed of tests, Tk, IDLE, pip, headers and the
  static library, with the server and its locked dependencies (`uv export --frozen`) installed into it;
  `runtime/web` is the phone app. 64 MB in all, about what the old runtime took on disk.
- **Nothing inside the app changes after the build.** Bytecode is compiled at build time with
  `--invalidation-mode unchecked-hash` (valid however the app is copied) and every run uses `-B`, so the
  ad-hoc signature (every Mach-O first, then the bundle) stays valid; `scripts/test` checks this. The app is
  assembled in a temporary folder and moved into place whole, because macOS (App Management) refuses writes
  from Terminal into a folder that already looks like a signed app.
- **One setup path:** `drop_server setup` / `uninstall` (service.py, unit-tested with a fake launchd) are
  what the app's **Set Up Drop** and **Uninstall Drop…** run, and what `scripts/install` and
  `scripts/uninstall` run. Setup writes the login agent for `sys.executable` (so it always points at the
  copy that ran it), keeps the owner's `DROP_*` settings from the old plist, restarts launchd and waits until
  *this* copy answers (process path checked, not just the port), publishes with `tailscale serve`, and then
  removes the 1.0–1.1 copy in Application Support.
- **Login item stays a plain launchd plist** in `~/Library/LaunchAgents`, written by setup. Considered
  `SMAppService` (macOS 13), which shows "Drop" in Login Items and follows the app when moved, but rejected
  for now: with an ad-hoc signature (no Apple developer account) its behaviour across rebuilds is not
  something we can rely on, and the plist is the mechanism already proven on the owner's Mac. Moving the app
  is handled instead: when the window opens and the login item points at a copy that no longer exists (or at
  the 1.0–1.1 copy), the app runs setup by itself (after any transfer in progress for the old copy). Another
  existing copy is only reported, with a Set Up Drop button. Setup is refused outside an Applications folder
  (App Translocation would hand launchd a temporary path).
- **Uninstall** keeps received files always; "Also delete pairing, history, settings and logs" deletes only
  folders that are recognisably Drop's (`drop.db`/`config.toml`, `drop.log`), so a mistaken `DROP_LOG_DIR`
  can't cost the owner's files. The app stops reading status first (it would recreate the deleted data),
  then moves itself to the Trash.
- **Notifications** use the Drop.app the server runs from, wherever it is.
- `Drop --describe` builds the window off screen with the real status and prints what it shows: the way to
  check the window when it can't be scripted (macOS didn't expose its window to accessibility while another
  app was in front). It also found that the window only refreshed once it became active; it now refreshes
  once at launch too.
- **Still not done** (FUTURE_WORK idea 4): Developer ID signing and notarization ($99/year), a `.dmg`,
  auto-update, an Intel build. A copied Drop.app needs "Open Anyway" once on another Mac.
- Tested on the owner's Mac: install switched the running server to the app (pid's executable is the app's
  Python; 1.2.0); broken login item repaired automatically; uninstall (keep data) then Set Up from scratch
  restored the same pairing, folder and tailnet address; Run Checks all ✔; signature valid after running.

## D-030 Watch Tailscale key expiry (2026-12-13)
Tailscale device keys expire (on the owner's tailnet: Mac and phone both on 8 June 2027) and the owner
chose to renew them then rather than turn expiry off. An expired key drops the device off the tailnet and
Drop stops working with no hint in Drop itself, so Drop now watches the dates from `tailscale status --json`
(`KeyExpiry` of Self and of Android/iOS peers; a device with expiry turned off has none and is skipped):
- **Run Checks:** one line per key with its date; warning within 30 days, failure once expired.
- **Mac app:** an orange row from 30 days before, naming the device, with **Open Admin Console**
  (`status --json --url` carries `key_warning`, read when the window becomes active).
- **Notification:** the server checks a minute after start and then hourly, and from 14 days before (and
  after expiry) posts one notification a day. Only the soonest key is mentioned. Restarting the server on the
  same day can repeat it; acceptable for something that happens twice a year.
- Considered: a calendar event (needs calendar access, and stale if the key is renewed early); only the
  doctor line (needs the owner to look). The notification plus the window row needs nothing from the owner.
- Tests: `test_key_expiries_*`, `test_server_reminds_once_a_day_*`, `test_status_json_carries_the_key_warning_*`;
  the window checked with `Drop --describe` and a fake `DROP_TAILSCALE_BIN` (key expiring in 9 days).

## D-031 Independent review of the whole project, and fixes (2026-12-13, 1.3.1)
At the owner's request three independent reviewers (server and data integrity; phone app; Mac app, install,
security and docs) read the whole project and reproduced what they could in throwaway tests. None found a
way to mark a file done without a matching whole-file hash, to overwrite a file, or to expose Drop beyond the
tailnet. Fixed (each with a test, and the reviewers' own repro scripts re-run against the fix):
- **Purge never deletes received files.** Uninstall with "Also delete…" refuses while files are held for an
  unplugged drive (they were reported done to the phone), and deletes only Drop's own named files
  (drop.db*, config.toml, staging/, held/, its logs), never a whole folder. A destination inside Drop's
  own data or log folder is refused, and the start-up orphan sweep skips any folder that holds received files.
- **Held files:** one that can't move (drive full, read-only) no longer stops the others; it is said once and
  retried with back-off instead of every 5 s. A held file goes into the folder of the day it was received.
- **Unwritable destination:** a plain permanent error (403 `destination_unwritable`) and one Mac notification,
  instead of a 500 the phone retried silently forever.
- **Phone, slow links:** a chunk that times out switches that file to one chunk at a time, and the chunk
  timeout grows with chunk size (~32 KB/s minimum). Before, links under ~1.5 Mbit/s never progressed.
- **Phone copies:** an unreadable shared file continues from the phone's complete copy; expired items keep
  their copy so Retry works after Drop was closed; text or links shared into a second Drop window are sent.
- **Phone, smaller:** Drop's own 503s keep their message (not "server not running"); a short chunk is re-sent;
  cancel near "verifying" or of a file shared twice no longer misbehaves; progress resets network back-off;
  banners update only when they change (screen readers); buttons name their file; leftover speed-test records
  are removed; app text points to the Mac app instead of Terminal.
- **Mac app:** Set Up Drop Again in the menu and a row when Drop runs but isn't published; a config.toml typo
  shows one plain line naming the file; "receiving" counts only transfers that moved in the last 2 minutes;
  Set Up and Uninstall are disabled, and closing is blocked, while an action runs; CLI calls time out.
- **Build and scripts:** the app bundles only tracked phone-app files (a stray .DS_Store was served to the
  tailnet) and no longer contains the build Mac's paths or user name; scripts need uv only to run from source
  and use the login item's DROP_* settings, as the app does.
- **Known, not changed (rare, no file lost):** a crash in the instant a verified file moves into `held/`
  makes the phone re-send it; a crash between a cross-drive publish and its record, followed by a restart
  with the drive unplugged, can leave a second copy; content re-sent under another name while held is saved
  twice; a DROP_* setting in the login item can only be removed by editing the plist (the message says so).
