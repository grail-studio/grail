from __future__ import annotations

import logging
import time
from typing import Any

import aiohttp

from config import config

logger = logging.getLogger(__name__)

_CACHE_TTL = 3600
# ListenBrainz Labs requires one of a fixed enum of pre-computed algorithm
# variants (confirmed via a live 400 response listing the valid values) —
# there's no "default"/omit-and-let-it-pick option. This one is a solid
# middle ground: 7500-day (~20yr) session window, contribution threshold 5.
_ALGORITHM = "session_based_days_7500_session_300_contribution_5_threshold_10_limit_100_filter_True_skip_30"


class ListenBrainzClient:
    """ListenBrainz Labs' similar-artists API — public, no auth required.
    MBID-keyed (unlike Last.fm's artist.getSimilar, which matches on
    crowd-submitted artist name strings and can miss or duplicate). Used as
    the primary "similar artists" source; Last.fm (recommender.py) stays as
    fallback for artists whose mbid can't be resolved, or that ListenBrainz
    has no data for."""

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

    async def get_similar_artists(self, mbid: str, limit: int = 10) -> list[dict]:
        """Best-effort — any error, missing mbid, or empty response returns
        [] rather than raising, so a caller can always fall back to Last.fm
        without a try/except of its own."""
        if not mbid:
            return []
        key = f"similar:{mbid}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        url = f"{config.listenbrainz.labs_url}/similar-artists/json"
        params = {"artist_mbids": mbid, "algorithm": _ALGORITHM}
        result: list[dict] = []
        try:
            session = self._get_session()
            async with session.get(url, params=params) as resp:
                if resp.ok:
                    data = await resp.json(content_type=None)
                    result = [
                        {"name": a["name"], "mbid": a.get("artist_mbid"), "score": a.get("score", 0)}
                        for a in (data or [])
                        if a.get("name")
                    ][:limit]
        except aiohttp.ClientError as exc:
            logger.warning("ListenBrainz request failed: %s", exc)
        if result:
            self._cache_set(key, result)
        return result

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
