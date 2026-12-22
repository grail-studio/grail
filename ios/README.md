# Grail for iPhone

A native SwiftUI client for a Grail server. It works offline first: music
saved on the phone plays without any connection, and when the server is
reachable the app syncs the library, streams, and gets new music.

## What it does

- **Library on the phone.** Albums, tracks, artists and playlists are kept on
  the phone, so browsing and search work offline. Filters: all / saved / liked.
- **Save for offline.** A track, an album, a playlist or any list. Downloads run
  in the background and resume when the server is reachable again.
- **Player.** Background playback, lock screen and Control Center, AirPods,
  AirPlay, pauses for calls and when headphones disconnect. The queue and
  position are restored after a restart (paused: the app never starts sound
  on its own).
- **Discover.** The server's feed (new releases from your artists, your mix,
  artists to explore) and a search of the whole catalog. A track you don't
  have: tap for a 30-second preview, **Get** for the best copy on Soulseek,
  or swipe right to choose a copy yourself.
- **Artist and album pages**, with the albums you already have marked.
- **Lyrics**, synced and tappable, kept offline for saved tracks.
- **Radio** from the library, your likes, or only what is saved on the phone.
- **Speakers and browsers.** Send the music to a speaker or a browser and use
  the phone as the remote.
- **Plays** are recorded offline too and sent to the server later.
- **Add music** (Settings): music files or whole folders from Files on the
  phone go to the server, which identifies, tags and files them.
- **Admins** can delete tracks and albums from the server.

## Installing without a Mac

