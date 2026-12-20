# Grail for Android

The Android app: your library on the phone (works offline with what you
saved), Discover and Get, playlists, a player with the cassette, speakers,
Settings → Add music, and updates from this repository's GitHub Releases.

Android 8 or newer.

## Installing

Download `Grail.apk` from the latest release
(`https://github.com/grail-studio/grail/releases/latest`) on the phone and
open it. Android asks once to allow installing from your browser. After that
the app tells you when a new version is out and installs it itself.

On first start, type your server's address (as you open it in a browser) and
sign in with your Grail account.

## Building

GitHub Actions builds it (`.github/workflows/android.yml`): every push to
`main` that touches `android/` gives a test build in the run's artifacts, and a
`v*` tag attaches the signed `Grail.apk` to the release.

Locally: Android Studio, open the `android/` folder, Run.

### The signing key (maintainers, once)

Android installs an update only when it is signed with the same key as the
installed app, so make one key and keep it:

```sh
keytool -genkeypair -v -keystore grail-release.jks -alias grail \
  -keyalg RSA -keysize 4096 -validity 10000
base64 -w0 grail-release.jks   # → the GRAIL_KEYSTORE_BASE64 secret
```

In the repository: Settings → Secrets and variables → Actions → New secret:
`GRAIL_KEYSTORE_BASE64`, `GRAIL_KEYSTORE_PASSWORD`, `GRAIL_KEY_ALIAS` (`grail`)
and `GRAIL_KEY_PASSWORD` (if it differs). Store `grail-release.jks` and its
password somewhere safe outside the repository: lose it and everyone has to
uninstall and reinstall the app.
