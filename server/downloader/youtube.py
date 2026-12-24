from __future__ import annotations

import os

import asyncio
import logging
from pathlib import Path
from typing import Any

from config import DATA_DIR, config
from metadata.heavy import HEAVY

logger = logging.getLogger(__name__)

# Extensions that indicate a finished, playable audio file
_AUDIO_EXTS = {".m4a", ".flac", ".mp3", ".aac", ".ogg", ".opus", ".wav", ".aiff"}
# Extensions to skip when scanning for new files
_SKIP_EXTS = {".part", ".ytdl", ".tmp", ".webm", ".mp4", ".mkv", ".avi", ".f140", ".f251"}

async def ensure_cookies_exist() -> None:
    """Check if cookies file exists and is not empty; if missing, generate via
    Playwright. A failure here never stops the download: yt-dlp then simply
    runs without cookies."""
    cookies_path = Path(os.environ.get("YTDLP_COOKIES_FILE") or str(DATA_DIR / "youtube_cookies.txt"))
    if cookies_path.exists() and cookies_path.stat().st_size > 0:
        return
    logger.info("Cookies file missing or empty. Generating new YouTube session via Playwright...")
    try:
        from downloader.auth import refresh_youtube_cookies
        success, msg = await refresh_youtube_cookies(cookies_path)
        logger.info("Cookie refresh result: %s (%s)", success, msg)
    except Exception as exc:
        logger.warning("YouTube cookies could not be made, going on without: %s", exc)

def _scan_dir(d: Path) -> set[Path]:
    """Return resolved paths of all non-temporary files in d."""
    try:
        return {f.resolve() for f in d.iterdir() if f.is_file() and f.suffix.lower() not in {".part", ".ytdl", ".tmp"}}
    except OSError:
        return set()

def _ytdlp_download(
    url: str,
    dest_dir: Path,
    prefer_flac: bool,
    on_progress: callable | None = None,
) -> tuple[Path | None, str | None]:
    import yt_dlp  # type: ignore

    dest_dir.mkdir(parents=True, exist_ok=True)
    final_codec = "flac" if prefer_flac else config.ytdlp.audio

    before = _scan_dir(dest_dir)

    def _progress_hook(d: dict) -> None:
        if d.get("status") != "downloading" or not on_progress:
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        done = d.get("downloaded_bytes", 0)
        if total:
            try:
                on_progress(done / total * 70)
            except Exception:
                pass

    # Keep YouTube's own audio stream as it is. It is lossy to begin with
    # (AAC ~128 kbps or Opus ~146 kbps), so every conversion only loses more:
    # the old code re-encoded Opus -> AAC, and "flac" just wraps the same lossy
    # audio in a bigger file. "bestaudio" is an audio-only stream — the video
    # is never downloaded — and "best" below copies it into a plain audio
    # container (.m4a / .opus) without touching the samples.
    if prefer_flac:
        fmt_selector, codec = "bestaudio/best", "flac"
    elif config.ytdlp.audio == "opus":
        fmt_selector, codec = "bestaudio[acodec=opus]/bestaudio/best", "best"
    else:
        fmt_selector, codec = "bestaudio[ext=m4a]/bestaudio/best", "best"

    ydl_opts: dict[str, Any] = {
        "format": fmt_selector,
        "outtmpl": str(dest_dir / "%(title)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": codec,
                "preferredquality": "0",
            }
        ],
        "progress_hooks": [_progress_hook],
    }

    cookies_file = os.environ.get("YTDLP_COOKIES_FILE") or str(DATA_DIR / "youtube_cookies.txt")
    if os.path.exists(cookies_file) and os.path.getsize(cookies_file) > 0:
        ydl_opts["cookiefile"] = cookies_file

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])
    except yt_dlp.utils.DownloadError as exc:
        # Signed in, YouTube serves the web player, whose streams need a
        # solved JavaScript challenge; when that fails they answer 403. The
        # signed-out players don't need it, so try once more without cookies.
        if "cookiefile" in ydl_opts and "403" in str(exc):
            logger.warning("yt-dlp: 403 with cookies, once more without: %s", exc)
            ydl_opts.pop("cookiefile")
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([url])
            except yt_dlp.utils.DownloadError as exc2:
                logger.error("yt-dlp download error: %s", exc2)
                return None, str(exc2)
        else:
            logger.error("yt-dlp download error: %s", exc)
            return None, str(exc)

    if on_progress:
        try:
            on_progress(100.0)
        except Exception:
            pass

    after = _scan_dir(dest_dir)
    new_files = after - before

    if not new_files:
        try:
            candidates = sorted(
                [f for f in dest_dir.iterdir() if f.suffix.lower() in _AUDIO_EXTS],
                key=lambda f: f.stat().st_mtime,
                reverse=True,
            )
            if candidates:
                logger.warning("yt-dlp: no new files detected; using most-recent audio: %s", candidates[0])
                return candidates[0], None
        except OSError:
            pass
        logger.error("yt-dlp: no new files found in %s after download", dest_dir)
        return None, "Download reported success but no output file was found"

    preferred_order = [f".{final_codec}"] + [e for e in sorted(_AUDIO_EXTS) if e != f".{final_codec}"]
    for ext in preferred_order:
        for f in new_files:
            p = Path(f)
            if p.suffix.lower() == ext and p.exists():
                logger.info("yt-dlp result: %s", p)
                return p, None

    for f in sorted(new_files, key=lambda x: Path(x).stat().st_mtime if Path(x).exists() else 0, reverse=True):
        p = Path(f)
        if p.suffix.lower() not in _SKIP_EXTS and p.exists():
            logger.warning("yt-dlp result (last-resort): %s", p)
            return p, None

    logger.error("yt-dlp: all new files are temp/container files — conversion may have failed")
    return None, "Conversion failed — only temporary files were produced"


def _ytdlp_download_in_turn(*args):
    # Signed in, yt-dlp solves YouTube's JavaScript challenge in a separate
    # deno process of ~200 MB. Two of those beside the mood check took the
    # server past its memory limit, so downloads take turns with the other
    # heavy jobs (metadata/heavy.py).
    with HEAVY:
        return _ytdlp_download(*args)


class YouTubeDownloader:
    async def download(
        self,
        url: str,
        dest_dir: Path,
        prefer_flac: bool | None = None,
        on_progress: callable | None = None,
    ) -> tuple[Path | None, str | None]:

        await ensure_cookies_exist()
        
        use_flac = prefer_flac if prefer_flac is not None else config.ytdlp.prefer_flac
        loop = asyncio.get_event_loop()
        local_path, error = await loop.run_in_executor(
            None,
            _ytdlp_download_in_turn,
            url,
            dest_dir,
            use_flac,
            on_progress,
        )
        return local_path, error

    async def close(self) -> None:
        pass