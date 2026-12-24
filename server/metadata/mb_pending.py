"""Tracks tagged while MusicBrainz was down, and finishing them later.

MusicBrainz now and then stops answering for hours (503). A track
downloaded meanwhile gets its album, year, track number and cover from
Deezer (PostProcessor.tag_and_move) and is noted here. Every
`_EVERY_S` a background thread asks MusicBrainz whether it answers. When
it does, each noted track goes through tagging again, the same way the
library backfill does it, and leaves the list.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from pathlib import Path

from database import get_conn

logger = logging.getLogger(__name__)

_EVERY_S = 15 * 60
_MAX_TRIES = 20     # a track MusicBrainz keeps failing on isn't asked forever


def mark(path: Path | str) -> None:
    with get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO mb_pending (path, added_at) VALUES (?, ?)",
                     (str(path), time.time()))


def unmark(path: Path | str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM mb_pending WHERE path=?", (str(path),))


def pending() -> list[str]:
    with get_conn() as conn:
        return [r["path"] for r in conn.execute("SELECT path FROM mb_pending ORDER BY added_at")]


async def finish(paths: list[str]) -> int:
    """Tag the noted tracks again. Stops early if MusicBrainz fails again.
    Returns how many were finished."""
    # Imported here: postprocess imports this module.
    from backfill_library import _introduces_variant_marker, _read_current_tags
    from beets_library import get_locked_paths
    from metadata.postprocess import PostProcessor
    from search.musicbrainz import failed_since

    pp = PostProcessor()
    locked = get_locked_paths()
    done = 0
    for path in paths:
        f = Path(path)
        if not f.exists() or path in locked:
            unmark(path)       # moved or deleted since, or its title was fixed by hand
            continue
        started = time.time()
        try:
            old = _read_current_tags(f)
            fields, release_mbid, release_group_mbid = await pp.resolve_fields(old, f)
        except Exception as exc:
            logger.warning("MusicBrainz retry: couldn't read %s: %s", f.name, exc)
            _tried(path)
            continue
        if failed_since(started):
            logger.info("MusicBrainz retry: down again, %d left for later", len(paths) - done)
            _tried(path)
            break
        # Same care as the backfill: a different take of the song isn't
        # put in without someone looking.
        if fields["title"] != old["title"] and _introduces_variant_marker(old["title"], fields["title"]):
            fields["title"] = old["title"]
        # Not in MusicBrainz at all: Deezer fills what's empty, as for a new download.
        stand_in = None if (release_mbid or release_group_mbid) else await pp._deezer_stand_in(fields)
        try:
            dest, _quality = await pp.apply_fields(f, fields, release_mbid, release_group_mbid)
            if dest and stand_in and stand_in.get("cover_url") and not pp._has_embedded_art(Path(dest)):
                await pp._embed_cover_from_url(Path(dest), stand_in["cover_url"])
        except Exception as exc:
            logger.warning("MusicBrainz retry: couldn't finish %s: %s", f.name, exc)
            _tried(path)
            continue
        unmark(path)
        done += 1
        if dest and Path(dest) != f:
            logger.info("MusicBrainz retry: %s → %s", f.name, dest)
    return done


def _tried(path: str) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE mb_pending SET tries = tries + 1 WHERE path=?", (path,))
        conn.execute("DELETE FROM mb_pending WHERE tries >= ?", (_MAX_TRIES,))


def _loop() -> None:
    from search.musicbrainz import reachable
    while True:
        time.sleep(_EVERY_S)
        try:
            paths = pending()
            if paths and reachable():
                logger.info("MusicBrainz answers again: finishing %d track(s) tagged from Deezer", len(paths))
                n = asyncio.run(finish(paths))
                logger.info("MusicBrainz retry: %d finished", n)
        except Exception:
            logger.warning("MusicBrainz retry failed", exc_info=True)


def start() -> None:
    threading.Thread(target=_loop, daemon=True, name="mb-pending").start()
