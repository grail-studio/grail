from __future__ import annotations

import logging
import re

import aiohttp
from bs4 import BeautifulSoup  # type: ignore

from config import config
from search.models import SearchResult, rate_quality

logger = logging.getLogger(__name__)

_DURATION_RE = re.compile(r"(\d+):(\d{2})")


def _parse_duration(text: str) -> int | None:
    m = _DURATION_RE.search(text)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def _parse_year(text: str) -> int | None:
    m = re.search(r"\b(19|20)\d{2}\b", text)
    return int(m.group(0)) if m else None


class BandcampSearcher:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"User-Agent": "Mozilla/5.0 (compatible; music-manager/1.0)"},
                timeout=aiohttp.ClientTimeout(total=config.search.search_timeout_seconds),
            )
        return self._session

    async def search(
        self,
        *,
        artist: str = "",
        album: str = "",
        track: str = "",
        label: str = "",
        year: int | None = None,
    ) -> list[SearchResult]:
        query_parts = [p for p in (artist, album, track) if p]
        query = " ".join(query_parts).strip()
        if not query:
            return []

        session = self._get_session()
        try:
            async with session.get(
                config.bandcamp.search_url,
                params={"q": query, "item_type": "t"},
            ) as resp:
                resp.raise_for_status()
                html = await resp.text()
        except aiohttp.ClientError as exc:
            logger.error("Bandcamp search error: %s", exc)
            return []

        return await self._parse_html(html, query, artist, track, album)

    async def _parse_html(
        self,
        html: str,
        query: str,
        query_artist: str,
        query_track: str,
        query_album: str,
    ) -> list[SearchResult]:
        results: list[SearchResult] = []
        soup = BeautifulSoup(html, "html.parser")

        for item in soup.select(".searchresult")[:config.search.max_results_per_source]:
            try:
                result = self._parse_item(item, query_artist, query_track, query_album)
                if result:
                    results.append(result)
            except Exception as exc:
                logger.debug("Failed to parse Bandcamp result: %s", exc)

        return results

    def _parse_item(
        self,
        item: BeautifulSoup,
        query_artist: str,
        query_track: str,
        query_album: str,
    ) -> SearchResult | None:
        heading = item.select_one(".heading a")
        if not heading:
            return None

        title_text: str = heading.get_text(strip=True)
        item_url: str = heading.get("href", "")
        if not item_url.startswith("http"):
            item_url = config.bandcamp.base_url + item_url

        subhead = item.select_one(".subhead")
        subhead_text = subhead.get_text(strip=True) if subhead else ""

        result_type_el = item.select_one(".result-info .type")
        result_type = result_type_el.get_text(strip=True).lower() if result_type_el else ""

        genre_el = item.select_one(".genre")
        genre = genre_el.get_text(strip=True).replace("genre:", "").strip() if genre_el else None

        released_el = item.select_one(".released")
        released_text = released_el.get_text(strip=True) if released_el else ""
        year = _parse_year(released_text)

        cover_el = item.select_one("img.art")
        cover_url = cover_el.get("src") if cover_el else None

        # Bandcamp always offers FLAC + MP3 320; treat as FLAC CD-quality
        fmt = "FLAC"
        bitrate_kbps = None
        sample_rate_hz = 44100
        bit_depth = 16
        quality = rate_quality(fmt, bitrate_kbps, sample_rate_hz, bit_depth)

        artist = query_artist
        if " by " in subhead_text.lower():
            parts = re.split(r"\sby\s", subhead_text, flags=re.IGNORECASE, maxsplit=1)
            if len(parts) == 2:
                artist = parts[1].strip()

        source_id = item_url

        return SearchResult(
            source="bandcamp",
            source_id=source_id,
            title=title_text,
            artist=artist,
            album=query_album if result_type == "track" else title_text,
            year=year,
            genre=genre,
            format=fmt,
            bitrate_kbps=bitrate_kbps,
            sample_rate_hz=sample_rate_hz,
            bit_depth=bit_depth,
            quality_rating=quality,
            download_url=item_url,
            cover_url=cover_url,
            extra={"bandcamp_url": item_url, "result_type": result_type},
        )

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
