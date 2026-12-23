<p align="center"><img src="docs/banner.png" alt="Grail: your self-hosted music, on your phone and speakers"></p>

A self-hosted music server: find music and download it in good quality from
Soulseek, keep a tidy library, and listen in the browser, on your iPhone or
Android phone, or on speakers around the house.

- **Discover:** new releases from your artists, a mix of what fits your taste,
  artists like the ones you play, artist pages, a search of the whole catalog
  with 30-second previews (Deezer, with similar artists from ListenBrainz).
- **Get:** one tap downloads the best copy found on Soulseek (lossless when
  there is one), or pick a copy yourself. YouTube as a fallback, only when
  you choose it.
- **Library:** files are tagged (MusicBrainz, AcoustID), get cover art and
  lyrics, and are filed as `Artist/Year - Album/NN - Title`.
- **Listen:** web player with queue, radio, synced lyrics;
  [iPhone](ios/README.md) and [Android](android/README.md) apps that work
  offline; speakers that several people can play to: network (UPnP/DLNA) and
  Bluetooth speakers, or the server's own sound card, found and added from
  the admin page.
- **Similar tracks:** heard, not guessed: each track's sound and mood are
  analysed once on the server, so a list or the radio keeps the mood.
- **Moods:** playlists from your own library by how it sounds (calm, happy,
  sad, energy, party, dark), and *Your mood*: more like what you played these
  days. Play them or keep them as playlists.
