from __future__ import annotations

import logging
import time
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

_CACHE_TTL = 3600
_BASE_URL = "https://itunes.apple.com/search"
_LOOKUP_URL = "https://itunes.apple.com/lookup"


class ITunesClient:
    """iTunes Search API, no auth. Only the album tracklist lookup is left
    (used by search/album_match.py); everything else in Discover moved to
    Deezer (search/catalog.py) — iTunes' UA storefront lacks many releases."""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[Any, float]] = {}

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self._session

    def _cache_get(self, key: str) -> Any | None:
        entry = self._cache.get(key)
        if entry and time.time() < entry[1]:
            return entry[0]
        return None

    def _cache_set(self, key: str, value: Any) -> None:
        self._cache[key] = (value, time.time() + _CACHE_TTL)

    async def _get(self, params: dict) -> dict:
        session = self._get_session()
        params = {**params, "country": "ua"}
        try:
            async with session.get(_BASE_URL, params=params) as resp:
                if resp.ok:
                    # iTunes serves JSON with Content-Type: text/javascript —
                    # aiohttp's content-type validation rejects that by
                    # default (raises ContentTypeError), so it must be
                    # disabled explicitly rather than trusting resp.json().
                    return await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            logger.warning("iTunes request failed: %s", exc)
        return {}

    async def _get_lookup(self, params: dict) -> dict:
        """iTunes' lookup endpoint is a sibling of /search with the same
        text/javascript content-type quirk."""
        session = self._get_session()
        params = {**params, "country": "ua"}
        try:
            async with session.get(_LOOKUP_URL, params=params) as resp:
                if resp.ok:
                    return await resp.json(content_type=None)
        except aiohttp.ClientError as exc:
            logger.warning("iTunes lookup failed: %s", exc)
        return {}

    @staticmethod
    def _norm(s: str) -> str:
        if not s:
            return ""
        # Заміна апострофів та завихрень на стандартний символ
        s = s.replace("’", "'").replace("`", "'").replace("ʼ", "'")
        return s.lower().strip()

    async def get_album_tracks(self, artist: str, album: str, collection_id: int | None = None) -> dict:
        """{name, artist, image_url, tracks:[{title,duration,rank}]}.

        When collection_id is known, skip the
        term-based re-search entirely — it's a fuzzy relevance search that
        fails to find exact matches for reissue titles like
        "(Optimized For Digital)", falling back to the wrong album."""
        key = f"album_tracks:{collection_id or self._norm(artist) + ':' + self._norm(album)}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached

        if collection_id:
            listing = await self._get_lookup({"id": collection_id, "entity": "song", "limit": 100})
            results = listing.get("results") or []
            match = next((r for r in results if r.get("wrapperType") == "collection"), None)
            if not match:
                return {"name": album, "artist": artist, "image_url": None, "tracks": []}
        else:
            found = await self._get({"term": f"{artist} {album}", "entity": "album", "limit": 5})
            target = self._norm(artist)
            match = next(
                (a for a in (found.get("results") or [])
                if self._norm(a.get("artistName", "")) == target
                and self._norm(a.get("collectionName", "")) == self._norm(album)),
                None,
            ) or next(iter(found.get("results") or []), None)
            if not match:
                return {"name": album, "artist": artist, "image_url": None, "tracks": []}
            listing = await self._get_lookup({"id": match.get("collectionId"), "entity": "song", "limit": 100})
            results = listing.get("results") or []

        art = match.get("artworkUrl100") or ""
        tracks = [
            {
                "title": t.get("trackName", ""),
                "duration": int((t.get("trackTimeMillis") or 0) / 1000),
                "rank": t.get("trackNumber") or 0,
            }
            for t in results
            if t.get("wrapperType") == "track" and t.get("trackName")
        ]
        result = {
            "name": match.get("collectionName", album),
            "artist": match.get("artistName", artist),
            "image_url": art.replace("100x100", "400x400") or None,
            "tracks": tracks,
        }
        self._cache_set(key, result)
        return result

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
