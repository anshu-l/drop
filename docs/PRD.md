# Drop — PRD for a Phone-to-Mac AirDrop Alternative

> Transcribed to Markdown from `docs/PRD.pdf` (Dec 9, 2026, Anshul) so tools and reviewers have a text
> source of truth. Wording is kept close to the original; tables are reproduced in full. Where the build
> prompt differs (single-session build, no phase gates that wait for the owner), the prompt wins; see
> `docs/decisions.md`.

Drop is a personal tool for sending any file from a Samsung Galaxy S23 Ultra to a MacBook. You tap Share
on the phone, and the file lands safely on the Mac. Reliability comes first: a file once shared must
never be silently lost or corrupted.

## How to use this PRD (note to the implementing agent)

This document sets direction and guardrails, not a detailed design. Where it does not fix a choice, you
decide. Pick the simplest option that meets the requirements, and record why.

**Fixed decisions (do not change without asking the owner):**
- The phone side is a web app (an installable PWA in Chrome on Android). No native Android app.
- The Mac side is a small server written in Python. No Xcode, no Swift, no native Mac app.
- Transfer runs one way only, phone to Mac.
- The user starts each transfer by tapping Share. There is no background auto-sync.
- It must work on a college Wi-Fi network that may block direct device-to-device traffic. The planned
  answer is Tailscale, a private network between the user's own devices.

**Priority order when requirements conflict:** 1. No data loss and no corruption 2. Correctness (the
right bytes, name and date on the Mac) 3. Speed 4. Ease of use 5. Extra features

**Working rules:**
- Keep a short decision log (`docs/decisions.md`). Record each real choice, the options considered and the reason.
- If a requirement proves infeasible, stop and write down why, with an alternative. Never drop a requirement silently.
- Each phase ends with its exit criteria demonstrated, not just written code.
- Prefer boring, well-known libraries and protocols over custom ones. Before inventing a protocol, check
  whether an existing one fits (for example a resumable-upload standard).

## Working with the owner

| Task | Who | What the agent provides |
|---|---|---|
| Code, unit tests, automated tests | Agent | Passing test runs |
| Fault-injection tests that can run from a script | Agent | A test report in `docs/test-reports/` |
| Tailscale sign-in and enabling HTTPS for the tailnet | Owner | Step-by-step instructions |
| Installing the PWA, sharing files, locking the screen, switching networks | Owner | A numbered checklist with expected results and space to note what happened |
| Speed measurements on campus Wi-Fi and hotspot | Owner runs, agent analyses | A one-command benchmark script and a results template |
| Changing a fixed decision | Owner | The options, trade-offs and a recommendation |

At each phase gate the agent: runs every automated check and records the results; writes
`docs/phase-N-handoff.md`; stops and waits for the owner's checklist results (never marks a device test as
passed itself); fixes what failed, then repeats the gate.

**Definition of done for a requirement:** the code exists, it has an automated test (or an owner checklist
item if only the real phone can test it), and it is listed in the handoff note.

**Ask the owner only for** device and network tests, account actions and changes to fixed decisions.
For everything else, decide, record it in the decision log and continue. Where this PRD lists a default,
use it without asking.

## Problem statement

Situation: Samsung Galaxy S23 Ultra and a MacBook (8 GB RAM, 256 GB storage). Most transfers happen on the
college Wi-Fi, which may stop devices from reaching each other directly. Files are of every kind: camera
photos and videos (including large 4K/8K clips), WhatsApp media, documents, audio and anything else.

Why existing options fall short: AirDrop is Apple-only (Quick Share AirDrop support not released for S23);
Quick Share apps for the Mac (NearDrop, QuickDrop) need the same local network; cloud services are slow,
may compress, need an internet round trip; USB cable needs manual work every time; Tailscale's Taildrop is
alpha, cannot resume when the Mac is the receiver, and cannot be customised.

Opportunity: an installed web app can register in Android's share menu (Web Share Target API); Tailscale
connects the phone and Mac on any network and gives the Mac a stable name with a trusted HTTPS certificate.

## Goals, non-goals and success metrics

