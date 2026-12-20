"""Controlled Soulseek sharing — exposes ONLY the tracks in a dedicated
"Shared" playlist, never the whole library.

Files are exposed in a dedicated directory (config.sharing.shared_dir) that
slskd mounts read-only. A hardlink is attempted first (free, no extra disk
space) and a copy is made when that isn't possible — which is the normal case
here: `music` and `shared` are separate Docker volumes, and the kernel refuses
to hardlink across mount points (EXDEV) even though both sit on the same
underlying filesystem. Not symlinks, since slskd has no `/music` mount and the
target would dangle inside its container. Either way the library's own copy is
never touched when a share is removed.

Clearing the directory is a complete kill switch: slskd then has nothing to
serve, regardless of what the playlist still contains.
"""
from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

import aiohttp

from config import config
from database import (
    create_playlist,
    get_playlist_tracks,
    kv_get,
    kv_set,
)

logger = logging.getLogger(__name__)

_ENABLED_KEY = "sharing_enabled"
_PLAYLIST_KEY = "sharing_playlist_id"


def is_enabled() -> bool:
    return kv_get(_ENABLED_KEY) == "1"


def get_playlist_id() -> int | None:
    raw = kv_get(_PLAYLIST_KEY)
    return int(raw) if raw and raw.isdigit() else None


def ensure_playlist() -> int:
    """The "Shared" playlist is created on demand, the first time sharing is
    switched on — so a user who never enables sharing never gets a playlist
    implying their library is exposed."""
    pid = get_playlist_id()
    if pid is not None:
        return pid
    from accounts import list_users
    admin = next((u for u in list_users() if u["is_admin"]), None)
    pid = create_playlist(config.sharing.playlist_name, admin["id"] if admin else None)
    kv_set(_PLAYLIST_KEY, str(pid))
    return pid


def _safe_name(name: str) -> str:
    """Filesystem-safe path segment. Peers see these names, so keep them
    readable rather than hashing."""
    cleaned = re.sub(r'[/\\:*?"<>|]', "_", (name or "").strip())
    return cleaned[:120] or "Unknown"


def _shared_paths() -> list[Path]:
    root = config.sharing.shared_dir
    if not root.exists():
        return []
    return [p for p in root.rglob("*") if p.is_file()]


def clear_shared() -> int:
    """Kill switch — removes every exposed file. The library's own copies are
    untouched: these are either separate hardlinks or separate copies."""
    removed = 0
    for p in _shared_paths():
        try:
            p.unlink()
            removed += 1
        except OSError as exc:
            logger.warning("Could not remove shared file %s: %s", p, exc)
    _prune_empty_dirs()
    return removed


def _prune_empty_dirs() -> None:
    root = config.sharing.shared_dir
    if not root.exists():
        return
    # Deepest-first so parents become empty before they're checked.
    for d in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            d.rmdir()
        except OSError:
            pass  # not empty — expected for directories that still hold shares


def sync_shared_playlist(beets) -> dict:
    """Make the shared directory match the "Shared" playlist exactly: expose
    anything newly added, remove anything no longer listed. Idempotent —
    safe to call repeatedly."""
    root = config.sharing.shared_dir
    pid = get_playlist_id()
    if pid is None:
        return {"linked": 0, "removed": 0, "missing": 0}

    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.error("Shared dir %s unavailable: %s", root, exc)
        return {"linked": 0, "removed": 0, "missing": 0, "error": str(exc)}

    wanted: dict[Path, Path] = {}   # destination -> source
    missing = 0
    for row in get_playlist_tracks(pid):
        song = beets.get_song(row["beets_id"])
        src = Path(song["path"]) if song and song.get("path") else None
        if not src or not src.exists():
            missing += 1
            continue
        dest = root / _safe_name(song.get("albumartist") or song.get("artist")) \
                    / _safe_name(song.get("album")) / src.name
        wanted[dest] = src

    removed = 0
    for existing in _shared_paths():
        if existing not in wanted:
            try:
                existing.unlink()
                removed += 1
            except OSError as exc:
                logger.warning("Could not remove stale share %s: %s", existing, exc)

    linked = 0
    failed = 0
    for dest, src in wanted.items():
        if dest.exists():
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                dest.hardlink_to(src)
            except OSError:
                # Expected across separate Docker volumes (EXDEV) — fall back
                # to a real copy so the track actually gets shared. Costs disk
                # space, which is why only the explicitly-chosen "Shared"
                # playlist is ever synced here, never the whole library.
                shutil.copy2(src, dest)
            linked += 1
        except OSError as exc:
            failed += 1
            logger.error("Could not share %s -> %s: %s", src, dest, exc)

    _prune_empty_dirs()
    return {"linked": linked, "removed": removed, "missing": missing, "failed": failed}


def get_status() -> dict:
    return {
        "enabled": is_enabled(),
        "playlist_id": get_playlist_id(),
        "file_count": len(_shared_paths()),
    }


def set_enabled(enabled: bool) -> None:
    kv_set(_ENABLED_KEY, "1" if enabled else "0")


async def rescan_slskd_shares() -> bool:
    """Ask slskd to re-read the shared directory. Without this it keeps
    serving its cached view until its own next scan. Best-effort — sharing
    still works on slskd's own schedule if this fails."""
    headers = {"X-API-Key": config.slskd.api_key}
    try:
        async with aiohttp.ClientSession(
            base_url=config.slskd.url, headers=headers,
            timeout=aiohttp.ClientTimeout(total=30),
            connector=aiohttp.TCPConnector(ssl=False),
        ) as session:
            async with session.put(config.slskd.endpoint("/shares")) as resp:
                if resp.status < 300:
                    return True
                logger.warning("slskd share rescan returned %s", resp.status)
    except aiohttp.ClientError as exc:
        logger.warning("slskd share rescan failed: %s", exc)
    return False
