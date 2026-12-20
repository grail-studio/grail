from __future__ import annotations

import logging
import re
import time
from typing import Any

import aiohttp

from config import config

logger = logging.getLogger(__name__)


def _norm(s: str | None) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()

_CACHE_TTL = 3600 * 24  # bios don't change often


class TheAudioDBClient:
    """TheAudioDB — artist bio, genre/mood and a fallback photo for the
    Discover artist page (search/catalog.py)."""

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

    async def _get(self, path: str, params: dict) -> dict:
        url = f"{config.theaudiodb.base_url}/{config.theaudiodb.api_key}/{path}"
        try:
            session = self._get_session()
            async with session.get(url, params=params) as resp:
                if resp.ok:
                    return await resp.json(content_type=None)
                logger.warning("TheAudioDB %s answered HTTP %s", path, resp.status)
        except aiohttp.ClientError as exc:
            logger.warning("TheAudioDB request failed: %s", exc)
        return {}

    async def get_bio(self, name: str) -> dict | None:
        """Full artist bio + genre/mood/image, or None when TheAudioDB has
        no artist of exactly this name (a name search can otherwise return
        an unrelated one)."""
        key = f"bio:{name.lower()}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        data = await self._get("search.php", {"s": name})
        a = (data.get("artists") or [None])[0]
        if not a or _norm(a.get("strArtist")) != _norm(name):
            return None
        bio = (a.get("strBiographyEN") or a.get("strBiography") or "").strip()
        if not bio:
            return None
        result = {
            "bio": bio,
            "genre": a.get("strGenre") or "",
            "mood": a.get("strMood") or "",
            "image_url": a.get("strArtistThumb") or a.get("strArtistBanner") or None,
        }
        self._cache_set(key, result)
        return result

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
