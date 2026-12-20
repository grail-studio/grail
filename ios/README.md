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
- **Admins** can delete tracks and albums from the server.

## Installing without a Mac

Each release has a ready `Grail.ipa`, built by GitHub Actions
([.github/workflows/ios.yml](../.github/workflows/ios.yml)). It is unsigned:
[SideStore](https://sidestore.io) (or [AltStore](https://altstore.io)) signs it
on the phone with your own Apple ID, a free one works.

1. Set up SideStore once, following <https://docs.sidestore.io>.
2. In SideStore → **Sources** → **+**, add
   `https://github.com/grail-studio/grail/releases/latest/download/apps.json`
   (a fork: its own address instead), and install Grail from it.
   New releases then show up as updates.

   Or download `Grail.ipa` from the latest release and open it in SideStore
   with **+** under **My Apps**.

With a free Apple ID SideStore refreshes the signature every 7 days on its
own; open SideStore now and then so it can.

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
