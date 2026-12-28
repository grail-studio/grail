from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import settings

APP_NAME = "grail"
PROJECT_URL = "https://github.com/grail-studio/grail"

# ── Directories ───────────────────────────────────────────────────────────────

BASE_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("MUSIC_MANAGER_DATA", BASE_DIR / "data"))
DOWNLOAD_DIR = Path(os.environ.get("MUSIC_DOWNLOAD_DIR", Path.home() / "Music" / "Downloads"))
MUSIC_LIBRARY_DIR = Path(os.environ.get("MUSIC_LIBRARY_DIR", Path.home() / "Music" / "Library"))
DB_PATH = DATA_DIR / "music_manager.db"


def _secret(key: str, fallback_env: str | None = None) -> str:
    """A secret from the environment (`key` is kept for the call sites' sake)."""
    return os.environ.get(fallback_env, "") if fallback_env else ""


# ── slskd / Soulseek ─────────────────────────────────────────────────────────

@dataclass
class SlskdConfig:
    url: str = field(default_factory=lambda: os.environ.get("SLSKD_URL", "http://localhost:5030"))
    api_prefix: str = "/api/v0"

    @property
    def api_key(self) -> str:
        return _secret("slskd_api_key", "SLSKD_API_KEY")

    def endpoint(self, path: str) -> str:
        return f"{self.api_prefix}{path}"


# ── MusicBrainz ───────────────────────────────────────────────────────────────

@dataclass
class MusicBrainzConfig:
    app_name: str = APP_NAME
    app_version: str = "1.0.0"
    base_url: str = "https://musicbrainz.org/ws/2/"
    cover_art_url: str = "https://coverartarchive.org"
    rate_limit_interval: float = 1.0  # seconds between requests

    @property
    def contact(self) -> str:
        # MusicBrainz asks every client for a contact (an email or URL). The
        # project's page unless the owner gives their own.
        return settings.get("musicbrainz_contact") or PROJECT_URL


# ── ListenBrainz ──────────────────────────────────────────────────────────────

@dataclass
class ListenBrainzConfig:
    # Public read endpoints (similar-artists included) need no auth at all.
    labs_url: str = "https://labs.api.listenbrainz.org"


# ── TheAudioDB ────────────────────────────────────────────────────────────────

@dataclass
class TheAudioDBConfig:
    base_url: str = "https://www.theaudiodb.com/api/v1/json"

    @property
    def api_key(self) -> str:
        # The shared free key ("123"; the old "2" answers 404) unless one is set.
        return settings.get("theaudiodb_api_key") or "123"


# ── Soulseek sharing ─────────────────────────────────────────────────────────

@dataclass
class SharingConfig:
    """What this account exposes to the Soulseek network. Deliberately a
    dedicated directory holding hardlinks to explicitly-chosen tracks (see
    sharing.py) rather than the music library itself — nothing is shared
    unless it was put there on purpose, and clearing the directory is a
    complete kill switch."""
    shared_dir: Path = field(default_factory=lambda: Path(os.environ.get("MUSIC_SHARED_DIR", "/shared")))
    playlist_name: str = "Shared"


# ── yt-dlp ────────────────────────────────────────────────────────────────────

@dataclass
class YtdlpConfig:
    format_preference: list[str] = field(default_factory=lambda: ["bestaudio/best"])
    output_template: str = "%(artist)s - %(title)s.%(ext)s"
    prefer_flac: bool = False   # lossy -> FLAC is an upconvert, not better quality; off on purpose
    # Which native YouTube audio stream to keep, untouched (no re-encode):
    #   "m4a"  AAC ~128 kbps — plays everywhere, including iPhone Safari
    #   "opus" Opus ~146 kbps — a little better per bit, but not every Safari plays it
    max_filesize: str = "500m"
    cookies_from_browser: str | None = None  # e.g. "chrome"
    youtube_watch_url: str = "https://www.youtube.com/watch?v="
    youtube_music_search_url: str = "https://music.youtube.com/search?q="
    ytdlp_search_prefix: str = "ytsearch"

    @property
    def audio(self) -> str:
        return (settings.get("youtube_audio") or "m4a").lower()

    @property
    def enabled(self) -> bool:
        return settings.get_bool("youtube_enabled")


# ── Bandcamp ─────────────────────────────────────────────────────────────────

@dataclass
class BandcampConfig:
    search_url: str = "https://bandcamp.com/search"
    base_url: str = "https://bandcamp.com"


# ── AcoustID ─────────────────────────────────────────────────────────────────

