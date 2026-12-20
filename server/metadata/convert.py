"""Make every library file playable everywhere — the web app in any browser
and the iPhone app (AVFoundation), which can't decode Opus/Vorbis in Ogg,
APE or WavPack.

Such files are rewritten as FLAC. For a lossy source (Opus/Vorbis) that
doesn't make it better, but it doesn't make it worse either: the decoded
samples are stored losslessly, so nothing is lost a second time (unlike
re-encoding to AAC/MP3). APE and WavPack are lossless already, so FLAC
holds exactly the same audio.

Used on every download before it's tagged and imported
(downloader/manager.py), and once by hand for files already in the library.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

# Containers/codecs the iPhone app can't play.
NEEDS_FLAC = {".opus", ".ogg", ".oga", ".webm", ".ape", ".wv"}


def needs_flac(path: Path) -> bool:
    return path.suffix.lower() in NEEDS_FLAC


def to_flac(src: Path) -> Path | None:
    """Write `src` as FLAC next to it (same tags), delete `src`, return the
    new path. None if ffmpeg failed — then `src` is left untouched."""
    dest = src.with_suffix(".flac")
    n = 1
    while dest.exists():
        dest = src.with_name(f"{src.stem} ({n}).flac")
        n += 1
    tmp = dest.with_name(dest.name + ".part")
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src),
        "-map", "0:a:0",            # the audio only (a .webm may carry video)
        # Keep the tags. Ogg keeps them on the audio stream, not the file —
        # a plain "-map_metadata 0" silently dropped every one of them.
        "-map_metadata", _tag_source(src),
        "-c:a", "flac", "-compression_level", "8",
        # 24-bit: Opus/Vorbis decode to float; 16-bit would round it once more.
        "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
        "-f", "flac", str(tmp),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except Exception:
        logger.exception("ffmpeg failed to start for %s", src)
        tmp.unlink(missing_ok=True)
        return None
    if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        logger.error("Could not convert %s to FLAC: %s", src, res.stderr.strip()[-500:])
        tmp.unlink(missing_ok=True)
        return None
    tmp.rename(dest)
    _copy_ogg_cover(src, dest)
    src.unlink(missing_ok=True)
    logger.info("Converted %s → %s", src.name, dest.name)
    return dest


def _tag_source(src: Path) -> str:
    """ffmpeg -map_metadata spec: the file's own tags, or the audio stream's
    when the file has none (Ogg: Opus, Vorbis)."""
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(src)],
            capture_output=True, text=True, timeout=30)
        tags = (json.loads(res.stdout or "{}").get("format") or {}).get("tags") or {}
    except Exception:
        tags = {}
    if any(k.lower() not in ("encoder", "encoder_options") for k in tags):
        return "0"
    return "0:s:a:0"


def _copy_ogg_cover(src: Path, dest: Path) -> None:
    """Ogg stores the cover as a METADATA_BLOCK_PICTURE tag, which ffmpeg
    doesn't carry over to FLAC; it's the same FLAC picture block, so mutagen
    can move it across as is."""
    if src.suffix.lower() not in (".opus", ".ogg", ".oga"):
        return
    try:
        import base64

        from mutagen import File as MutagenFile
        from mutagen.flac import FLAC, Picture

        tags = MutagenFile(str(src))
        blocks = (tags.get("metadata_block_picture") if tags else None) or []
        if not blocks:
            return
        flac = FLAC(str(dest))
        for b64 in blocks:
            flac.add_picture(Picture(base64.b64decode(b64)))
        flac.save()
    except Exception:
        logger.warning("Could not carry the cover over to %s", dest, exc_info=True)


def ensure_playable(path: Path) -> Path:
    """The path to import: converted to FLAC if needed, else unchanged
    (also unchanged if conversion failed — better an Opus file than none)."""
    if not needs_flac(path):
        return path
    return to_flac(path) or path
