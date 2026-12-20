from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import aiohttp

from config import config

logger = logging.getLogger(__name__)


@dataclass
class MBRelease:
    mbid: str
    title: str
    artist: str
    year: int | None
    label: str | None
    genre: str | None
    cover_url: str | None
    tracks: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


@dataclass
class MBRecording:
    mbid: str
    title: str
    artist: str
    duration_ms: int | None
    release: MBRelease | None
    raw: dict = field(default_factory=dict)


class MusicBrainzClient:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._rate_limiter = asyncio.Semaphore(1)
        self._last_request_time: float = 0.0

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            cfg = config.musicbrainz
            self._session = aiohttp.ClientSession(
                base_url=cfg.base_url,
                headers={
                    "User-Agent": f"{cfg.app_name}/{cfg.app_version} ({cfg.contact})",
                    "Accept": "application/json",
                },
            )
        return self._session

    async def _get(self, path: str, params: dict | None = None) -> dict:
        """Rate-limited GET — MusicBrainz allows 1 req/s without auth."""
        async with self._rate_limiter:
            now = asyncio.get_event_loop().time()
            wait = config.musicbrainz.rate_limit_interval - (now - self._last_request_time)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_request_time = asyncio.get_event_loop().time()

            session = self._get_session()
            try:
                async with session.get(path, params={"fmt": "json", **(params or {})}) as resp:
                    resp.raise_for_status()
                    return await resp.json()
            except aiohttp.ClientError as exc:
                logger.error("MusicBrainz request failed %s: %s", path, exc)
                return {}

    # ── Recording lookup ──────────────────────────────────────────────────────

    async def search_recording(
        self, *, artist: str = "", title: str = "", album: str = ""
    ) -> list[MBRecording]:
        parts: list[str] = []
        if title:
            parts.append(f'recording:"{title}"')
        if artist:
            parts.append(f'artist:"{artist}"')
        if album:
            parts.append(f'release:"{album}"')

        query = " AND ".join(parts) if parts else title or artist
        if not query:
            return []

        data = await self._get(
            "recording",
            {"query": query, "limit": 5},
        )

        return [self._parse_recording(r) for r in data.get("recordings", [])]

    def _parse_recording(self, r: dict) -> MBRecording:
        artist = self._artist_credit(r.get("artist-credit", []))
        release = self._pick_release(r.get("releases", []))
        return MBRecording(
            mbid=r.get("id", ""),
            title=r.get("title", ""),
            artist=artist,
            duration_ms=r.get("length"),
            release=release,
            raw=r,
        )

    # ── Release lookup ────────────────────────────────────────────────────────

    async def search_release(
        self, *, artist: str = "", title: str = "", year: int | None = None
    ) -> list[MBRelease]:
        parts: list[str] = []
        if title:
            parts.append(f'release:"{title}"')
        if artist:
            parts.append(f'artist:"{artist}"')
        if year:
            parts.append(f"date:{year}")

        query = " AND ".join(parts)
        if not query:
            return []

        data = await self._get(
            "release",
            {"query": query, "limit": 5},
        )
        results: list[MBRelease] = []
        for rel in data.get("releases", []):
            release = await self._build_release(rel)
            results.append(release)
        return results

    async def get_release(self, mbid: str) -> MBRelease | None:
        data = await self._get(
            f"release/{mbid}",
            {"inc": "labels+artist-credits+genres+recordings"},
        )
        if not data:
            return None
        return await self._build_release(data)

    async def _build_release(self, rel: dict) -> MBRelease:
        mbid = rel.get("id", "")
        title = rel.get("title", "")
        artist = self._artist_credit(rel.get("artist-credit", []))

        date_str: str = rel.get("date", rel.get("first-release-date", ""))
        year = int(date_str[:4]) if date_str and len(date_str) >= 4 else None

        label = self._pick_label(rel.get("label-info", []))
        genre = self._pick_genre(rel.get("genres", []))
        cover_url = self._cover_url(mbid)

        tracks: list[dict] = []
        for medium in rel.get("media", []):
            for track in medium.get("tracks", []):
                tracks.append({
                    "position": track.get("position"),
                    "title": track.get("title", ""),
                    "duration_ms": track.get("length"),
                })

        return MBRelease(
            mbid=mbid,
            title=title,
            artist=artist,
            year=year,
            label=label,
            genre=genre,
            cover_url=cover_url,
            tracks=tracks,
            raw=rel,
        )

    # ── Enrichment helper ─────────────────────────────────────────────────────

    async def enrich(
        self,
        *,
        artist: str,
        title: str,
        album: str = "",
        year: int | None = None,
    ) -> dict[str, Any]:
        """Return a dict of enriched fields to overlay on a SearchResult."""
        recordings = await self.search_recording(artist=artist, title=title, album=album)
        if not recordings:
            return {}

        rec = recordings[0]
        out: dict[str, Any] = {
            "mb_recording_id": rec.mbid,
            "artist": rec.artist or artist,
        }
        if rec.duration_ms:
            out["duration_seconds"] = rec.duration_ms // 1000

        if rec.release:
            rel = rec.release
            out.update({
                "mb_release_id": rel.mbid,
                "album": rel.title,
                "year": rel.year,
                "label": rel.label,
                "genre": rel.genre,
                "cover_url": rel.cover_url,
            })

        return {k: v for k, v in out.items() if v is not None}

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _artist_credit(credits: list[dict]) -> str:
        names: list[str] = []
        for c in credits:
            if isinstance(c, dict):
                artist_data = c.get("artist", c)
                names.append(artist_data.get("name", ""))
                joinphrase = c.get("joinphrase", "")
                if joinphrase:
                    names.append(joinphrase)
        return "".join(names).strip()

    @staticmethod
    def _pick_release(releases: list[dict]) -> MBRelease | None:
        if not releases:
            return None
        rel = releases[0]
        mbid = rel.get("id", "")
        date_str = rel.get("date", rel.get("first-release-date", ""))
        year = int(date_str[:4]) if date_str and len(date_str) >= 4 else None
        return MBRelease(
            mbid=mbid,
            title=rel.get("title", ""),
            artist="",
            year=year,
            label=None,
            genre=None,
            cover_url=MusicBrainzClient._cover_url(mbid),
        )

    @staticmethod
    def _pick_label(label_info: list[dict]) -> str | None:
        for li in label_info:
            label = li.get("label")
            if label and label.get("name"):
                return label["name"]
        return None

    @staticmethod
    def _pick_genre(genres: list[dict]) -> str | None:
        if not genres:
            return None
        genres_sorted = sorted(genres, key=lambda g: g.get("count", 0), reverse=True)
        return genres_sorted[0].get("name")

    @staticmethod
    def _cover_url(mbid: str) -> str | None:
        if not mbid:
            return None
        return f"{config.musicbrainz.cover_art_url}/release/{mbid}/front"

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