Goals: 1. **Any file** — no type is refused. 2. **Reliable** — an interruption (network drop, app closed,
Mac asleep) pauses the transfer; it never loses or corrupts the file; transfers resume where they stopped.
3. **Fast** — throughput close to the limit of the network path. 4. **Low friction** — tap Share, choose
Drop, done. 5. **Clear status** — the user can always see whether each file is pending, sending, verified
on the Mac or failed.

Non-goals: Mac → phone; automatic camera-roll sync; sharing with other people / multiple users; native
apps, app stores or public hosting; editing or converting media.

| Metric | Target | How to measure |
|---|---|---|
| Files lost or corrupted | 0 | Checksum of the Mac copy matches the phone file, across the full test suite |
| Recovery after an interruption | Resumes automatically; re-sends at most the chunks that were in flight | Fault-injection tests |
| Throughput | At least 70% of a baseline upload over the same path | Compare with the Phase 0 baseline: a plain browser upload of one large file through the same tailscale serve address, on the same network |
| Steps to send | Share → Drop, with no confirmation | Manual check |
| Status accuracy | "Done" only after the Mac has verified and saved the file | Code review + tests |

The 70% figure is a starting target; any change needs the owner's approval.

## User and core journeys

1. **One-time setup:** install Tailscale on both devices; run the Drop server with one command (starts on
   login from then on); open the Mac's Tailscale address in Chrome and install Drop; pair once; send a test file.
2. **Share from any app (main path):** select items, Share → Drop; the Drop screen lists the files with a
   progress bar each; the Mac shows a notification when the batch is verified and saved; the phone shows
   each file as done ("safe on Mac").
3. **Interrupted transfer:** network drops / app switch / screen lock → Drop shows "paused, will resume";
   when the connection or app comes back, it continues from the last confirmed point.
4. **Pick files inside Drop:** a "Choose files" button using the normal file picker.
5. **Check history:** recent transfers, status, retry or clear failed ones.

## Functional requirements

### Phone web app (PWA)
- **FR-1 (Must):** installable from Chrome on Android; appears in the system share menu; accepts any file type (`*/*`), single or multiple files.
- **FR-2 (Must):** a "Choose files" button that uses the standard file picker.
- **FR-3 (Must):** as soon as files arrive from the share menu, the app records each one durably (name, size, transfer ID, confirmed progress). It also copies the file into browser storage where the browser allows. A file too large to copy uploads while the app stays open; if the app closes first, that file shows as "needs re-share" by name. A re-shared file is matched to its unfinished upload on the Mac by a fingerprint (name, size, modified date and a hash of the first and last few MB), so it resumes. A share is never silently forgotten.
- **FR-4 (Must):** each file shows its current state, with percent and speed while uploading and a reason when it fails.
- **FR-5 (Must):** retries and resumes on its own when the connection returns or the app is reopened.
- **FR-6 (Should):** history screen with retry, cancel and clearing done items.
- **FR-7 (Should):** keeps the screen awake during an active transfer where the browser allows.
- **FR-8 (Should):** shared text or links are accepted and saved on the Mac as a text note.
- **FR-23 (Must):** the app's screens are cached so Drop opens even when the Mac cannot be reached. It then says why in plain words: Tailscale is off on the phone, the Mac is offline or asleep, or the Drop server is not running. Pending files wait in the outbox.

### Mac server
- **FR-9 (Must):** receives files in parts, can tell the phone how much it already has, and continues from there.
- **FR-10 (Must):** verifies every finished file against a checksum from the phone before marking it done.
- **FR-11 (Must):** a file appears in the destination folder only once complete and verified; partial data lives in a separate staging area.
- **FR-12 (Must):** keeps the original file name; name clashes never overwrite an existing file.
- **FR-13 (Must):** keeps the original modified date where the phone provides it, and never changes file contents (EXIF etc. stay intact). Phase 0 checks whether the dates Android shares are correct; if not, the file's own metadata stays the source of truth and the README says so.
- **FR-14 (Must):** checks free disk space before accepting a file and refuses clearly if space is short.
- **FR-15 (Must):** a Mac notification when a batch finishes, and another when something fails.
- **FR-16 (Must):** starts on login and restarts itself if it crashes.
- **FR-17 (Should):** destination folder can be changed, including to an external drive. If that drive is missing, files wait in staging or go to a fallback folder; they are never dropped.
- **FR-18 (Should):** one folder per day of receipt, and a later re-send of the same file is detected and skipped.
- **FR-19 (Could):** a small menu-bar icon showing status, made in Python (e.g. `rumps`).