# Grail's own application key (acoustid.org → My applications). Application
# keys identify the program, not the person, and are public by design (Picard
# ships its own the same way), so every install can recognise files by sound
# without signing up. An owner's own key in Settings takes its place.
ACOUSTID_APP_KEY = "bqVwHid9J3"


@dataclass
class AcoustIDConfig:
    @property
    def api_key(self) -> str:
        return settings.get("acoustid_api_key") or ACOUSTID_APP_KEY


# ── Beets ─────────────────────────────────────────────────────────────────────

@dataclass
class BeetsConfig:
    config_path: Path = field(
        default_factory=lambda: Path(os.environ.get("BEETS_CONFIG", Path.home() / ".config" / "beets" / "config.yaml"))
    )
    db_path: Path = field(default_factory=lambda: DATA_DIR / "beets_library.db")


# ── Quality thresholds ────────────────────────────────────────────────────────

@dataclass
class QualityConfig:
    # Minimum sample rate (Hz) and bit depth to qualify as hi-res FLAC
    hires_min_sample_rate: int = 96_000
    hires_min_bit_depth: int = 24
    # Minimum bitrate (kbps) to qualify as "good" MP3
    mp3_good_min_kbps: int = 256


# ── Search ────────────────────────────────────────────────────────────────────

@dataclass
class SearchConfig:
    # Ordered source priority (index 0 = highest priority)
    source_priority: list[str] = field(default_factory=lambda: ["soulseek", "bandcamp", "youtube"])
    max_results_per_source: int = 500
    search_timeout_seconds: float = 80.0
    soulseek_search_timeout_seconds: float = 30.0


# ── Download ──────────────────────────────────────────────────────────────────

@dataclass
class DownloadConfig:
    max_concurrent_downloads: int = 3
    retry_attempts: int = 3
    retry_delay_seconds: float = 5.0
    # If a transfer that has actually started makes no byte progress for this long,
    # treat it as stalled and abort it.
    stalled_transfer_timeout_seconds: float = 180.0
    # A transfer still sitting in "Queued, Remotely" (peer hasn't started sending yet)
    # gets a much longer grace period than an in-progress stall — a peer's own upload
    # queue commonly takes several minutes to reach us and that's normal Soulseek
    # behavior, not a stuck transfer. Found cancelling album downloads track-by-track
    # right as the peer was about to start sending, because the old single 180s
    # timeout applied to both cases.
    queued_transfer_timeout_seconds: float = 900.0


# ── Flask web app ─────────────────────────────────────────────────────────────

@dataclass
class WebConfig:
    host: str = field(default_factory=lambda: os.environ.get("WEB_HOST", "0.0.0.0"))
    port: int = field(default_factory=lambda: int(os.environ.get("WEB_PORT", "8080")))
    debug: bool = field(default_factory=lambda: os.environ.get("FLASK_DEBUG", "0") == "1")
    secret_key: str = field(default_factory=lambda: _secret("flask_secret_key", "FLASK_SECRET_KEY") or os.urandom(32).hex())


# ── Root config object ────────────────────────────────────────────────────────

@dataclass
class AppConfig:
    slskd: SlskdConfig = field(default_factory=SlskdConfig)
    bandcamp: BandcampConfig = field(default_factory=BandcampConfig)
    musicbrainz: MusicBrainzConfig = field(default_factory=MusicBrainzConfig)
    listenbrainz: ListenBrainzConfig = field(default_factory=ListenBrainzConfig)
    theaudiodb: TheAudioDBConfig = field(default_factory=TheAudioDBConfig)
    sharing: SharingConfig = field(default_factory=SharingConfig)
    ytdlp: YtdlpConfig = field(default_factory=YtdlpConfig)
    acoustid: AcoustIDConfig = field(default_factory=AcoustIDConfig)
    beets: BeetsConfig = field(default_factory=BeetsConfig)
    quality: QualityConfig = field(default_factory=QualityConfig)
    search: SearchConfig = field(default_factory=SearchConfig)
    download: DownloadConfig = field(default_factory=DownloadConfig)
    web: WebConfig = field(default_factory=WebConfig)
    data_dir: Path = field(default_factory=lambda: DATA_DIR)
    download_dir: Path = field(default_factory=lambda: DOWNLOAD_DIR)
    music_library_dir: Path = field(default_factory=lambda: MUSIC_LIBRARY_DIR)

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.download_dir, self.music_library_dir):
            d.mkdir(parents=True, exist_ok=True)
        # slskd's files still coming (SLSKD_INCOMPLETE_DIR): it won't start
        # without the folder.
        try:
            (self.download_dir / "incomplete").mkdir(exist_ok=True)
        except OSError:
            pass


config = AppConfig()
