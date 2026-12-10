# Drop

Send any file from an Android phone to your Mac, reliably. Tap **Share → Drop** in any app; the file lands
in `~/Drop/YYYY-MM-DD/` on the Mac, byte for byte, even across network drops, app closes, Mac sleep or a
server crash. It works on networks that block device-to-device traffic, because it runs over
[Tailscale](https://tailscale.com).

- **Phone:** an installable web app (PWA) in Chrome on Android, registered in the system share menu.
- **Mac:** a small Python server, started at login by launchd, listening on `127.0.0.1` only and published
  inside your tailnet with `tailscale serve` (HTTPS at `https://<mac>.<tailnet>.ts.net`).
- **Direction:** phone → Mac only. You share manually; nothing syncs in the background.

First-time setup: **[SETUP.md](SETUP.md)**. Device tests: **[OWNER_CHECKLIST.md](OWNER_CHECKLIST.md)**.
Design decisions: [docs/decisions.md](docs/decisions.md). Requirements: [docs/PRD.md](docs/PRD.md).

## Daily use
- **Share:** in Gallery, WhatsApp, Files or any app, select one or many items → Share → **Drop**. Drop opens
  and shows every file with its state, percent, speed and time left. No confirmation is needed.
- **Choose files:** for apps that don't offer Share (or that share a compressed copy), open Drop and tap
  **Choose files**.
- **Text and links:** sharing a link or text saves it on the Mac as `<title> <date>.txt`.
- **When it says done · safe on Mac,** the Mac has verified the whole file against the phone's checksum and
  saved it. Until then the phone keeps the file in its outbox.
- **Big batches on a slow route:** if Drop shows the *slow route* banner (Tailscale is relaying through a
  server because campus Wi-Fi blocks direct connections), connect the Mac to your **phone's hotspot**.
  That gives a direct path and is the fastest way to move many GB. Drop continues automatically.
- **Keep Drop open for huge files when storage is low.** Drop keeps a copy of each shared file in its private
  storage, so the transfer survives the app closing. If the phone doesn't have room for the copy, the file
  says *keep Drop open*. If Drop is closed anyway, the file shows *needs re-share*: share it again and it
  continues where it stopped.
- **History:** finished items stay in the list for 30 days. **Clear finished** tidies the list. Failed items
  have **Retry** (and **Clear**).

### File states
| State | Meaning |
|---|---|
| queued | In the outbox, waiting |
| uploading | Chunks being sent |
| paused | Waiting for the network, the app or the Mac; resumes on its own (the reason is shown) |
| verifying | All chunks sent; the Mac is checking the whole file |
| **done** | Verified and saved on the Mac |
| **already on Mac** | Drop already delivered a file with exactly the same content; nothing new saved |
| failed | Permanent problem (e.g. Mac disk full), shown with the reason and Retry |
| expired | The Mac removed the unfinished upload after 7 days without progress; Retry sends it again |
| needs re-share | The phone can no longer read the file; share it again (it resumes) |
| cancelled | You cancelled it; the Mac deletes the partial upload (if the Mac was already saving the finished file, it says so and the file appears on the Mac) |

Only **done** and **already on Mac** mean the file is safe on the Mac.

## How it stays reliable
1. **Recorded before anything else.** The moment you share, the service worker writes each file to the
   phone's outbox (IndexedDB), before the app screen even loads.
2. **A copy on the phone, made while uploading.** The app uploads straight from the shared file while copying
   it into private browser storage (OPFS) at the same time, so closing the app doesn't lose it.
3. **Chunks with checksums.** Files go in chunks (8 MiB by default, several in parallel). Each carries a
   SHA-256. The Mac rejects a damaged chunk and only that chunk is re-sent.
4. **Disk before acknowledgement.** The Mac acknowledges a chunk only after it is on disk (`F_FULLFSYNC`)
   and recorded in SQLite. Progress shown on the phone is what the Mac has safely stored.
5. **Resume, never restart.** Every file has a transfer ID. After any interruption the phone asks the Mac
   which chunks it holds and sends only the rest. A re-shared file is matched by fingerprint (name + size
   + hash of its first and last MiB).
6. **Verify, then publish atomically.** After the last chunk, the Mac hashes the assembled file and
   compares it with the SHA-256 the phone computed while reading. Only then is the file renamed into the
   destination folder in one atomic step that never overwrites anything. Partial data stays in a hidden
   `.drop-staging` folder.
7. **Crash recovery.** On start-up the Mac reconciles staging with its database and finishes or resumes
   anything interrupted. launchd restarts the server if it crashes. `caffeinate` keeps the Mac from idle
   sleep during transfers.

## Settings (Mac)
Edit `~/Library/Application Support/Drop/config.toml`, then run `scripts/stop && scripts/start`:
```toml
dest_root = "/Users/you/Drop"          # or "/Volumes/MyDrive/Drop" for an external drive
day_folders = true                     # false: files go straight into dest_root (no YYYY-MM-DD/ folders)
missing_drive = "fallback"             # drive missing: "fallback" -> save into fallback_root,
                                       #                "hold" -> keep safely on the Mac, move when it returns
fallback_root = "/Users/you/Drop"
port = 8765                            # if you change it, run scripts/install again (re-points tailscale serve)
chunk_size = 8388608                   # upload tuning sent to the phone (see docs/benchmarks)
parallel = 4
```
Other defaults: partial uploads are removed after 7 days without progress; a file whose content Drop
already delivered (and that is still on the Mac) is not saved twice; files from the paired phone are
accepted without a prompt; the Mac refuses a file if the disk would drop below 512 MB free.

**File dates:** Drop sets the Mac file's modified date to the date the phone reports, and never changes
file contents, so EXIF and other metadata stay intact. Android may report the *share time* instead of the
original date (check with Diagnostics → File date check). In that case the date stored *inside* the file
(EXIF "date taken" for photos and videos) is the source of truth; Photos and most media apps use it.

## Commands
| Command | What it does |
|---|---|
| `scripts/install` | Install or update: Python via uv, deploy the server, login item, `tailscale serve` |
| `scripts/start` / `scripts/stop` | Start or stop the server (it also starts at login) |
| `scripts/pair` | Show a one-time pairing code and QR for the phone |
| `scripts/unpair` | Remove all paired phones |
| `scripts/status` | Is it running, plus recent transfers |
| `scripts/doctor` | Check Python, server, launchd, Tailscale, MagicDNS/HTTPS, serve, Funnel off, phone route; prints fixes |
| `scripts/bench` | Speed benchmark (see docs/benchmarks). Against the real path: `DROP_TOKEN=… scripts/bench --url https://<mac>.ts.net` |
| `scripts/test` | Run every automated test and write a report to docs/test-reports |
| `scripts/uninstall [--purge]` | Remove the login item and serve mapping (`--purge`: also Drop's state). Received files are never deleted. |

## Troubleshooting
| Symptom | What to do |
|---|---|
| Drop isn't in the share menu | Install it from Chrome (⋮ → Install app), not as a bookmark. Look under **More** in the share sheet. Samsung Internet isn't supported. |
| "Tailscale is probably off on this phone" | Open the Tailscale app on the phone and switch it on. |
| "The Mac is not answering" | The Mac is asleep, offline or the lid is closed. Wake it; Drop resumes. |
| "The Drop server is not running" | `scripts/start`. If it keeps stopping, see `~/Library/Logs/Drop/drop.log` and `launchd.err.log`. |
| "This phone is not paired" / "re-pair" | `scripts/pair` on the Mac, then enter the code in Drop. |
| Slow transfers, pill says *relayed* | Campus Wi-Fi blocks direct connections. Use the phone hotspot for big batches. |
| "Not enough space on the Mac" | Free space, or set `dest_root` to an external drive. Then tap Retry. |
| A file shows *needs re-share* | Share the same file to Drop again; it continues where it stopped. |
| No Mac notifications | System Settings → Notifications → **Script Editor** → allow. |
| Anything else | `scripts/doctor`, then the log `~/Library/Logs/Drop/drop.log` (JSON lines, rotated at 10 MB × 5). |

## Disk and memory footprint
| Part | Size |
|---|---|
| Python 3.13 (uv-managed, shared with other uv projects) | ~72 MB |
| Deployed server (venv: starlette, uvicorn, httptools, qrcode) | ~4 MB |
| Phone web app | ~0.2 MB |
| **Runtime total** | **~76 MB** |
| *Optional, development only:* dev venv in `server/.venv` with pytest, httpx and Playwright | ~180 MB (Playwright ~160 MB). Tests use your installed Google Chrome, so no browser download. |

The idle server uses about 34 MB of RAM and almost no CPU (docs/benchmarks/2026-12-09-loopback.md).
Memory stays flat during transfers of any size: a 4.2 GB upload peaked at 86 MB.

## Protocol (`/api/v1`)
All requests except `health` and `pair` need `Authorization: Bearer <device token>`.

| Method and path | Purpose |
|---|---|
| `GET /health` | Liveness |
| `POST /pair {code, device_name}` | Swap a one-time code for a device token |
| `GET /status` | Tuning, destination and free space, Tailscale route (direct/relayed), stats |
| `POST /uploads {transfer_id, name, size, mtime, mime, fingerprint, chunk_size, retry?}` | Open or resume. Idempotent. Returns state, chunk size and the chunk ranges already held. An unknown ID with the fingerprint of an unfinished upload returns that upload's ID (re-share). 507 if the disk is too full. |
| `PUT /uploads/{id}/chunks/{i}` + `X-Chunk-SHA256` | One chunk, raw bytes. 422 if the checksum fails (re-send just this chunk); a duplicate is a no-op. |
| `POST /uploads/{id}/complete {sha256}` | Verify the whole file and publish → 200 `done` / `already_on_mac` (or `verifying`, then poll). 409 `hash_mismatch` resets the file; 409 `failed` if the Mac gave up on it (never a 200); 409 `sha_conflict` if a different whole-file hash was already recorded for this ID. |
| `GET /uploads/{id}`, `POST /uploads/query {transfer_ids}` | Status |
| `DELETE /uploads/{id}` | Cancel (deletes the partial upload) |
| `POST /diag/sink` | Baseline speed test (body read and discarded) |
| `GET /route` | Tailscale route to the calling device |

## Development
- Layout: `server/` (Python package and unit tests), `web/` (PWA, no build step, vendored hash-wasm in
  `web/vendor/`), `scripts/`, `tests/e2e/` (protocol-level fault-injection harness with a TCP fault proxy and
  real disk images), `tests/browser/` (Playwright + Chrome), `docs/`.
- Run the server from the repo: `uv run --project server python -m drop_server serve` (env `DROP_*`
  overrides any setting, e.g. `DROP_PORT=9000 DROP_DEST_ROOT=/tmp/x`).
- Without Tailscale (development only): serve HTTPS locally with a self-signed certificate:
  `openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=localhost -keyout /tmp/k.pem -out /tmp/c.pem`
  then `uv run --project server python -m drop_server serve --ssl-cert /tmp/c.pem --ssl-key /tmp/k.pem`
  (tested by `tests/e2e/test_faults.py::test_https_self_signed_smoke`). A phone won't install the PWA from a
  self-signed origin, which is why the real setup uses `tailscale serve`.
- Tests: `scripts/test` (≈2 minutes), or `scripts/test --all` to include the 4 GB and 1 GB memory scenarios.
- Security notes: the server binds to `127.0.0.1` only and refuses any other bind address. Exposure is
  `tailscale serve` only (doctor fails if Funnel is on). Tokens are stored hashed and never logged. File
  names are cleaned (no path separators, `..`, control or bidi characters; emoji and Hindi kept; 255-byte
  limit). Input sizes are bounded (JSON ≤ 256 KB, chunk ≤ 64 MiB, file ≤ 1 TiB).