### Pairing and access
- **FR-20 (Must):** only paired devices can send. Pairing is a one-time step (code or QR shown by the Mac).
- **FR-21 (Must):** the server is reachable only inside the user's Tailscale network, never the public internet.

### Mac power
- **FR-22 (Must):** while a transfer is active, the server keeps the Mac from idle sleep (e.g. `caffeinate`) and releases it when idle. Lid-close sleep cannot be prevented; resume (NFR-3) covers that.

## Non-functional requirements

Reliability (top priority):
- **NFR-1:** No silent loss. Every shared file ends in a visible end state. Only "done" and "already on Mac" mean the file is safe on the Mac.
- **NFR-2:** No corruption. A file counts as delivered only after a full-file checksum matches on both sides.
- **NFR-3:** Interruption-safe. Network drop, Wi-Fi switch, app close, screen lock, Mac sleep, or server restart must not lose confirmed progress.
- **NFR-4:** Idempotent. Same chunk twice, or retrying with the same transfer ID, gives the same result as once. Sharing the same file again is handled by duplicate detection (FR-18).
- **NFR-5:** Crash-safe on both sides; both rebuild state from disk.
- **NFR-6:** The phone never deletes or changes the source file.

Speed:
- **NFR-7:** Media sent as-is: no compression, re-encoding or base64.
- **NFR-8:** Neither side ever loads a whole file into memory. Memory use stays flat whatever the file size.
- **NFR-9:** Checksums must not hold the transfer back: compute them while reading/receiving. The phone needs a streaming hash library (e.g. WASM BLAKE3 or SHA-256).
- **NFR-10:** Chunk size and parallel uploads tunable, defaults from benchmarks.
- **NFR-11:** The app shows current speed and whether Tailscale is direct or relayed.

Security and privacy:
- **NFR-12:** All traffic encrypted (Tailscale plus HTTPS). No third-party cloud storage.
- **NFR-13:** File names cleaned to block path tricks (`../`, absolute paths, hidden control characters).
- **NFR-14:** Secrets (pairing tokens) stored safely, never in the repository and never in logs.

Footprint and maintainability:
- **NFR-15:** Light on the Mac: no Xcode, no Docker, small idle CPU and memory. Python installed with `uv`.
- **NFR-16:** One command to install, one to start or stop, and a README a new user can follow.
- **NFR-17:** Structured logs and a simple health check endpoint.
- **NFR-18:** Automated tests for the transfer engine, including fault injection.

## System overview

Phone (share menu → Drop PWA → durable outbox) → Tailscale encrypted tunnel (HTTPS at *.ts.net,
resumable chunks, direct or relayed) → Mac Python server (listens locally only, progress in SQLite) →
staging area (partial files only) → verify checksum (phone hash = Mac hash) → destination folder (only
verified files land; Mac notification sent). The Mac confirms each verified file back to the outbox.

How a transfer works:
1. The user shares files to Drop. The app records each file in its outbox with a new transfer ID.
2. The app asks the server to open an upload for each file (name, size, date, transfer ID). If the server already knows that ID, it replies with how many bytes it holds.
3. The app sends the file in chunks, possibly several at once. Each chunk carries its own checksum. The server checks it, writes the chunk to staging and records progress. A bad chunk is refused and re-sent.
4. After the last chunk, the server checks the whole file. If it matches, the file moves into the destination folder and is recorded as done. If not, the server reports the mismatch and the app re-sends.
5. The app marks the file "safe on Mac" and releases it from the outbox. The Mac shows a notification for the batch.
6. If anything breaks, both sides keep their records. The next attempt starts again at step 2 and resumes.

## Reliability design principles

