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
`parallel` in `config.toml`). Phone memory use is bounded by about parallel × chunk size (~32 MB).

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
