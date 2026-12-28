"""Music catalog for Discover: search, artist / album / track pages, previews
and "similar" tracks. Everything comes from Deezer (search/deezer.py); only
the artist bio comes from TheAudioDB, best effort — a missing bio never
empties a page. Upstream failures raise, so routes answer with an error
instead of a page that looks like the artist has nothing."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

from search import country_block
from search.deezer import DeezerClient
from search.theaudiodb import TheAudioDBClient

logger = logging.getLogger(__name__)

_FULL_TOP = 30   # a top list this short is filled up from the releases
_CACHE_TTL = 3600
_PREVIEW_TRACKS = 6
_PREVIEW_ALBUMS = 6


def _norm(s: str | None) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


class Catalog:
    def __init__(self) -> None:
        self._cache: dict[str, tuple[Any, float]] = {}
        self.deezer = DeezerClient()
        self._tadb = TheAudioDBClient()

    # ── Artist ────────────────────────────────────────────────────────────

    async def _artist(self, artist_name: str) -> dict | None:
        """{artist, tracks, albums, related} for an exact-name match, or None
        when Deezer has no such artist. Only successes are cached."""
        key = artist_name.lower()
        entry = self._cache.get(key)
        if entry and time.time() < entry[1]:
            return entry[0]
        artist = await self.deezer.find_artist(artist_name)
        if not artist:
            return None
        tracks, albums, related = await asyncio.gather(
            self.deezer.artist_top_tracks(artist["id"]),
            self.deezer.artist_albums(artist["id"]),
            self.deezer.related_artists(artist["id"], 16),
        )
        if len(tracks) < _FULL_TOP and albums:
            # Deezer keeps no top chart for small artists, or one of a few
            # songs (4 for an artist with 16 releases): their releases'
            # tracklists follow the top ones, so "all tracks" is all of them.
            more = await self._tracks_from_albums(artist["name"], albums[:15])
            have = {_norm(t["title"]) for t in tracks}
            tracks = tracks + [t for t in more if _norm(t["title"]) not in have]
        result = {"artist": artist, "tracks": tracks, "albums": albums, "related": related}
        self._cache[key] = (result, time.time() + _CACHE_TTL)
        return result

    async def _tracks_from_albums(self, artist_name: str, albums: list[dict]) -> list[dict]:
        listings = await asyncio.gather(
            *(self.deezer.album_tracks(a["deezer_id"]) for a in albums), return_exceptions=True,
        )
        seen: set[str] = set()
        out = []
        for album, listing in zip(albums, listings):
            if isinstance(listing, Exception):
                continue
            for t in listing["tracks"]:
                if _norm(t["title"]) in seen:
                    continue
                seen.add(_norm(t["title"]))
                out.append({
                    "title": t["title"], "artist": t["artist"] or artist_name,
                    "album": album["name"], "duration": t["duration"],
                    "cover_url": album["image_url"],
                })
        return out

    async def _bio(self, artist_name: str) -> dict:
        try:
            return await asyncio.wait_for(self._tadb.get_bio(artist_name), timeout=6) or {}
        except Exception as exc:
            logger.info("Bio lookup failed for %r: %s", artist_name, exc)
            return {}

    async def _related(self, found: dict) -> list[dict]:
        """Related artists minus those from blocked countries (see
        search/country_block.py). Not yet checked counts as blocked here:
        better a shorter list than a wrong suggestion."""
        # Checking a new name takes MusicBrainz ~1 s; a page doesn't wait for
        # all of them — the rest are checked in the background and show up
        # on the next visit.
        hidden, unchecked = await country_block.blocked([a["name"] for a in found["related"]], wait=2)
        return [a for a in found["related"] if a["name"] not in hidden | unchecked]

    async def artist_page(self, artist_name: str) -> dict:
        found, bio = await asyncio.gather(self._artist(artist_name), self._bio(artist_name))
        found = found or {"artist": {}, "tracks": [], "albums": [], "related": []}
        artist = found["artist"]
        related = await self._related(found)
        return {
            "info": {
                "name": artist.get("name") or artist_name,
                "fans": artist.get("fans", 0),
                "bio": bio.get("bio", ""),
                "tags": [t for t in (bio.get("genre"), bio.get("mood")) if t],
                "similar": related,
                "image_url": artist.get("image_url") or bio.get("image_url"),
            },
            "top_tracks": found["tracks"][:_PREVIEW_TRACKS],
            "top_albums": found["albums"][:_PREVIEW_ALBUMS],
        }

    async def artist_tracks(self, artist_name: str) -> list[dict]:
        return (await self._artist(artist_name) or {}).get("tracks", [])

    async def artist_albums(self, artist_name: str) -> list[dict]:
        return (await self._artist(artist_name) or {}).get("albums", [])

    async def similar_tracks(self, artist_name: str, limit: int = 30) -> list[dict]:
        """A few top tracks from each artist related to this one — the seed
        artist itself is left out, the point is to branch out."""
        found = await self._artist(artist_name)
        if not found:
            return []
        per_artist = await asyncio.gather(
            *(self.deezer.artist_top_tracks(a["id"], limit=3) for a in await self._related(found) if a.get("id")),
            return_exceptions=True,
        )
        lists = [tracks for tracks in per_artist if not isinstance(tracks, Exception)]
        # Round-robin, so the list alternates artists instead of three in a row.
        out = [lst[i] for i in range(3) for lst in lists if i < len(lst)]
        return out[:limit]

    # ── Album / track ─────────────────────────────────────────────────────

    async def album(self, artist: str, album: str, deezer_id: int | None = None) -> dict | None:
        """By Deezer id, or by name: only an exact (normalized) title match
        counts — a near miss would show some other record's tracklist."""
        if deezer_id:
            return await self.deezer.album_tracks(deezer_id)
        found = (await self.deezer.search("albums", f"{artist} {album}", 0, 10, as_typed=True))["items"]
        if not any(_norm(a["name"]) == _norm(album) for a in found):
            # Compilations / soundtracks are filed under "Various Artists",
            # so the artist's name in the query can hide them.
            found = (await self.deezer.search("albums", album, 0, 25, as_typed=True))["items"]
        same = [a for a in found if _norm(a["name"]) == _norm(album)]
        if not same:
            return None
        # The artist's own release first, then the fullest (album over single).
        same.sort(key=lambda a: (_norm(a["artist"]) != _norm(artist), -a["track_count"]))
        return await self.deezer.album_tracks(same[0]["deezer_id"])

    async def track(self, artist: str, title: str) -> dict | None:
        return await self.deezer.find_track(artist, title)

    async def close(self) -> None:
        await self.deezer.close()
        await self._tadb.close()