1. **Hold until confirmed.** The phone keeps its record until the Mac confirms the file is verified.
2. **The server holds the truth about progress.** When resuming, the phone asks the Mac how many bytes it has safely stored. It never trusts its own guess.
3. **Every file has a stable identity.** A transfer ID created once on the phone; retries reuse it.
4. **Write safely, then publish.** Staging first; only after the full checksum matches is the file moved into the destination in one step. Keep staging on the same drive as the destination so the final move is a single rename. If impossible, copy to a temporary name on the destination drive, verify again, then rename. If the destination drive is not connected, stage on the internal disk and publish when it returns (FR-17). After the rename, flush the folder too.
5. **Data must reach the disk before it counts.** Progress reported to the phone counts only data flushed to disk. Flush per chunk or per small group of chunks; on macOS a true flush needs F_FULLFSYNC. Always do a full flush before publishing.
6. **Verify end to end.** Each chunk carries its own checksum. For the whole file, either (A) the phone hashes the file in order as it reads it and the Mac hashes the assembled file once before publishing; or (B) both sides use a manifest of chunk hashes. Never hash the whole file in a separate pass before the upload starts. When resuming after the app closed, either restore a saved hash state or re-read the part already sent. Duplicate detection always uses a full-content hash that does not depend on chunk size. Choose a fast, strong hash and record the choice.
7. **Retry with patience.** Growing waits with randomness. Only permanent errors reach "failed".
8. **Clear states, legal transitions only.** A small state machine with exactly the states below, persisted on both sides.
9. **Recover on start-up.** The server reviews staging; the app resumes unfinished items.
10. **Clean up deliberately.** The Mac removes a partial upload after 7 days with no progress; the phone then shows "expired" with Retry.
11. **Fail loudly.** Any failure shows on the phone and as a Mac notification, with a plain reason and a next step.
12. **Know the browser's limits.** Android may pause or stop a backgrounded page. Progress saved per chunk; reopening resumes. Check Wake Lock / Background Fetch and record what works.

**Known risk to settle early:** large videos may need to be copied into browser storage (e.g. OPFS) to
survive the app closing. Confirm what is possible with multi-GB files on this phone and record the approach.

### File states

| State | Meaning | End state |
|---|---|---|
| queued | Recorded in the outbox, waiting to start | No |
| uploading | Chunks are being sent | No |
| paused | Waiting for the network, the app or the Mac; resumes on its own | No |
| verifying | All chunks sent; the Mac is checking the whole file | No |
| done | Verified and saved on the Mac | Yes |
| already on Mac | Same checksum as a file Drop already delivered; nothing new saved | Yes |
| failed | Permanent error (e.g. disk full or unreadable file), shown with a reason and Retry | Yes (Retry re-queues it) |
| expired | Partial upload removed after 7 days without progress; Retry starts it again | Yes |
| needs re-share | The phone can no longer read the file; shown by name | Yes |
| cancelled | Stopped by the user | Yes |

## Constraints and environment

| Area | Constraint | What it means for the design |
|---|---|---|
| Mac hardware | MacBook, 8 GB RAM, 256 GB storage | Stream to disk, low memory use, support an external drive, check free space |
| Mac tooling | No Xcode or Swift | Python server installed with a light tool (`uv`); no native app builds |
| Phone | Samsung Galaxy S23 Ultra, Chrome | Test the PWA in Chrome; Samsung Internet is not a target |
| Network | College Wi-Fi, may block device-to-device traffic | Tailscale; relays if direct fails (slower) |
| HTTPS | Installable web apps need a secure origin | `tailscale serve` at the Mac's `*.ts.net` name |
| Exposure | Personal tool | Listen locally, publish only inside the tailnet; never Funnel |
| Distribution | Personal, possibly shared later | Open-source-friendly repo, clear README, no paid developer accounts |

Suggested stack: Python async framework (FastAPI or Starlette) with streaming request handling, SQLite for
transfer state; plain HTML/CSS/JS PWA with a service worker for share target and offline shell, IndexedDB
and/or OPFS for the outbox; consider tus before a custom protocol (parallel chunks need its concatenation
extension); launchd agent; notifications via `osascript`.

Expected layout: `server/`, `web/`, `scripts/` (install, uninstall, start/stop, benchmark), `docs/`
(`decisions.md`, `phase-N-handoff.md`, `test-reports/`), `README.md`.

## Phase-wise execution plan

| Phase | Rough time-box | Main deliverable |
|---|---|---|
| 0 Feasibility | 1–2 days | Feasibility report with measured numbers |
| 1 Walking skeleton | 1–2 days | Share → file on the Mac |
| 2 Reliability core | 6–8 days | Resumable, verified transfers and the fault-injection suite |
| 3 Speed | 2–3 days | Tuned defaults and a benchmark report |
| 4 Everyday experience | 3–4 days + 7 days daily use | Status, history, notifications, duplicate handling |
| 5 Hardening | 2–3 days | Install script, README, security review |