Each release has a ready `Grail.ipa`, built by GitHub Actions
([.github/workflows/ios.yml](../.github/workflows/ios.yml)). It is unsigned:
[SideStore](https://sidestore.io) signs it on the phone with your own Apple
ID, a free one works. You need an iPhone with iOS 17 or newer, and a computer
(Windows, macOS or Linux) once, to put SideStore on the phone.

### 1. SideStore (once)

The short version of <https://docs.sidestore.io/docs/installation/install>.
SideStore needs an on-device VPN to install and refresh apps. Its docs still
name LocalDevVPN, but that app was taken off the App Store in December 2026;
SideStore's developers now point to **WireGuard** instead (step 5). If
something differs from these steps, follow SideStore's docs and its Discord.

1. On the iPhone, install **WireGuard** from the App Store
   (<https://apps.apple.com/app/wireguard/id1441195209>).
2. On the computer, install **iloader**
   (<https://iloader.app>; on Windows also iTunes, on Linux usbmuxd).
3. Connect the iPhone by cable and trust the computer. In iloader sign in with
   your Apple ID, choose the phone and **Install SideStore (Nightly)**. The
   stable 0.6.x can't read the phone's UDID ("SideStore could not determine
   this device's UDID"); its developers point to Nightly.
4. On the iPhone: **Settings → General → VPN & Device Management** → your
   Apple ID → **Trust** (on iOS 18: **Allow & Restart**), then
   **Settings → Privacy & Security → Developer Mode** → on. The phone restarts.
5. Pairing file: in iloader **Manage Pairing File** → **Place** next to
   SideStore. Then in SideStore → **Settings → Pairing File**, touch and hold
   **Remote Pairing File** → **Set as Preferred**, and reopen SideStore.
   (Preferred Protocol showing *None* means SideStore uses neither file.)
6. Connect SideStore to WireGuard:
   - SideStore → **Settings → User Customizations → Export WireGuard Config**;
     import the file in WireGuard and turn the tunnel on.
   - SideStore → **Settings → User Customizations → EMProxy (WireGuard)
     Server** → on. Close and reopen SideStore, then **Settings → Developer
     Options → Start EMProxy**.
7. Sign in to SideStore with the same Apple ID. In **My Apps**, tap the
   **7 DAYS** button next to SideStore once.

The WireGuard tunnel has to be on whenever SideStore installs, updates or
refreshes apps. (Got LocalDevVPN before it was removed? It still works:
App Store → your purchases.)

#### If signing in fails

SideStore signs in through an *anisette* server, and Apple has been changing
what it accepts. What worked in December 2026:

- **-1001 (timed out) / "Could not reach servers"**: the server list or the
  server is unreachable from your network (some ISPs block shared Cloudflare
  addresses, e.g. during football in Spain). In **Settings → Anisette
  Servers**, set the catalog (**Edit**) to
  `https://raw.githubusercontent.com/SideStore/anisette-servers/main/servers.json`,
  pick **SideStore (New)** and turn **Enable Auto Rotation** off.
  **User Customizations → On-Device Anisette** stays off.
- **503 from Apple**: **Settings → User Customizations → Anisette Client
  Configuration** → **Remote Server Sync → Fetch → Save as Overrides**; set
  **Client Info** to

  ```
  <MacBookPro13,3> <Mac OS X;26.6;25F84> <com.apple.AuthKit/1 (com.apple.akd/1.0)>
  ```

  → **Save Overrides**; then **Reset adi.pb** with *Keep header
  customizations* checked, and reopen SideStore.
- **"No valid pairing file"** after signing in: step 5 again, the tunnel on,
  then **Retry**.

The longer guide, with more cases:
<https://github.com/SideStore/SideStore/issues/1790>.

### 2. Grail

1. With the tunnel on: SideStore → **Sources** tab → **+**, add

   ```
   https://github.com/grail-studio/grail/releases/latest/download/apps.json
   ```

   (a fork: its own address instead), open it and tap **FREE** next to Grail.
   New releases then show up in SideStore as updates.
2. Asked about the app's extension (the lock-screen card): **Keep App
   Extensions (Register App ID for Each Extension)**.
3. Open Grail, enter your server's address and sign in (see
   [First start](#first-start)).

Install from the source, not with **+** under **My Apps** and a link to the
`.ipa`: SideStore Nightly then takes the bundle ID from the file name and the
install fails ("bundle ID does not match", "Failed to set app extension
placeholders"). A downloaded `Grail.ipa` picked from Files with that **+**
works.

If it fails:

- **Archive appears to be corrupt**: the download broke off on the way; tap
  **FREE** again.
- **No wifi interface satisfied / Please connect to Wi-Fi**: SideStore installs
  and updates only with Wi-Fi turned on and connected, also with the tunnel
  on. Mobile data alone won't do; another phone's hotspot counts as Wi-Fi.
- **MinimuxerError 35**: the tunnel stalled. Turn the WireGuard tunnel off and
  on, **Start EMProxy**, try again; if it stays, restart the iPhone.

### Keeping it working

- A free Apple ID signs apps for **7 days**. SideStore refreshes them in the
  background when the WireGuard tunnel is on; open SideStore now and then (or
  tap the days counter) to make sure. An expired app just won't open until
  it is refreshed; nothing on it is lost.
- A free Apple ID allows **3 apps at a time** (SideStore is one of them) and
  10 new app IDs a week. Grail and its lock-screen card take two of those IDs.
- After updating or resetting the iPhone, SideStore may need a new pairing
  file: <https://docs.sidestore.io/docs/advanced/pairing-file>.
- A paid Apple Developer account removes the limits (a year instead of 7
  days).

For maintainers: pushing a tag like `v1.2.0` makes a release with the app;
every push to `main` that changes `ios/` makes a test build, downloadable from
the workflow run for 30 days.

## Building

You need a Mac with a recent Xcode (from the App Store, not only the Command
Line Tools) and [XcodeGen](https://github.com/yonaskolb/XcodeGen):

```sh
brew install xcodegen
cd ios
cp Config/Local.xcconfig.example Config/Local.xcconfig
```

Edit `Config/Local.xcconfig` once:

- `DEVELOPMENT_TEAM`: your team ID. Add your Apple ID in Xcode → **Settings →
  Accounts**; the ID (10 characters) is shown next to the team. A free Apple ID
  ("Personal Team") works.
- `GRAIL_BUNDLE_ID`: an identifier of your own, e.g.
  `app.grail.player.yourname`. Apple keeps each one for the first account that
  uses it.

Then:

```sh
xcodegen generate          # creates Grail.xcodeproj (not committed)
open Grail.xcodeproj
```

Run `xcodegen generate` again after pulling changes that add or remove files.
Your settings stay in `Local.xcconfig`, which is not committed.

If Xcode can't find `xcodebuild` or says the active developer directory is the
Command Line Tools:

```sh
sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
sudo xcodebuild -license accept
```

### Releases built on your own Mac

GitHub's Macs are shared and sometimes keep a build waiting for long. If you
have a Mac that is often on, the release build can run on it (no queue, no
minutes used) and falls back to GitHub's Macs when yours is off. On the Mac,
with Xcode and XcodeGen installed as above:

1. On GitHub: the repository's **Settings → Actions → Runners → New
   self-hosted runner → macOS**. Run the commands it shows in a new folder
   (e.g. `~/actions-runner`); when `./config.sh` asks for labels, type
   `grail-mac`.
2. Keep it running, also after a restart:
   ```sh
   cd ~/actions-runner && ./svc.sh install && ./svc.sh start
   ```
3. A token for the check "is the Mac on?": **GitHub → Settings → Developer
   settings → Fine-grained tokens → Generate**, owner the organization,
   only this repository, permission **Administration: Read-only**. Save it in
   the repository's **Settings → Secrets and variables → Actions** as
   `RUNNER_CHECK_TOKEN`.

Pull requests never build on your Mac (their code could be anyone's); in
**Settings → Actions → General** keep "Require approval for all outside
collaborators" on as well.

## Installing without the App Store

**From Xcode.** Connect the iPhone by cable, choose it at the top of the Xcode
window and press Run. The first time, turn on **Settings → Privacy & Security
→ Developer Mode** on the phone and trust your Apple ID in **Settings →
General → VPN & Device Management**. A free Apple ID signs apps for 7 days;
run it from Xcode again after that.

**SideStore** re-signs the app on the phone, without the Mac: set it up once
following <https://docs.sidestore.io>, then build an unsigned `.ipa`:

```sh
./build-ipa.sh             # → build/Grail.ipa
```

Send `Grail.ipa` to the phone (AirDrop, Files) and add it in SideStore with **+**.

A paid Apple Developer account removes the 7-day limit (TestFlight or Ad Hoc).

## First start

1. **Server:** the address you open Grail at in a browser, e.g.
   `https://music.example.com` or `http://192.168.1.20:8080`.
2. **Sign in** with your Grail account.
3. The library syncs on its own. Save what you want to have offline.

The server must be reachable from the phone. At home that is your Wi-Fi;
away from home, a VPN into your network (WireGuard, Tailscale) or a public
address with HTTPS. A server behind HTTPS with a certificate from your own CA
works once that CA is trusted on the phone (**Settings → General → About →
Certificate Trust Settings**). Don't put another service's login page
(Authelia, Authentik) in front of Grail: the app would get that page instead
of the API.

## Layout

```
Grail/App      entry point, app model, background downloads
Grail/Core     models, API client, connectivity, library, playlists, lyrics, downloads, covers, play journal
Grail/Player   the player (AVPlayer, lock screen, interruptions, speakers, radio)
Grail/UI       SwiftUI screens
GrailCard      the speaker's card on the lock screen (Live Activity)
Shared         what the app and the card both need
```
