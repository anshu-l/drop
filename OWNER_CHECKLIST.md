# Owner checklist: tests only the real phone and Mac can do

These checks can't be automated from the build machine (real share menu, real Android/Chrome behaviour,
campus network, Tailscale). Nothing here has been marked as passed by the agent. Fill in **What happened**
and keep the file in the repo. If a step fails, note it and tell the agent; the fallback is already built in.

Before you start: finish `SETUP.md` (Tailscale on both devices, `scripts/install`, Drop installed on the
phone, paired). Keep `scripts/status` and `tail -f ~/Library/Logs/Drop/drop.log` open on the Mac if you like.

Useful test files on the phone: a photo, a 500 MB+ video, a 2 GB+ video (record one in 4K), a PDF, a
WhatsApp image and video, a voice note, a file with an emoji or Hindi name.

---

### 0. macOS notifications (do this first)
1. Send any small file with Drop (step 2 below) and watch the top right of the Mac screen.
2. Open the **Drop** app on the Mac (Spotlight → Drop). macOS asks whether Drop may send notifications:
   click **Allow**. Notifications then come from **Drop**. (Without that, they come from **Script Editor**
   through `osascript`, and macOS may ask about Script Editor instead.) If nothing appears, open
   **System Settings → Notifications → Drop** (or **Script Editor**) and turn on **Allow notifications**,
   with banners or alerts.
3. Send another file.

**Expected:** a notification "<name> saved to ~/Drop/<date>" within about 5 seconds of the file showing
**done** on the phone.
**What happened:**

### 1. Install and share-menu entry (FR-1)
1. In Chrome on the phone, open `https://<your-mac>.<tailnet>.ts.net/` → menu ⋮ → **Install app** (or "Add
   to Home screen" → Install).
2. Open Gallery, select one photo → Share.

**Expected:** **Drop** appears in the share sheet (it may be under "More" the first time; you can pin it).
**What happened:**

### 2. Main path: share from Gallery (Journey 2)
1. Gallery → select 1 photo and 1 video (500 MB+) → Share → Drop.
2. On the Mac, run `shasum -a 256` on both files in `~/Drop/<today>/`; on the phone, compare with a checksum
   app if you have one, or open both on the Mac and check they play and look right.

**Expected:** Drop opens with both files listed, each with a progress bar, percent, speed and time left. Both
reach **done · safe on Mac**. The Mac shows one notification for the batch. The files are byte-identical;
photos keep their EXIF data (check with Preview → Tools → Show Inspector).
**What happened:**

### 3. Any file type, many apps
Share from each of: **Files** (a PDF, a ZIP), **WhatsApp** (an image, a video, a document, a voice note),
**Google Photos**, **Samsung Gallery**, **Voice Recorder**, **Chrome** (a downloaded file), and a
**link or text** from Chrome (Share → Drop).

**Expected:** every item arrives. The link or text arrives as `<title> <date>.txt` with the URL inside.
Note any app where Drop isn't offered, or where the file arrives smaller or re-compressed than the
original. Use **Choose files** in Drop for those (step 4).
**What happened (app → result):**

### 4. Choose files button (FR-2)
1. Open Drop → **Choose files** → pick 3 files from different folders.

**Expected:** all three upload and reach done.
**What happened:**

### 5. Big video: 2 GB+ (and 4 GB+ if you have one)
1. Before this test, open Drop → **Diagnostics** → **Phone storage test** with 4 GB, and note the result.
2. Share a 2 GB+ video to Drop. Leave the app open and the screen on.

**Expected:** the storage test says PASS or FAIL at a given size. That tells you how big a file Drop can
keep a copy of. The upload completes, and the file on the Mac is byte-identical (`shasum -a 256`). If the
video was larger than the storage test allows, the item says "keep Drop open (no copy on phone)".
**What happened (storage test result, upload result, time taken):**

### 6. Screen lock during an upload
1. Share a 1 GB+ video. When it is about 20% done, press the power button to lock the phone. Wait 3
   minutes, then unlock.

**Expected:** either the upload kept going while locked (Drop holds a Wake Lock, but Android may still
suspend Chrome), or it shows **paused** and continues by itself within a few seconds of unlocking. It
never starts from zero. Note which of the two happened.
**What happened:**

### 7. Switch apps / swipe Drop away mid-upload
1. Share a 1 GB+ video. At about 30%, switch to another app for 2 minutes, then come back.
2. Share another 1 GB+ video. At about 30%, open Recents and **swipe Drop away**. Reopen Drop from the home
   screen.

**Expected:** (1) it continues where it stopped. (2) After reopening, the file resumes from about 30%, if
its copy on the phone had finished. Otherwise it shows **needs re-share** with the file name. Then share
the same video again: it should continue from about 30% (shown as "resumed"), not from 0%.
**What happened:**

### 8. Network drop and network switch
1. Share a 1 GB+ video. At about 25%, turn Wi-Fi off; wait 30 seconds; turn it back on.
2. Share another one. At about 25%, switch from campus Wi-Fi to your phone hotspot (or to mobile data).

**Expected:** (1) it shows **paused** with a plain reason ("This phone is offline…"), then continues by
itself. (2) It continues over the new network. Neither case leaves a second copy or a partial file in
`~/Drop/<today>/` (no `.part` files there; staging is the hidden `.drop-staging` folder).
**What happened:**

### 9. Sharing again while an upload is running
1. Share a 1 GB+ video. While it uploads, go to Gallery and share one photo to Drop.

**Expected:** the photo is added. The video keeps going, or, if Android reloaded Drop before the video's
phone copy finished, it shows needs re-share and a re-share resumes it. Note which.
**What happened:**

### 10. Tailscale switched off on the phone (FR-23)
1. Turn Tailscale off on the phone. Open Drop.
2. Share a photo to Drop.
3. Turn Tailscale back on.

**Expected:** Drop opens instantly (offline shell) and says "Can't reach the Mac. Tailscale is probably off
on this phone…". The photo waits as **paused**. Within about 15 seconds of turning Tailscale back on (or
tapping the status pill), it uploads.
**What happened:**