**Phase 0:** Tailscale on both devices, hello-world over HTTPS at `*.ts.net`; minimal PWA with share target
(photo, 2 GB+ video, document); test storing a multi-GB shared file in browser storage; baseline test (plain
browser upload of one large file through the same tailscale serve address) on campus Wi-Fi, home Wi-Fi,
hotspot, noting direct vs relay; test backgrounded/screen-locked PWA during a long upload; check which file
dates Android shares provide (FR-13). Fallbacks: large files not storable → FR-3 fallback; Tailscale HTTPS
impossible → mkcert + hotspot (needs owner approval); some apps' files not shareable → Choose files (FR-2),
listed in README; uploads stop on screen lock → Wake Lock + resume, tell the user.

**Phase 1:** one upload endpoint saving to a fixed folder; PWA receives a share and uploads with basic
progress; server starts with one command. Exit: a photo and a 500 MB video arrive byte-identical.

**Phase 2:** chunked resumable uploads (FR-9); durable outbox, stable transfer IDs, idempotent chunks, full
state list on both sides (FR-3/4/5); chunk + whole-file verification, staging then publish (FR-10/11);
recovery on start-up, retry with backoff, 7-day expiry, start on login and auto restart (FR-16); free-space
check (FR-14), keep Mac awake (FR-22), dates and contents preserved (FR-13), safe names and clash rules
(FR-12, NFR-13); pairing, tailnet-only access, offline app (FR-20/21/23); fault-injection tests plus
automated browser tests.

**Phase 3:** benchmark chunk sizes and parallel uploads; make sure hashing and disk writes are not the
bottleneck; live speed and direct/relay type in the app (NFR-11). Exit: throughput meets the target.

**Phase 4:** polished status and history (FR-4, FR-6); Choose files (FR-2) and shared text/links (FR-8);
Mac notifications (FR-15); configurable destination, external drive, per-day folders and duplicate
detection (FR-17/18); screen awake (FR-7).

**Phase 5:** security review (tailnet-only exposure, token handling, input checks, dependency audit); log
rotation and review of the partial-upload clean-up; install/uninstall scripts, README and troubleshooting,
finished decision log; optional menu-bar icon (FR-19). Exit: a fresh setup following only the README works.

Later (not in this plan): Mac → phone, clipboard sync, local-network-only mode, more users.

## Requirement map

| Requirement | Phase | Verified by |
|---|---|---|
| FR-1 Share target, any file type | 1 | Owner |
| FR-3 Durable outbox | 2 | Auto + Owner |
| FR-4 File states shown | 2 (polished in 4) | Auto + Owner |
| FR-5 Automatic resume | 2 | Auto + Owner |
| FR-9 Resumable chunks | 2 | Auto |
| FR-10 Verification | 2 | Auto |
| FR-11 Staging, then publish | 2 | Auto |
| FR-12 Names kept, no overwrite | 2 | Auto |
| FR-13 Dates and contents kept | 2 (checked in 0) | Auto + Owner |
| FR-14 Free-space check | 2 | Auto |
| FR-16 Start on login, auto restart | 2 | Auto + Owner |
| FR-20 Pairing | 2 | Auto + Owner |
| FR-21 Tailnet-only access | 2 | Auto |
| FR-22 Keep Mac awake | 2 | Auto + Owner |
| FR-23 Opens offline, explains why | 2 | Auto + Owner |
| NFR-1 to NFR-6 Reliability | 2 | Auto + Owner |
| NFR-12 to NFR-14 Security | 2 (reviewed in 5) | Auto |
| NFR-7 to NFR-11 Speed | 3 (NFR-8 from 1) | Auto + Owner |
| FR-2 Choose files picker | 4 | Owner |
| FR-6 History | 4 | Owner |
| FR-7 Screen awake | 4 | Owner |
| FR-8 Text and links | 4 | Owner |
| FR-15 Notifications | 4 | Owner |
| FR-17 Destination, external drive | 4 | Auto + Owner |
| FR-18 Day folders, duplicates | 4 | Auto |
| FR-19 Menu-bar icon | 5 | Owner |
| NFR-15 to NFR-18 Footprint, logs, tests | Started in 1, finished in 5 | Auto |

