# Drop

Send any file from an Android phone to your Mac, reliably. Tap **Share → Drop** in any app; the file lands
in a folder on the Mac (default `~/Drop/YYYY-MM-DD/`), byte for byte, even across network drops, app
closes, Mac sleep or a server crash. It works on networks that block device-to-device traffic (campus
Wi-Fi), because it runs over [Tailscale](https://tailscale.com), a free private network between your own
devices.

- **Phone:** an installable web app (PWA) in Chrome on Android, registered in the system share menu.
- **Mac:** **Drop.app** (64 MB on disk). It contains everything: a small Python server (~12–35 MB of RAM),
  started at login, listening on `127.0.0.1` only and published *inside your own tailnet* with
  `tailscale serve`, and a window for status, pairing (QR on screen) and settings. The window runs only while
  it is open (18 MB), so it costs nothing the rest of the time. Daily use needs no Terminal.
- **Direction:** phone → Mac only. (Mac → phone: Tailscale's built-in Taildrop, see the end of this page.)

**Contents:** [How it works](#how-it-works) · [Full setup, step by step](#full-setup-step-by-step) ·
[Moving to a new Mac or phone](#moving-to-a-new-mac-or-phone) · [Daily use](#daily-use) · [Mac app](#mac-app) ·
[Settings](#settings-mac) · [Commands](#commands) · [Troubleshooting](#troubleshooting)

More detail: [SETUP.md](SETUP.md) (setup with every click), [OWNER_CHECKLIST.md](OWNER_CHECKLIST.md)
(device tests), [FUTURE_WORK.md](FUTURE_WORK.md) (recent changes, open checks, ideas),
[docs/decisions.md](docs/decisions.md) (design decisions), [docs/PRD.md](docs/PRD.md)
(requirements).

## How it works

```mermaid
flowchart LR
    subgraph PHONE["📱 Android phone"]
        APP["Gallery / Files / any app"] -->|"Share → Drop"| PWA["Drop app (PWA in Chrome)<br/>outbox + private copy"]
        PWA --> TSP["Tailscale app<br/>(VPN, only for your devices)"]
    end
    TSP ==>|"encrypted tunnel (WireGuard)<br/>direct, or via a Tailscale relay"| TSM
    subgraph MAC["💻 Mac"]
        TSM["Tailscale<br/>tailscale serve: HTTPS on<br/>https://mac-name.tailnet.ts.net"] -->|"forwards to"| SRV["Drop server<br/>127.0.0.1:8765 (local only)"]
        SRV -->|"verified, atomic save"| DEST["📁 your folder<br/>e.g. ~/Drop/2026-12-10/"]
        LD["launchd login item"] -.->|"starts at login,<br/>restarts on crash"| SRV
    end
```

- Nothing is exposed to the internet. Only devices signed in to *your* Tailscale account can reach the Mac,
  and Funnel (Tailscale's public sharing) is never used: **Run Checks…** fails if it is on.
- Tailscale also gives the Mac a real HTTPS certificate for its private name, which Chrome requires before it
  will install the Drop app.

What happens when you share a file:

```mermaid
sequenceDiagram
    autonumber
    participant U as You
    participant P as Drop on the phone
    participant M as Drop server on the Mac
    participant D as Destination folder
    U->>P: Share → Drop (one or many files)
    P->>P: Record each file in the outbox (before the page even loads)
    P->>M: Open upload (name, size, fingerprint)
    M-->>P: Chunks I already have (resume)
    loop every missing 8 MiB chunk, 4 at a time
        P->>M: Chunk + SHA-256
        M->>M: Check hash, write, flush to disk (F_FULLFSYNC)
        M-->>P: Stored ✔ (progress only counts flushed data)
    end
    P->>M: Complete (SHA-256 of the whole file)
    M->>M: Re-hash the whole file from disk and compare
    M->>D: Atomic rename, never overwrites (name (2).ext)
    M-->>P: done · safe on Mac
    M->>U: Mac notification "file saved"
```

If the network drops, the app is closed, the Mac sleeps or the server crashes, the phone keeps the file in
its outbox and later sends only the missing chunks.

## Full setup, step by step

About 20 minutes, once. You need: a Mac (macOS 13+), an Android phone with Chrome, a free Tailscale account.

```mermaid
flowchart TD
    A["1. Tailscale account<br/>tailscale.com → Sign up (Google/GitHub/email)"] --> B["2. Mac: install Tailscale app<br/>menu bar icon → Log in"]
    A --> C["3. Phone: install Tailscale from Play Store<br/>sign in with the SAME account, switch on"]
    B --> D{"4. Admin console<br/>login.tailscale.com/admin/machines<br/>shows 2 machines Connected?"}
    C --> D
    D -- no --> B
    D -- yes --> E["5. login.tailscale.com/admin/dns<br/>Enable MagicDNS + Enable HTTPS Certificates"]
    E --> F["6. Mac: get Drop.app (copy it, or build it: uv, git clone, scripts/install)"]
    F --> G{"7. Drop app → Run Checks…<br/>all ✔ ?"}
    G -- "✘ (prints the fix)" --> F
    G -- yes --> H["8. Phone Chrome: open https://mac-name.tailnet.ts.net<br/>⋮ → Add to home screen → Install"]
    H --> I["9. Mac: Drop app → Pair a Phone… → enter 6-digit code in Drop<br/>pill turns green: Mac connected"]
    I --> J["10. Gallery → Share → Drop ✔"]
```

### 1–4. Tailscale on both devices
1. Create a free account at <https://tailscale.com> (**Get started**; sign in with Google, GitHub, Microsoft
   or email). This account *is* your private network ("tailnet").
2. **Mac:** install Tailscale from <https://tailscale.com/download/mac> (or the Mac App Store). Open it,
   click the Tailscale icon in the **menu bar** → **Log in**, sign in. Allow the VPN configuration if macOS
   asks. Tailscale adds itself to Login Items, so it starts with the Mac.
3. **Phone:** install **Tailscale** from the Play Store, sign in with the **same account**, switch it on and
   allow the VPN request.
   *Recommended:* Settings → Connections → More connection settings → VPN → ⚙️ next to Tailscale →
   **Always-on VPN**, so it reconnects after the phone restarts. Only traffic to your own devices goes
   through it; normal internet is unaffected.
4. Open <https://login.tailscale.com/admin/machines>. You should see **2 machines**, both **Connected**.
   If the Mac is missing, it is not logged in yet (step 2).

### 5. MagicDNS and HTTPS (once per tailnet, not per device)
Open <https://login.tailscale.com/admin/dns>:
- **MagicDNS** → Enable (gives the Mac a stable name like `my-mac.tail1234.ts.net`).
- **HTTPS Certificates** → Enable (lets Tailscale issue a real certificate for that name).

This is a setting of the whole tailnet; nothing to do on the phone.

### 6–7. Install Drop on the Mac
**If you have a Drop.app** (for example copied from another Mac with Apple silicon): put it in
**Applications**, open it and click **Set Up Drop**. That starts Drop now and at every login and publishes it
in your tailnet. The first time, macOS may say it can't check the app (it is not signed with a paid Apple
developer account): System Settings → Privacy & Security → **Open Anyway**.

**To build it from this repository** (needs `uv` and Apple's free Command Line Tools, no Xcode):
```sh
xcode-select --install   # Command Line Tools (skip if already installed)
# uv: a small Python manager (skip if `uv --version` works). Reopen Terminal afterwards.
curl -LsSf https://astral.sh/uv/install.sh | sh

git clone https://github.com/anshu-l/drop.git
cd drop
scripts/install     # builds Drop.app into ~/Applications and sets it up (login item, `tailscale serve`)
```
Then open **Drop** (Spotlight) → **Run Checks…**: every line should be ✔. The window shows your phone
address. After that, the repository is no longer needed: Drop.app carries its own Python, the server and the
phone app. Re-run `scripts/install` only to install a changed version of the code.
The very first HTTPS request can take ~15 s while Tailscale fetches the certificate.

### 8. Install the app on the phone
1. Tailscale on the phone is **on**.
2. Open **Chrome** (not Samsung Internet) → go to the address the Drop app shows (Address for the phone), e.g.
   `https://my-mac.tail1234.ts.net`.
3. ⋮ menu → **Add to home screen** → **Install** (on some versions: **Install app**). Choose *Install*, not
   *Create shortcut*: only the installed app appears in the share menu.
4. Open **Drop** from the home screen.

### 9. Pair (once per phone)
In the Drop app on the Mac: **Pair a Phone…** shows a 6-digit code and a QR code (valid 10 minutes, single
use; `scripts/pair` does the same in Terminal). Type the code into **Pair with your Mac** in Drop on the
phone (or scan the QR). The pill at the top turns green:
**Mac connected · direct** (or *relayed*).

### 10. Test
Gallery → pick a photo → **Share** → **Drop**. It shows **done · safe on Mac** and appears in the
destination folder. In the **Drop** app on the Mac, click **Allow** when macOS asks about notifications: "file saved" alerts then come from Drop. Until then they come from **Script Editor** (macOS
may ask to allow that too).

### After that: nothing to run
Drop starts at login, Tailscale starts at login, the `tailscale serve` mapping and the pairing are saved, and
the certificate renews itself. Day to day: **Share → Drop**. Things to know:
- The Mac must be on and logged in (lid may be closed when idle; keep it open during a big transfer).
- Tailscale device keys expire after ~180 days by default: Tailscale then asks you to log in again on that
  device (one tap). You can disable key expiry per machine in the admin console.
- Partial uploads left unfinished for 7 days are cleaned up; finished files are never touched.

## Moving to a new Mac or phone

```mermaid
flowchart LR
    subgraph OLD["Old Mac (optional clean-up)"]
        O1["Drop app → Uninstall Drop…<br/>(option: also delete pairing + history)"] --> O2["admin console → Machines →<br/>old Mac → ⋯ → Remove"]
    end
    subgraph NEW["New Mac"]
        N1["Tailscale: install + Log in<br/>(same account)"] --> N2["Copy Drop.app to Applications<br/>→ open → Set Up Drop"]
        N2 --> N3["Run Checks… ✔<br/>(new address: new-mac.tailnet.ts.net)"]
        N3 --> N4["Optional: choose the folder<br/>in the Drop app"]
    end
    subgraph PH["Phone"]
        P1["Chrome → new Mac's address<br/>→ Install app again"] --> P2["Pair a Phone… on the new Mac<br/>→ enter code"]
    end
    OLD -.-> NEW
    N3 --> P1
```

- **What carries over:** nothing needs to. The tailnet settings (MagicDNS, HTTPS) belong to your account,
  so a new Mac only needs to log in. Files you already received stay wherever you put them (copy them over
  with the rest of your data if you like).
- **What is per-Mac:** the pairing and history (in `~/Library/Application Support/Drop`) and the Mac's
  address. A new Mac has a new address, so the phone installs Drop from that address and pairs again.
  The old home-screen app can be uninstalled.
- **New phone:** install Tailscale (same account), open the Mac's address in Chrome, install Drop, then
  **Pair a Phone…** in the Drop app. To revoke all old phones: **Remove Phones…**.
- **Drop.app** is self-contained: copy it from the old Mac (AirDrop, USB) instead of building it again. It
  runs on Macs with Apple silicon and macOS 13 or later.
- **Your settings** live in `~/Library/Application Support/Drop/config.toml` (see [Settings](#settings-mac)).
  Choose the folder again in the Drop app, or copy the lines you changed to the new Mac's config.toml and
  click **Restart**.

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

## Mac app
**Drop.app** is Drop on the Mac: the server runs from inside it, started at login by launchd (the app's
window doesn't need to be open). Open the window from Spotlight when you want to:
- see whether Drop is running, what arrived recently (double-click a row to show it in Finder) and free space;
- **Pair a Phone…** (QR code and 6-digit code on screen) or **Remove Phones…**;
- change the received-files folder or turn day folders on/off (Drop restarts by itself to use it);
- **Start / Stop / Restart** Drop, **Run Checks…** (the doctor) and **Open Log**;
- see a warning from 30 days before the Mac's or the phone's Tailscale key expires (with **Open Admin
  Console**); from 14 days before, Drop also posts a daily notification;
- **Set Up Drop** on a new Mac (or **Drop → Set Up Drop Again…**, e.g. after fixing Tailscale; the window also
  offers it when Drop runs but isn't published in the tailnet), and **Drop → Uninstall Drop…** (received
  files are kept; optionally also delete pairing, history and settings, which is refused while files wait
  for an unplugged destination drive).

The window runs only while it is open (about 18 MB, nothing in the background) and closing it quits it; the
server keeps receiving files either way. Keep Drop.app in Applications. If you move it, open it once: it
notices that the login item points to the old place and repairs it by itself. The app only runs Drop's own
commands, so everything it shows can also be done in Terminal.

## Settings (Mac)
The Mac app changes the folder and day folders. For everything else, edit
`~/Library/Application Support/Drop/config.toml`, then click **Restart** in the Drop app:
```toml
dest_root = "/Users/you/Drop"          # or "/Volumes/MyDrive/Drop" for an external drive
day_folders = true                     # false: files go straight into dest_root (no YYYY-MM-DD/ folders)
missing_drive = "fallback"             # drive missing: "fallback" -> save into fallback_root,
                                       #                "hold" -> keep safely on the Mac, move when it returns
fallback_root = "/Users/you/Drop"
port = 8765                            # if you change it, click Set Up Drop again (re-points tailscale serve)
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
| `scripts/install` | Build Drop.app (with its own Python, the server and the phone app) into `~/Applications` and set it up: login item, `tailscale serve`. Also how to install changed code. |
| `scripts/start` / `scripts/stop` | Start or stop the server (it also starts at login) |
| `scripts/pair` | Show a one-time pairing code and QR for the phone |
| `scripts/unpair` | Remove all paired phones |
| `scripts/status` | Is it running, plus recent transfers |
| `scripts/doctor` | Check Python, server, launchd, Tailscale, MagicDNS/HTTPS, serve, Funnel off, phone route; prints fixes |
| `scripts/bench` | Speed benchmark (see docs/benchmarks). Against the real path: `DROP_TOKEN=… scripts/bench --url https://<mac>.ts.net` |
| `scripts/test` | Run every automated test and write a report to docs/test-reports |
| `scripts/uninstall [--purge]` | Same as **Uninstall Drop…**: remove the login item, serve mapping and Drop.app (`--purge`: also Drop's state). Received files are never deleted. |

Every command except `install`, `bench` and `test` is also a button in the Drop app; the scripts run the
app's own copy of the server code when Drop.app is installed.

## Troubleshooting
| Symptom | What to do |
|---|---|
| Drop isn't in the share menu | Install it from Chrome (⋮ → Install app), not as a bookmark. Look under **More** in the share sheet. Samsung Internet isn't supported. |
| "Tailscale is probably off on this phone" | Open the Tailscale app on the phone and switch it on. |
| "The Tailscale key of … expires" / "has expired" | Tailscale keys expire about every 6 months. On that device, open Tailscale and log in again (or turn off key expiry for it: admin console → Machines → ⋯ → Disable key expiry). Run Checks shows each key's date. |
| "The Mac is not answering" | The Mac is asleep, offline or the lid is closed. Wake it; Drop resumes. |
| "The Drop server is not running" | Drop app → **Start**. If it keeps stopping, **Open Log** (also `~/Library/Logs/Drop/launchd.err.log`). |
| "This phone is not paired" / "re-pair" | Drop app → **Pair a Phone…**, then enter the code in Drop on the phone. |
| Slow transfers, pill says *relayed* | Campus Wi-Fi blocks direct connections. Use the phone hotspot for big batches. |
| "Not enough space on the Mac" | Free space, or set `dest_root` to an external drive. Then tap Retry. |
| A file shows *needs re-share* | Share the same file to Drop again; it continues where it stopped. |
| No Mac notifications | Open the Drop app and click **Allow…** next to "Notifications come from Script Editor", or System Settings → Notifications → **Drop** (and **Script Editor**) → allow. |
| Drop app says "set up from a copy that is no longer there" | It repairs this by itself when it is in Applications; otherwise click **Set Up Drop**. |
| `scripts/install` fails to build | Install the Command Line Tools (`xcode-select --install`) and uv, then `scripts/install`. Nothing is changed when the build fails. |
| Anything else | Drop app → **Run Checks…**, then **Open Log** (`~/Library/Logs/Drop/drop.log`, JSON lines, rotated at 10 MB × 5). |

## Disk and memory footprint
| Part | Size |
|---|---|
| Drop.app: Python 3.13 (trimmed: no tests, Tk, IDLE or pip) | ~59 MB |
| Drop.app: server and its libraries (starlette, uvicorn, httptools, qrcode), precompiled | ~4 MB |
| Drop.app: phone web app | ~0.2 MB |
| Drop.app: the window | ~0.4 MB; 18 MB of RAM only while it is open |
| **Total (Drop.app)** | **~64 MB** |
| Drop's data (`~/Library/Application Support/Drop`: settings, pairing, history) and logs (≤ 60 MB) | small |
| *Optional, development only:* `server/.venv` with pytest, httpx and Playwright, created by `scripts/test` | ~180 MB (Playwright ~160 MB); delete it any time. Tests use your installed Google Chrome, so no browser download. |

The idle server uses about 12–35 MB of RAM and almost no CPU (docs/benchmarks/2026-12-09-loopback.md).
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
  `web/vendor/`), `mac/` (the Mac app: AppKit, and `mac/build.sh`, which bundles Python, the server and
  `web/` into Drop.app; `Drop --describe` prints what the window shows), `scripts/`, `tests/e2e/` (protocol-level fault-injection harness with a TCP fault proxy and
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

## Mac → phone
Drop only sends phone → Mac. For the other direction use Tailscale's built-in **Taildrop**: in Finder,
right-click a file → **Share** → **Tailscale** → your phone, or in Terminal
`tailscale file cp <file> <phone-name>:`. It arrives in the phone's Downloads (Tailscale must be on).

## License
[MIT](LICENSE). The vendored [hash-wasm](https://github.com/Daninet/hash-wasm) library in `web/vendor/` is
also MIT-licensed ([its license](web/vendor/hash-wasm.LICENSE)).