### 11. Mac asleep / lid closed / server stopped
1. Close the Mac's lid. On the phone, share a photo. Wait 1 minute, then open the lid and log in.
2. On the Mac run `scripts/stop`. Share a photo. Then run `scripts/start`.

**Expected:** (1) Drop says the Mac isn't answering (asleep or offline), then uploads after the Mac wakes.
(2) Drop says "The Mac is reachable, but the Drop server is not running", then uploads after
`scripts/start`.
**What happened:**

### 12. Mac stays awake during a long transfer (FR-22)
1. Set System Settings → Lock Screen → "Turn display off" / energy settings so the Mac would idle-sleep
   soon. Share a 2 GB video and don't touch the Mac.
2. During the upload, run `pmset -g assertions | grep -i caffeinate` on the Mac.

**Expected:** a `PreventUserIdleSystemSleep` assertion from `caffeinate` is listed during the upload and
disappears about a minute after it ends. The Mac doesn't sleep mid-transfer.
**What happened:**

### 13. Server restart and crash recovery (FR-16)
1. Share a 1 GB+ video. At about 40%, run on the Mac:
   `kill -9 $(launchctl print gui/$(id -u)/com.drop.server | awk '/pid =/{print $3}')`.
2. Log out of macOS and back in (or reboot) and check that Drop is running (`scripts/status`).

**Expected:** (1) the phone shows paused for a few seconds; launchd restarts Drop; the upload continues from
about 40%. (2) Drop is running after login without you doing anything.
**What happened:**

### 14. Speed: campus Wi-Fi vs hotspot (target: Drop ≥ 70% of the baseline)
1. On campus Wi-Fi: Drop → Diagnostics → **Speed test** with 250 MB. Note the route (direct or relayed).
2. Connect the Mac to the phone's hotspot and repeat.
3. Paste each result line (shown under the test) into `docs/benchmarks/<date>-phone.md`.

**Expected:** each result shows baseline MB/s, Drop MB/s and the percentage. PASS means ≥ 70%. When the
route is relayed and slow, the main screen shows the **slow route** banner during big batches.
**What happened (route, baseline, Drop, %):**

### 15. Android file dates (FR-13)
1. Drop → Diagnostics → **File date check** → pick an old photo from the Gallery.
2. Share the same photo to Drop and look at its date in Finder.

**Expected:** if `lastModified` matches the photo's real date, Finder shows that date. If it shows "just
now", Android is reporting the share time. Then Finder's date is the share time, but the EXIF "date taken"
inside the photo is untouched (Preview → Inspector), and that is the source of truth (README).
**What happened:**

### 16. Same file twice, and 200 photos
1. Share a photo that Drop already delivered.
2. In Gallery, select about 200 photos → Share → Drop.

**Expected:** (1) the photo shows **already on Mac**, and no second copy appears. (2) All 200 reach done or
already on Mac. The list shows each one's state. The Mac shows one batch notification.
**What happened:**

### 17. External drive (only if you use one)
1. Set `dest_root = "/Volumes/<Drive>/Drop"` in `~/Library/Application Support/Drop/config.toml`, then
   run `scripts/stop && scripts/start`. Share a file: it lands on the drive.
2. Eject the drive. Share a file.

**Expected:** (1) the file is on the drive. (2) The phone says the destination drive is not connected, and
the file goes to `~/Drop/<today>/` (or, with `missing_drive = "hold"`, it is held and moves to the drive
when you plug it back in). The Mac shows a notification.
**What happened:**

### 18. Pairing protection
1. Open the Drop address in Chrome on **another** device in your tailnet (or a private Chrome tab on the
   phone) without pairing, and try **Choose files**.

**Expected:** nothing uploads. The app asks to pair, and the Mac shows no new files.
**What happened:**

---

When done, commit this file (and any `docs/benchmarks/*-phone.md`) and tell the agent what failed.