## Testing and verification

### Fault-injection scenarios

| Scenario | Expected result | Gate |
|---|---|---|
| Wi-Fi turned off mid-upload, then back on | Pauses, then resumes from confirmed progress; final checks match | 2 |
| Switch network mid-upload (campus Wi-Fi to hotspot) | Resumes over the new path; no duplicate or partial file in the destination | 2 |
| Drop app closed or swiped away mid-upload | Reopening Drop resumes pending files; any file the phone can no longer read shows "needs re-share" | 2 |
| Phone screen locked for several minutes | Resumes on unlock, or continues if the browser allows | 2 |
| Mac server killed mid-upload | Restarts on its own (FR-16); the phone resumes; staging stays consistent | 2 |
| Mac would idle-sleep mid-upload | Stays awake during the transfer (FR-22); if the lid closes, the phone waits and resumes after wake | 2 |
| Same chunk sent twice | Stored once; no corruption | 2 |
| A chunk corrupted in transit (simulated) | That chunk's checksum fails; only that chunk is re-sent; never marked done while wrong | 2 |
| Mac disk nearly full | Clear refusal before upload (FR-14); nothing half-written in the destination | 2 |
| File names with emoji, Hindi text, spaces, `../` or very long names | Saved safely under a clean name; no path escape | 2 |
| 0-byte file, and a 4 GB+ video | Both arrive byte-identical; memory use stays flat on phone and Mac | 2 |
| 200 photos shared at once | All arrive; each shows the correct state | 2 |
| Tailscale switched off on the phone | Drop opens and says Tailscale is off (FR-23); files wait in the outbox | 2 |
| Partial upload abandoned past the expiry time (short timeout) | Mac removes it; the phone shows "expired" with Retry | 2 |
| Same file shared twice | Shows "already on Mac"; no second copy | 4 |
| External destination drive unplugged | Files held in staging or the fallback folder; user told | 4 |

Other testing: unit tests (state machine, chunk bookkeeping, file-name cleaning, checksums); automated
browser tests (Playwright driving Chrome, network failures simulated) for outbox, file states and resume; an
end-to-end harness that uploads from a script; speed benchmarks recorded with date, network and connection
type; a manual checklist for what only the real phone can test.

## Risks and default decisions

| Risk | Impact | Mitigation |
|---|---|---|
| Chrome pauses or stops the PWA in the background | Long transfers stall | Per-chunk progress, resume on reopen, Wake Lock, test background APIs; tell the user to keep Drop open for large batches |
| Multi-GB shared files cannot be stored in browser storage | Outbox not durable for big videos | Phase 0 test; FR-3 fallback (upload while open, else "needs re-share") |
| Campus network forces Tailscale to use a relay | Slow transfers | Show the connection type; suggest a phone hotspot for large batches |
| Some apps share a processed or compressed copy | Lower quality on the Mac | Record which apps do this; offer "Choose files" as the path to originals |
| Mac storage fills up | Transfers refused | Free-space check, external-drive destination, clear warning |
| Tailscale or Chrome changes behaviour | Feature breaks | Keep each dependency behind a small layer; document versions tested |

**Default decisions (the owner may override any of them):**
- **Duplicates:** the Mac keeps an index of checksums of files Drop has delivered (files placed by other means are not checked). A file whose content hash (independent of chunk size) matches that index is not saved again and shows "already on Mac". The check happens at the end; optionally the phone may first send a quick fingerprint to warn earlier; the full checksum still decides. A different file with the same name is saved as a numbered copy (`IMG_001 (2).jpg`).
- **Folder layout:** one folder per day (`YYYY-MM-DD`) inside the destination folder, original names kept.
- **Accepting files:** files from the paired phone are accepted automatically, with no prompt on the Mac.
- **History and clean-up:** finished items stay in history for 30 days. Failed or abandoned partial uploads are kept for 7 days, then cleaned up. On the phone, a file's stored copy is deleted once it reaches done, already on Mac, cancelled, expired or needs re-share; failed files keep it until retried or cleared. If browser storage fills up, new files use the FR-3 fallback and the app says so.
