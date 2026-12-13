# First-time setup

About 20 minutes. You need the Mac, the phone, and a Tailscale account (free). Do the steps in order.
Commands are run in Terminal on the Mac, from the `drop` folder.

## 1. Tailscale on both devices
1. **Mac:** install Tailscale from <https://tailscale.com/download/mac> (or the Mac App Store). Open it, click
   **Log in**, and sign in (Google/GitHub/Microsoft/email).
2. **Phone:** install **Tailscale** from the Play Store, open it, and sign in with **the same account**.
   Switch it on, and allow the VPN connection when Android asks.
3. Check: in the Tailscale app on either device, both the Mac and the phone are listed as connected.

## 2. Enable MagicDNS and HTTPS for your tailnet (admin console)
The phone app needs HTTPS to install, and Tailscale provides a real certificate for your Mac's private name.
1. Open <https://login.tailscale.com/admin/dns> in a browser.
2. Under **MagicDNS**, click **Enable MagicDNS** (skip if already on).
3. Under **HTTPS Certificates**, click **Enable HTTPS** and confirm.
4. Note your tailnet name shown on that page (like `tail1234.ts.net`). Your Mac's address will be
   `https://<mac-name>.tail1234.ts.net`.

Drop is only ever published *inside* your tailnet (`tailscale serve`). Never turn on **Funnel** for it;
the Drop app's **Run Checks…** fails loudly if Funnel is on.

## 3. Install Drop on the Mac
Drop on the Mac is one app, **Drop.app**, with everything inside (its own Python, the server, the phone app).
- **You have a Drop.app** (e.g. copied from your other Mac): move it into **Applications**, open it and click
  **Set Up Drop**. If macOS says it can't check the app: System Settings → Privacy & Security →
  **Open Anyway** (once).
- **Build it from the repository** (needs uv and Apple's free Command Line Tools, no Xcode):
  ```sh
  xcode-select --install                              # skip if already installed
  curl -LsSf https://astral.sh/uv/install.sh | sh     # skip if `uv --version` works; then reopen Terminal
  scripts/install
  ```
  It builds Drop.app into `~/Applications` and sets it up, exactly like **Set Up Drop**.

Set up adds a login item (`~/Library/LaunchAgents/com.drop.server.plist`), so Drop starts at every login and
restarts itself if it crashes, and publishes Drop in your tailnet with `tailscale serve`. macOS may show a
"Background item added" notice, and on the first run it may ask to allow Tailscale to configure serve. Allow
it.

Then, in the Drop app, click **Run Checks…**. Every line should show ✔, and each ✘ comes with the exact fix.
Typical fixes: Tailscale not connected (open the Tailscale app), HTTPS certificates not enabled (step 2),
serve missing (click **Set Up Drop** again).

Received files go to `~/Drop/YYYY-MM-DD/`. To use another folder or an external drive, see README →
"Settings".

## 4. Install Drop on the phone
1. On the phone, open **Chrome** (not Samsung Internet) and go to `https://<mac-name>.<tailnet>.ts.net/`
   (the Drop app shows the exact address).
2. Tap the ⋮ menu → **Install app** (or **Add to Home screen** → **Install**).
3. Open **Drop** from the home screen once.

## 5. Pair the phone (once)
1. In the Drop app on the Mac, click **Pair a Phone…**. It shows a 6-digit code and a QR code (valid 10
   minutes, one use).
2. On the phone, either scan the QR code with the camera (it opens Drop and pairs automatically), or type
   the code into the **Pair with your Mac** box in Drop.
3. The status pill at the top of Drop turns green: "Mac connected · direct" (or "relayed").

To remove all paired phones later: **Remove Phones…** in the Drop app.

## 6. Send a test file
1. In Gallery, pick a photo → **Share** → **Drop**. (If Drop isn't in the share sheet, tap **More**; you can
   pin it.)
2. The photo shows **done · safe on Mac**, and a Mac notification appears. In the **Drop** app on the Mac,
   click **Allow** when macOS asks about notifications; until then they come
   from **Script Editor**, which macOS may also ask about (see OWNER_CHECKLIST step 0).
3. Find it in `~/Drop/<today>/`.

## 7. Run the owner checklist
Work through `OWNER_CHECKLIST.md`. It covers the device tests only you can do (share menu, screen lock,
networks, speed). Note what happened in the file.

## Updating Drop later
Drop needs no updates to keep working. To install a newer version of the code:
```sh
git pull
scripts/install     # rebuilds and replaces Drop.app; pairing, history and settings are kept
```
The phone picks up the new app version the next time Drop is opened twice (the service worker updates in the
background).

## Removing Drop
In the Drop app: **Drop → Uninstall Drop…**. It stops Drop, removes the login item and the tailscale serve
mapping, and moves Drop.app to the Trash. Tick "Also delete pairing, history, settings and logs" to remove
Drop's state too. Received files are never touched. (`scripts/uninstall [--purge]` does the same.)