- **People:** accounts with their own likes, playlists and history.
- **Languages:** English and Ukrainian, as the phone or browser is set or
  picked in Settings (web: the account menu). See [Languages](#languages).

Made in Ukraine <img src="docs/ua.svg" width="21" height="14" alt="Ukraine" align="absmiddle"> by Grail Studio.

### Why "Grail"?

Record collectors call the release they hunt for longest, the rare pressing or
the one perfect copy, their *grail*. Grail is built around that hunt: it
searches Soulseek for the best copy of a record, lossless when there is one,
and adds it to a library that is yours and lives on your own machine. Every
album you keep is a small grail you found.

## Install

You need a Linux machine (a Raspberry Pi 4/5 is enough) with Docker. No
Docker yet? On Raspberry Pi OS, Debian or Ubuntu:

```sh
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER      # then log out and back in
```

Then one command installs Grail into a new `grail` folder:

```sh
curl -fsSL https://raw.githubusercontent.com/grail-studio/grail/main/install.sh | sh
```

It asks where your music folder is (default `./music`), downloads the
ready-made image (for PCs and for 64-bit Raspberry Pi OS; built by GitHub
Actions with every release), starts Grail and prints its address. Nothing is
built on your machine.

To update later: **Settings → Updates → Update now**, in the web or in the
apps (or let it update by itself at night). See [Updating](#updating).

### Other ways

**By hand**, the same two files the script fetches:

```sh
mkdir grail && cd grail
curl -fsSLO https://raw.githubusercontent.com/grail-studio/grail/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/grail-studio/grail/main/.env.example -o .env
sed -i 's|^GRAIL_IMAGE=.*|GRAIL_IMAGE=ghcr.io/grail-studio/grail:latest|' .env
sed -i "s|^GRAIL_UPDATE_TOKEN=.*|GRAIL_UPDATE_TOKEN=$(openssl rand -hex 24)|" .env
nano .env                  # optional: MUSIC_DIR (your music folder), TZ
docker compose pull
docker compose up -d
```

**From the source**, to change the code or build the image yourself:

```sh
git clone https://github.com/grail-studio/grail.git
cd grail
./install.sh               # uses the ready-made image when there is one
```

With `GRAIL_IMAGE` empty in `.env`, Grail is built on your machine
(`docker compose up -d --build`; 10–20 minutes on a Raspberry Pi).

## First start

Open `http://<this machine>:8080`:

1. **Create the admin account.** That account can add other people later.
2. **Soulseek.** No account? Press **Create an account for me**: Grail makes
   up a name and a strong password, creates the account (Soulseek has no
   sign-up form: the first login with a free name creates it), logs slskd in
   and shows the login once so you can note it. Or enter the account you
   have. Either way it is kept in Settings, where a new one can be made too.

   **Downloading from Soulseek needs this login.** Skipped it? Grail still
   plays and organises your music, but finds nothing on Soulseek; the only
   source left is YouTube, track by track, in lower quality. Log in any time
   in Settings → Soulseek.
3. **YouTube** as a fallback source, on or off.
4. **Optional extras:** more countries whose artists to hide (Russian ones
   always are). It can wait.

Music already in your music folder is added on the first start, as it is
(nothing is moved or renamed).

## Adding your own music files

- **In the browser:** **Add music** (in the menu, or Library → Add music).
  Drop files or whole folders, or choose them. Any signed-in person can.
- **Into the inbox folder:** copy files into `inbox/` next to
  `docker-compose.yml` (`INBOX_DIR` in `.env`), over the network share, `scp`,
  a USB stick, however you like. Grail picks each file up once it has stopped
  changing.

Either way, each track is handled like a download: identified (by its tags,
and by its sound with an [AcoustID key](https://acoustid.org/login) when the
tags are thin), tagged, given its cover, checked for a lossy source, and filed
as `Artist/Year - Album/NN - Title` in your music folder. Opus, Ogg, APE and
WavPack become FLAC (the iPhone can't play those). What can't be added is
moved to `inbox/_Not added/` (already in the library, a blocked artist, or
unreadable), never deleted. **Add music** shows what happened to each file.

Files copied **straight into the music folder** are added as they are, without
being renamed: press **Settings → Library → Scan music folder**.

## Settings

Everything you entered lives in **`data/settings.yml`**. Change it in the web
UI (your name, top right → **Settings**), in the iPhone or Android app
(**Settings → Server admin**, for admins), or edit the file by hand (it
belongs to root, as it holds passwords: `sudo nano data/settings.yml`). A
hand edit applies at once, no restart needed.

| Setting | What for |
|---|---|
| `soulseek_username`, `soulseek_password` | the Soulseek account (set through the UI, which also logs slskd in) |
| `youtube_enabled`, `youtube_audio` | YouTube as a fallback source; `m4a` or `opus` |
| `acoustid_api_key` | identifying untagged files by their sound ([free key](https://acoustid.org/login)) |
| `theaudiodb_api_key` | artist biographies (works without one) |
| `musicbrainz_contact` | an email or URL MusicBrainz may contact you at (optional) |
| `blocked_countries`, `blocked_message` | Russian artists are always hidden (built in); add more countries (two-letter codes) here, and the message shown on a hidden artist's page |

Each setting can also come from an environment variable in
`docker-compose.yml` (e.g. `ACOUSTID_API_KEY`); one set there wins over the file
and is shown as locked in the UI.

`.env` holds only what Docker needs before Grail starts:

| | Default | |
|---|---|---|
| `MUSIC_DIR` | `./music` | your music folder |
| `DATA_DIR` | `./data` | database, settings, caches |
| `INBOX_DIR` | `./inbox` | music to add: identified, tagged and filed into `MUSIC_DIR` |
| `GRAIL_PORT` | `8080` | the web UI |
| `GRAIL_MEMORY` | about 40% of the machine's memory | the most memory Grail may take (`1536m`, `3g`). Past it only Grail restarts, not the whole machine; with more allowed it does more at once. After a change: `docker compose up -d` |
| `SOULSEEK_PORT` | `50300` | Soulseek peers connect here; **forward it on your router (TCP)** for many more search results |
| `TZ` | `UTC` | time zone |

## The iPhone app

No Mac needed: each release has a ready `Grail.ipa` that
[SideStore](https://sidestore.io) installs and signs with your own Apple ID
(add the release's `apps.json` as a source and updates come by themselves).
With a Mac you can build it yourself in Xcode. Both are in
[ios/README.md](ios/README.md).

## The Android app

Each release has a ready `Grail.apk`: open
`https://github.com/grail-studio/grail/releases/latest` on the phone, download
it and open it (Android asks once to allow installs from your browser). The app
then tells you about new versions and installs them itself. Android 8 or newer.
Building it yourself and the signing key: [android/README.md](android/README.md).

## Speakers

Nothing to run: as an admin, open **Users & speakers → Search for speakers**
(in the apps: Settings → Server admin → Speakers) and tap **Add**. It finds:

- **Speakers on your network** that support UPnP/DLNA: many network speakers,
  amplifiers and streamers. They have to be on and in the same network. AirPlay
  or Chromecast alone isn't enough.
- **This machine's own sound outputs**: a USB DAC, the headphone jack, HDMI.

- **Bluetooth speakers** near this machine, if it has Bluetooth. Allow it once,
  then put the speaker in pairing mode and search:

  ```sh
  sudo install -m 644 server/docker/bluealsa.conf /etc/dbus-1/system.d/
  sudo systemctl reload dbus
  docker compose up -d --force-recreate speaker
  ```

Installed before speakers ran by themselves (Grail 0.1.11)? Run the installer
once more in Grail's folder: it brings `docker-compose.yml` up to date and keeps
your settings and music.

With a firewall on the Grail machine, let your home network in (example for
`ufw` and a 192.168.1.x network):

```sh
sudo ufw allow from 192.168.1.0/24 to any port 8770 proto tcp   # speakers fetch the music
sudo ufw allow from 192.168.1.0/24 to any port 8771 proto udp   # speakers answer the search
```

**A speaker plugged into another Linux computer:** with Python 3, `mpv` and
`aiohttp` installed there and a copy of this repository:

```sh
sudo apt install mpv python3-aiohttp      # Debian / Raspberry Pi OS
python3 -m player.cast_client --server http://<grail machine>:8080 --name "Kitchen"
```

It shows a 4-digit code and appears in Grail's device list (speaker icon) as a
new speaker; an admin adds it there.

Who may play to each speaker is set in **Users & speakers**.

## Languages

The web, both apps and the server's own messages share one set of words:
[`server/locales`](server/locales). Each language is one file, with the
English text as the key and the translation as the value; a text that
changes with a number (1 трек, 2 треки, 5 треків) has its forms
`one`, `few`, `many` (`other` in English). To add a language, copy
`uk.json` to `<code>.json`, translate the values and add a line to
`languages.json`. `python server/i18n_keys.py <code>` lists what is still
missing, and the tests fail while something is.

## Reaching it from outside your home

Grail has its own accounts but is meant for your own network. To listen away
from home, connect to your network with a VPN (WireGuard, Tailscale), or put
Grail behind a reverse proxy with HTTPS (Caddy, Traefik, nginx) pointing at
port 8080. Server-Sent Events are used for live updates, so the proxy must not
buffer responses (Caddy and Traefik don't by default; for nginx set
`proxy_buffering off`).

## Updating

**Settings → Updates** (in the web, or Settings → Server admin → Updates in the
apps) shows the version the server runs and the newest release:

- **Update now**: the server downloads the new version and restarts. Music
  stops for a minute or two; the page reloads by itself.
- **Update by itself**: a new release is installed at night, between 4 and 5.
  Off by default.

This is done by a small helper next to Grail in `docker-compose.yml`
(`updater`, [Watchtower](https://github.com/nicholas-fedor/watchtower)). It
updates only Grail's own containers, has no port open outside, and answers
only Grail, with the key `install.sh` put in `.env` (`GRAIL_UPDATE_TOKEN`).

**Installed before the Update key existed?** Run the installer once more in the
grail folder. It brings `docker-compose.yml` up to date (the old one is kept as
`docker-compose.yml.old`), adds the key and restarts; `.env`, your music and
`data/` stay as they are:

```sh
cd grail && curl -fsSL https://raw.githubusercontent.com/grail-studio/grail/main/install.sh | sh
```

**By hand**, any time:

```sh
docker compose pull && docker compose up -d     # in the grail folder
```

From a git clone (built here): `git pull && ./install.sh`.

Your music, `data/` and the Soulseek login survive updates. `:latest` is the
newest release; `:edge` follows `main`, for trying what isn't released yet.

## If GitHub is out of reach

Grail has a copy on Codeberg: <https://codeberg.org/grail-studio/grail>.
Every push and release (with the apps) is copied there automatically, and
Grail itself checks both places for updates, so the server's **Update** key and
the Android app keep working when GitHub doesn't answer.

The ready-made server image lives on GitHub only (it is too big for
Codeberg's free space). Without GitHub, install from Codeberg's copy of the
code and the installer builds Grail on your machine (10–20 minutes on a
Raspberry Pi):

```
git clone https://codeberg.org/grail-studio/grail && cd grail && ./install.sh
```

SideStore: add the source
`https://codeberg.org/grail-studio/grail/raw/branch/sidestore/apps.json`
(the same app, from Codeberg's copies).

## Publishing your fork's image

Pushing to `main` (or a tag `v1.2.3`) makes GitHub Actions build the image for
amd64 and arm64 and publish it as `ghcr.io/<you>/<repo>`. GitHub makes a new
package private: once, under your profile (or organization) → Packages → the package → Package
settings, set its visibility to Public, so `install.sh` can download it.

## Troubleshooting

- **Logs:** `docker compose logs -f grail` and `docker compose logs -f slskd`.
- **Soulseek won't connect:** "wrong password" means the name belongs to
  someone else, or the password differs; pick another name. One Soulseek
  account can be logged in at one place at a time: using the same account in
  another client logs Grail out.
- **Searches find little:** forward `SOULSEEK_PORT` (TCP) on your router to
  this machine.
- **Forgot the admin password:**
  `docker compose exec grail python -c "import accounts; accounts.set_password(1, 'new-password')"`.

## Layout

| | |
|---|---|
| `server/` | the server (the Docker image is built from this folder) |
| `server/web/` | Flask app: routes, templates, static files |
| `server/settings.py` | the settings above (`data/settings.yml`) |
| `server/player/` | playback state, speakers, the speaker client |
| `server/search/` | catalog (Deezer), Soulseek and YouTube search, MusicBrainz, recommendations |
| `server/downloader/` | downloads through slskd and yt-dlp, the Soulseek login |
| `server/metadata/` | tagging and filing |
| `server/lyrics/` | lyrics from files, Soulseek and LRCLIB |
| `server/tests/` | tests |
| `ios/` | the iPhone app |
| `android/` | the Android app |
| `docs/player-protocol.md` | how players, speakers and the server talk |

## License

Grail is free software under the [GNU Affero General Public License v3.0](LICENSE):
you may use, change and share it. If you run a changed version as a service
for other people, you must offer them its source code too.

The Pangolin font in the apps is under the SIL Open Font License
([ios/Grail/Fonts](ios/Grail/Fonts), [android/OFL-Pangolin.txt](android/OFL-Pangolin.txt)).

"Similar tracks" and the radio listen to each track with
[Essentia](https://essentia.upf.edu/models.html)'s Discogs-EffNet models
(Music Technology Group, Universitat Pompeu Fabra). They are not part of
Grail: each server fetches them on first start into its data folder. They are
under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/),
free for personal use but not for commercial use. To run without them, set
`SOUND_ANALYSIS=0`; similar tracks then go by artists and genres only.

---

<p align="center">Made in Ukraine <img src="docs/ua.svg" width="21" height="14" alt="Ukraine" align="absmiddle"> · <a href="mailto:grailstudio.dev@gmail.com">grailstudio.dev@gmail.com</a> · <a href="https://buymeacoffee.com/grailstudio">Buy me a coffee</a></p>
