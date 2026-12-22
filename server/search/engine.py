from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any

from config import config
from database import cache_search_results, record_search
from search.enricher import SearchEnricher
from search.models import SearchFilters, SearchResult, rate_quality
from search.musicbrainz import MBRecording, MBSearchClient
from search.soulseek import SoulseekSearcher
from search.youtube import YouTubeSearcher
from search.bandcamp import BandcampSearcher

logger = logging.getLogger(__name__)

# Longest wait for MusicBrainz before a search goes on without it.
_MB_WAIT = 8


def _duration_type(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    if seconds < 300:
        return "single"
    if seconds < 1200:
        return "ep"
    return "album"


def _cache_key(query: str, filters: SearchFilters) -> str:
    raw = json.dumps({"q": query, "f": filters.to_dict()}, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _same_song(wanted: str, found: str) -> bool:
    def core(t: str) -> str:
        bare = re.sub(r"[\(\[].*?[\)\]]|\s+(?:feat|ft)\.?\s.*$", " ", t or "", flags=re.I)
        return re.sub(r"[\W_]+", "", bare.casefold()) or re.sub(r"[\W_]+", "", (t or "").casefold())
    return core(wanted) == core(found)



# Sources the owner turned off in Settings (kv "sources_off", a JSON list):
# searches and downloads leave them out.
TOGGLED_SOURCES = ("soulseek", "youtube")


def disabled_sources() -> set[str]:
    import json as _json
    from database import kv_get
    try:
        off = _json.loads(kv_get("sources_off") or "[]")
    except (ValueError, TypeError):
        return set()
    return {s for s in off if s in TOGGLED_SOURCES}


class SearchEngine:
    def __init__(self) -> None:
        self._soulseek = SoulseekSearcher()
        self._youtube = YouTubeSearcher()
        self._bandcamp = BandcampSearcher()
        self._mb = MBSearchClient()
        self._enricher = SearchEnricher(self._mb)
        self._deezer = None          # made on first need (_deezer_reference)
        self._source_map: dict[str, Any] = {
            "soulseek": self._soulseek,
            "youtube": self._youtube,
            "bandcamp": self._bandcamp,
        }

    async def _deezer_reference(self, artist: str, title: str) -> MBRecording | None:
        """The same facts from Deezer when MusicBrainz has none or is away:
        the exact names and the length, which sharpen the Soulseek search the
        same way. No MusicBrainz id, so nothing is tagged from it."""
        try:
            if self._deezer is None:
                from search.deezer import DeezerClient
                self._deezer = DeezerClient()
            t = await asyncio.wait_for(self._deezer.find_track(artist, title), timeout=_MB_WAIT)
        except Exception as exc:
            logger.info("Deezer reference failed too: %s", exc)
            return None
        if not t:
            return None
        same = _same_song(title, t["name"]) and artist.casefold() in t["artist"].casefold()
        ref = MBRecording(mbid="", title=t["name"], artist=t["artist"], album=t.get("album", ""),
                          duration_ms=(t.get("duration") or 0) * 1000 or None,
                          score=90 if same else 60, cover_art_url=t.get("image_url"))
        logger.info("Deezer reference: '%s - %s' (%ss)", ref.artist, ref.title, t.get("duration"))
        return ref

    async def search(
        self,
        *,
        artist: str = "",
        album: str = "",
        track: str = "",
        label: str = "",
        year: int | None = None,
        filters: SearchFilters | None = None,
        use_cache: bool = True,
        mb_reference: MBRecording | None = None,
    ) -> list[SearchResult]:
        filters = filters or SearchFilters()
        query_parts = [p for p in (artist, album, track, label) if p]
        if year:
            query_parts.append(str(year))
        query = " ".join(query_parts).strip()
        if not query:
            return []

        ck = _cache_key(query, filters)

        # MusicBrainz lookup before Soulseek — only when artist is known, otherwise MB returns wrong matches
        reference = mb_reference
        if reference is None and artist:
            try:
                # MusicBrainz only sharpens the search: when it is slow or
                # busy (503s, retried for half a minute) go on without it.
                reference = await asyncio.wait_for(
                    self._enricher.find_reference(artist=artist, title=track, album=album),
                    timeout=_MB_WAIT,
                )
                if reference:
                    logger.info(
                        "MB reference: '%s - %s' (%dms score=%d)",
                        reference.artist, reference.title,
                        reference.duration_ms or 0, reference.score,
                    )
            except asyncio.TimeoutError:
                logger.warning("MB lookup took over %ss, proceeding without reference", _MB_WAIT)
            except Exception as exc:
                logger.warning("MB lookup failed, proceeding without reference: %s", exc)
            if reference is None and track:
                reference = await self._deezer_reference(artist, track)

        # "Vhs" by Swimming Paul is not "VHS RAVE" by Tiësto: a reference to another
        # song would change the query and filter by the wrong length.
        if reference is not None and mb_reference is None and track and not _same_song(track, reference.title):
            logger.info("MB reference dropped: %r is not %r", reference.title, track)
            reference = None

        # Use canonical MB names only when user provided the corresponding field
        mb_ok = reference and reference.score >= 80
        search_artist = (reference.artist if mb_ok and artist else None) or artist
        search_track  = (reference.title  if mb_ok and track  else None) or track
        expected_duration_s = (reference.duration_ms // 1000) if (reference and reference.duration_ms) else None

        off = disabled_sources()
        active_sources = [s for s in config.search.source_priority if s in filters.sources and s not in off]
        tasks: dict[str, asyncio.Task] = {}
        for src in active_sources:
            if src not in self._source_map:
                continue
            if src == "soulseek":
                tasks[src] = asyncio.create_task(
                    self._source_map[src].search(
                        artist=search_artist, album=album, track=search_track,
                        label=label, year=year,
                        expected_duration_s=expected_duration_s,
                    )
                )
            elif src == "youtube":
                tasks[src] = asyncio.create_task(
                    self._source_map[src].search(
                        artist=artist, album=album, track=track, label=label, year=year,
                        expected_duration_s=expected_duration_s,
                    )
                )
            else:
                tasks[src] = asyncio.create_task(
                    self._source_map[src].search(
                        artist=artist, album=album, track=track, label=label, year=year
                    )
                )

        results: list[SearchResult] = []
        # Every asked-for source may be off (YouTube in Settings): nothing to wait for.
        done = set()
        if tasks:
            done, _ = await asyncio.wait(tasks.values(), timeout=config.search.search_timeout_seconds)
        for task in done:
            try:
                results.extend(await task)
            except Exception as exc:
                logger.warning("Search source error: %s", exc)

        for r in results:
            if r.quality_rating == 0:
                r.quality_rating = rate_quality(r.format, r.bitrate_kbps, r.sample_rate_hz, r.bit_depth)

        results = self._apply_filters(results, filters)
        results.sort(key=lambda r: r.sort_key)

        if False and results:  # caching disabled
            cache_search_results(ck, json.dumps([r.to_dict() for r in results]))
        record_search(query, filters.to_dict(), len(results))
        return results, reference

    def _apply_filters(self, results: list[SearchResult], f: SearchFilters) -> list[SearchResult]:
        out: list[SearchResult] = []
        for r in results:
            if r.quality_rating < f.min_quality:
                continue
            if f.flac_only and "FLAC" not in (r.format or "").upper():
                continue
            if f.year_from and r.year and r.year < f.year_from:
                continue
            if f.year_to and r.year and r.year > f.year_to:
                continue
            if f.genre and r.genre and f.genre.lower() not in r.genre.lower():
                continue
            if f.duration_type:
                dt = _duration_type(r.duration_seconds)
                if dt and dt != f.duration_type:
                    continue
            out.append(r)
        return out

    @property
    def enricher(self) -> SearchEnricher:
        return self._enricher

    async def close(self) -> None:
        await asyncio.gather(
            self._soulseek.close(),
            self._youtube.close(),
            self._bandcamp.close(),
            return_exceptions=True,
        )
        # MBSearchClient uses ThreadPoolExecutor — no explicit close needed
