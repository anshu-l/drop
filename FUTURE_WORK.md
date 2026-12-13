# Future work

What changed after the first release, what still needs checking on real devices, and ideas for later.
Newest first. Design decisions are in [docs/decisions.md](docs/decisions.md) (D-022 to D-031).

## Self-contained Drop.app (2026-12-13)

| Change | Why | Decision |
|---|---|---|
| Independent review of the whole project (3 reviewers): every confirmed finding fixed with a test, except four rare ones listed in D-031 (1.3.1). | The owner asked for a full sanity check. | D-031 |
| Tailscale key expiry is watched: Run Checks shows each key's date, the app warns from 30 days before, Drop notifies daily from 14 days before and when a key has expired. (1.3.0) | Both keys expire on 8 June 2027 and the owner plans to renew them then; an expired key silently cuts the phone off. | D-030 |
| Run Checks reports free space in GB as Finder and the app do (10^9 bytes). | It said 60 GB where the app said 67 GB. | — |
| Drop.app carries its own Python, the server and the phone app (64 MB). The login agent runs the app's Python; the old copy in Application Support is removed. | Daily use and setup need no Terminal, uv or repository; nothing outside the app can break Drop. | D-029 |
| **Set Up Drop** and **Drop → Uninstall Drop…** in the app (also `drop_server setup` / `uninstall`, used by the scripts). The app repairs its login item by itself if it was moved. | A new Mac only needs a copy of Drop.app. | D-029 |
| `scripts/test` also builds Drop.app and checks its signature and bundled server. | A broken bundle is caught before it is installed. | D-029 |

## Mac app (2026-12-12)

| Change | Why | Decision |
|---|---|---|
| **Drop.app** in `~/Applications` (built by `scripts/install`): status, recent transfers, pairing with an on-screen QR code, folder and day-folder settings, start/stop/restart, checks, log. It runs only while its window is open: 18 MB, 0 MB when closed. | Idea 1 below, built the lightest way: the owner asked for the least memory, so it is an app opened on demand rather than a menu-bar icon that always runs. | D-026 |
| Notifications now come from **Drop** (once allowed in the app), falling back to Script Editor. | Clearer alerts; clicking one opens Drop. | D-027 |
| New CLI commands the app uses: `status --json`, `config get/set`; `pair --json` prints only JSON. | One source of truth: the app runs the same commands as Terminal. | D-026 |
| `mac/build.sh` works around a broken Command Line Tools install (duplicate SwiftBridging module map). | Every Swift build failed on the owner's Mac. | D-028 |

## Changes since the first release (2026-12-10)

First real install (on the owner's Mac, Galaxy S23 Ultra) and the changes it led to:

| Change | Why | Decision |
|---|---|---|
| New setting `day_folders` (default `true`). `false` saves every file straight into `dest_root`, with no `YYYY-MM-DD/` folders. Names still never collide (`name (2).ext`). | The owner wanted one flat folder (`~/Anshul's phone`, with a Desktop shortcut). | D-022 |
| `scripts/install` waits for the old launchd instance to stop before starting the new one, and retries. | Re-running install failed with `Bootstrap failed: 5: Input/output error`, leaving Drop stopped. | D-023 |
| `scripts/install` always rebuilds the server (`--reinstall-package drop-server`) and refuses to restart if the deployed code differs from the source. | uv reused a cached build with the same version number, so re-installs kept running **old code** without any warning. | D-024 |
| `scripts/pair`, `status`, `doctor` and `unpair` use the installed copy of the server when there is one. | The 180 MB development environment (`server/.venv`) is no longer needed day to day; it can be deleted, and `scripts/test` recreates it. | D-025 |
| README: diagrams of how it works, a step-by-step setup including all Tailscale steps, moving to a new Mac or phone, Mac → phone with Taildrop. MIT license. | The repo is public (github.com/anshu-l/drop) and has to be enough to set Drop up again on a new machine. | — |

Measured on the real setup: ~12 MB/s phone → Mac over a direct Tailscale connection (291 MB in 24 s),
~4–5 MB/s when relayed. That makes 10 GB about 15 minutes direct, or 35–40 minutes relayed. Server memory
is 12–35 MB, and the runtime takes ~78 MB of disk.

## Still to check on the real devices

From [OWNER_CHECKLIST.md](OWNER_CHECKLIST.md). On 2026-12-12 the owner reported that everything they tested
on the real devices works; the items are ticked on that report.

- [x] The diagrams on the GitHub README render (Mermaid; not previewed before pushing).
- [x] Phone: Tailscale set to **Always-on VPN**, so Drop works after a phone restart.
- [x] Mac: notifications from **Script Editor** allowed ("file saved" alerts).
- [x] Mac: open the Drop app once and allow its notifications, so alerts say "Drop" (allowed 2026-12-12).
- [ ] After the next Mac restart or login: Drop starts by itself from Drop.app (1.2.0 changed the login item;
      checked with launchctl, not yet across a real login).
- [x] Restart both devices, then send one photo: everything comes back by itself.
- [x] A big transfer with the screen locked and with Drop in the background (does Chrome pause it, and does it resume?).
- [x] Switching networks mid-transfer (Wi-Fi → hotspot).
- [x] A file over 2 GB (is there room for the phone's private copy, or does it fall back to *keep Drop open*?).
- [x] File dates on the Mac match the originals (Diagnostics → File date check).
- [x] Speed ceiling: run the speed test on `/diagnostics.html`. If the baseline is well above 12 MB/s, tune
      `chunk_size` / `parallel` (`scripts/bench`).
- [ ] Before 8 June 2027: Tailscale key expiry (both keys). Log in again on each device, or turn off key
      expiry for both machines in the admin console. Drop reminds you from 30 days before (D-030).

## Ideas for later

Roughly in order of value. Nothing here has been started.

1. ~~**Mac menu bar app**~~ **Done 2026-12-12 as an on-demand app** (D-026). Left: an optional always-on menu-bar
   icon, if ever wanted (~15–20 MB while running). Original note: status, *Pair a phone* with an on-screen QR code,
   *Open received folder*, Settings (folder, day folders), Start/Stop, Run checks, notifications named
   "Drop" instead of "Script Editor". A thin shell over the existing Python commands. Estimate 2–3 h.
   Deferred because the owner wants as few extra apps as possible.
2. **Mac → phone in Drop.** A "To phone" folder on the Mac and a *From Mac* list in the phone app, with
   resumable, verified downloads; files move to *Sent* once the phone confirms. Picks up only while Drop is
   open (no push service). Until then, use Taildrop (see README).
3. **One folder per phone.** Each paired phone gets its own destination folder automatically
   ("Anshul's phone", "Mom's phone").
4. **A Drop.app for others.** Python inside the app is done (D-029). Left: signing and notarization (needs
   an Apple Developer account, $99/year) so macOS doesn't warn about an unidentified developer, a `.dmg` or a
   GitHub release to download, auto-update, and an Intel build.
5. **For non-technical users** (only if Drop is to be shared widely):
   - A same-Wi-Fi mode that needs no Tailscale account.
   - An Android Play Store app (a wrapper around the PWA, $25 one-time).
   - Later, an iPhone app: iOS Safari has no Web Share Target, so it has to be native.
   - Opt-in diagnostics, a small beta with 3–5 people, and a simple website with a privacy statement.
   - Compared with existing tools (LocalSend, PairDrop), Drop's strength is reliability on big files.
