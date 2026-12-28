from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import musicbrainzngs

from config import config
from database import mb_cache_get, mb_cache_set

logger = logging.getLogger(__name__)

musicbrainzngs.set_useragent(
    config.musicbrainz.app_name,
    config.musicbrainz.app_version,
    config.musicbrainz.contact or None,
)
musicbrainzngs.set_rate_limit(True)

# When MusicBrainz last failed to answer (down, 5xx, network). Tagging
# asks after a track whether this happened meanwhile: if so, the track's
# tags are temporary and it is checked again later (metadata/mb_pending.py).
_outage_at = 0.0


def note_failure(exc: BaseException) -> None:
    global _outage_at
    cause = getattr(exc, "cause", None)
    code = getattr(cause, "code", 0) or 0
    if isinstance(exc, musicbrainzngs.NetworkError) or code >= 500:
        _outage_at = time.time()


# While MusicBrainz is down, each question to it waited out eight retries
# (about a minute), and a download sat at 99% for minutes while it was
# tagged. Now: three tries, and for a few minutes after a failure no
# question at all; tagging goes on from Deezer and checks again later.
_QUIET_S = 180
_probe = threading.local()
_safe_read = musicbrainzngs.musicbrainz._safe_read


def _quick_read(opener, req, body=None, max_retries=8, retry_delay_delta=2.0):
    if time.time() - _outage_at < _QUIET_S and not getattr(_probe, "on", False):
        raise musicbrainzngs.NetworkError(cause=ConnectionError("MusicBrainz is down: asked again in a few minutes"))
    try:
        return _safe_read(opener, req, body, max_retries=min(max_retries, 3), retry_delay_delta=retry_delay_delta)
    except (musicbrainzngs.NetworkError, musicbrainzngs.ResponseError) as exc:
        note_failure(exc)
        raise


musicbrainzngs.musicbrainz._safe_read = _quick_read


def failed_since(t: float) -> bool:
    """MusicBrainz failed to answer at some point after `t`."""
    return _outage_at >= t


def reachable() -> bool:
    """One cheap question: does MusicBrainz answer right now?"""
    _probe.on = True                    # this one always asks
    try:
        musicbrainzngs.search_artists(query="nirvana", limit=1)
        return True
    except Exception as exc:
        note_failure(exc)
        return False
    finally:
        _probe.on = False


# ── Data models ───────────────────────────────────────────────────────────────

@dataclass
class MBRecording:
    mbid: str
    title: str
    artist: str
    artist_mbid: str = ""
    album: str = ""
    album_mbid: str = ""
    year: int | None = None
    label: str = ""
    catalog_number: str = ""
    duration_ms: int | None = None
    isrc: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    score: int = 0
    cover_art_url: str | None = None

    def __post_init__(self) -> None:
        if self.duration_ms is not None:
            self.duration_ms = int(self.duration_ms)

    @property
    def duration_sec(self) -> float | None:
        return self.duration_ms / 1000.0 if self.duration_ms else None

    def to_dict(self) -> dict:
        return {
            "mbid": self.mbid,
            "title": self.title,
            "artist": self.artist,
            "artist_mbid": self.artist_mbid,
            "album": self.album,
            "album_mbid": self.album_mbid,
            "year": self.year,
            "label": self.label,
            "catalog_number": self.catalog_number,
            "duration_ms": self.duration_ms,
            "duration_sec": self.duration_sec,
            "isrc": self.isrc,
            "tags": self.tags,
            "score": self.score,
            "cover_art_url": self.cover_art_url,
            "expected_sizes": calculate_expected_sizes(self.duration_ms) if self.duration_ms else {},
        }


@dataclass
class MBArtist:
    mbid: str
    name: str
    sort_name: str = ""
    type: str = ""
    country: str = ""
    tags: list[str] = field(default_factory=list)
    score: int = 0

    def to_dict(self) -> dict:
        return {
            "mbid": self.mbid,
            "name": self.name,
            "sort_name": self.sort_name,
            "type": self.type,
            "country": self.country,
            "tags": self.tags,
            "score": self.score,
        }


@dataclass
class MBRelease:
    mbid: str
    title: str
    artist: str = ""
    artist_mbid: str = ""
    year: int | None = None
    label: str = ""
    catalog_number: str = ""
    country: str = ""
    format: str = ""
    track_count: int = 0
    cover_art_url: str | None = None
    release_group_mbid: str = ""

    def to_dict(self) -> dict:
        return {
            "mbid": self.mbid,
            "title": self.title,
            "artist": self.artist,
            "artist_mbid": self.artist_mbid,
            "year": self.year,
            "label": self.label,
            "catalog_number": self.catalog_number,
            "country": self.country,
            "format": self.format,
            "track_count": self.track_count,
            "cover_art_url": self.cover_art_url,
            "release_group_mbid": self.release_group_mbid,
        }


# ── Helpers ───────────────────────────────────────────────────────────────────

def calculate_expected_sizes(duration_ms: int | str) -> dict[str, float]:
    dur_s = int(duration_ms) / 1000
    return {
        "flac_hires": round(dur_s * 2500 / 8 / 1024, 1),
        "flac_cd":    round(dur_s * 1411 / 8 / 1024, 1),
        "mp3_320":    round(dur_s * 320  / 8 / 1024, 1),
        "mp3_256":    round(dur_s * 256  / 8 / 1024, 1),
        "mp3_128":    round(dur_s * 128  / 8 / 1024, 1),
    }


def _cache_key(*parts: str) -> str:
    raw = "|".join(p.lower().strip() for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()


def _pick_label(release: dict) -> tuple[str, str]:
    for li in release.get("label-info-list", []):
        lbl = li.get("label") or {}
        name = lbl.get("name", "")
        cat = li.get("catalog-number", "")
        if name:
            return name, cat
    return "", ""


def _pick_year(release: dict) -> int | None:
    date = release.get("date", "") or release.get("first-release-date", "")
    if date and len(date) >= 4 and date[:4].isdigit():
        return int(date[:4])
    return None


def _artist_credit(credits: list[dict]) -> tuple[str, str]:
    """Build display name from MB artist-credit array.

    Some MB editors leave joinphrase empty even for "feat." relationships,
    which causes bare concatenation ("Burak YeterDanelle Sandoval").  When
    that happens we insert " feat. " so the relevance filter gets correct
    keywords like "burak" and "yeter" instead of "yeterdanelle".
    """
    parts: list[str] = []
    mbid = ""
    pending_jp = False  # True when the last item added was an artist name with no joinphrase

    for c in credits:
        if not isinstance(c, dict):
            continue
        a = c.get("artist", c)
        name = (a.get("name") or "").strip()
        if not mbid:
            mbid = a.get("id", "")
        jp = (c.get("joinphrase") or "").strip()

        if name:
            if pending_jp:
                # Previous artist had no joinphrase — separate with feat.
                parts.append(" feat. ")
            parts.append(name)
            pending_jp = True  # will need a separator unless joinphrase follows

        if jp:
            parts.append(f" {jp} ")
            pending_jp = False  # joinphrase provided, no extra separator needed

    return "".join(parts).strip(), mbid


def _rec_to_cache(r: MBRecording) -> dict:
    return {
        "mbid": r.mbid, "title": r.title, "artist": r.artist,
        "artist_mbid": r.artist_mbid, "album": r.album, "album_mbid": r.album_mbid,
        "year": r.year, "label": r.label, "catalog_number": r.catalog_number,
        "duration_ms": r.duration_ms, "isrc": r.isrc, "tags": r.tags,
        "score": r.score, "cover_art_url": r.cover_art_url,
    }


def _cover_url(release_mbid: str) -> str | None:
    if not release_mbid:
        return None
    return f"{config.musicbrainz.cover_art_url}/release/{release_mbid}/front"


def _parse_recording(r: dict) -> MBRecording:
    artist, artist_mbid = _artist_credit(r.get("artist-credit", []))
    releases = r.get("release-list", [])
    release = releases[0] if releases else {}
    album = release.get("title", "")
    album_mbid = release.get("id", "")
    label, cat = _pick_label(release)
    year = _pick_year(release)
    tags = [t["name"] for t in r.get("tag-list", []) if t.get("name")]
    isrcs = r.get("isrc-list", [])
    cover = _cover_url(album_mbid)
    return MBRecording(
        mbid=r.get("id", ""),
        title=r.get("title", ""),
        artist=artist,
        artist_mbid=artist_mbid,
        album=album,
        album_mbid=album_mbid,
        year=year,
        label=label,
        catalog_number=cat,
        duration_ms=int(r["length"]) if r.get("length") else None,
        isrc=isrcs,
        tags=tags,
        score=int(r.get("ext:score", 0) or 0),
        cover_art_url=cover,
    )


def _parse_artist(a: dict) -> MBArtist:
    tags = [t["name"] for t in a.get("tag-list", []) if t.get("name")]
    return MBArtist(
        mbid=a.get("id", ""),
        name=a.get("name", ""),
        sort_name=a.get("sort-name", ""),
        type=a.get("type", ""),
        country=a.get("country", ""),
        tags=tags,
        score=int(a.get("ext:score", 0) or 0),
    )


def _parse_release(rel: dict, artist_override: str = "", artist_mbid_override: str = "") -> MBRelease:
    if artist_override:
        artist, artist_mbid = artist_override, artist_mbid_override
    else:
        artist, artist_mbid = _artist_credit(rel.get("artist-credit", []))
    label, cat = _pick_label(rel)
    year = _pick_year(rel)
    media = rel.get("medium-list", [])
    track_count = sum(int(m.get("track-count", 0)) for m in media)
    fmt = media[0].get("format", "") if media else ""
    return MBRelease(
        mbid=rel.get("id", ""),
        title=rel.get("title", ""),
        artist=artist,
        artist_mbid=artist_mbid,
        year=year,
        label=label,
        catalog_number=cat,
        country=rel.get("country", ""),
        format=fmt,
        track_count=track_count,
        cover_art_url=_cover_url(rel.get("id", "")),
        release_group_mbid=(rel.get("release-group") or {}).get("id", ""),
    )


# ── Client ────────────────────────────────────────────────────────────────────

class MBSearchClient:
    """Async wrapper around musicbrainzngs (synchronous) using run_in_executor."""

    def __init__(self) -> None:
        self._executor = None  # uses default thread pool

    async def _run(self, fn, *args, **kwargs) -> Any:
        loop = asyncio.get_event_loop()
        try:
            return await loop.run_in_executor(self._executor, partial(fn, *args, **kwargs))
        except musicbrainzngs.MusicBrainzError as exc:
            note_failure(exc)
            raise

    # ── Recordings ────────────────────────────────────────────────────────────

    async def search_recordings(
        self,
        *,
        query: str = "",
        artist: str = "",
        title: str = "",
        album: str = "",
        label: str = "",
        year: int | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        limit: int = 25,
    ) -> list[MBRecording]:
        parts: list[str] = []
        if artist:
            parts.append(f'artist:"{artist}"')
        if title:
            parts.append(f'recording:"{title}"')
        if album:
            parts.append(f'release:"{album}"')
        if label:
            parts.append(f'label:"{label}"')
        if year:
            parts.append(f"date:{year}")
        elif year_from and year_to:
            parts.append(f"date:[{year_from} TO {year_to}]")
        elif year_from:
            parts.append(f"date:[{year_from} TO *]")
        elif year_to:
            parts.append(f"date:[* TO {year_to}]")

        lucene = " AND ".join(parts) if parts else query
        if not lucene:
            return []

        logger.info("MB search_recordings query: %r limit=%d", lucene, limit)

        ck = _cache_key("recordings", lucene, str(limit))
        cached = mb_cache_get(ck)
        if cached:
            return [MBRecording(**r) for r in json.loads(cached)]

        try:
            result = await self._run(
                musicbrainzngs.search_recordings,
                query=lucene,
                limit=limit,
            )
            raw_list = result.get("recording-list", [])
            logger.info("MB search_recordings raw count: %d", len(raw_list))
            recordings = [_parse_recording(r) for r in raw_list]
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB search_recordings failed: %s", exc)
            return []

        mb_cache_set(ck, json.dumps([_rec_to_cache(r) for r in recordings]), days=7)
        return recordings

    async def get_recording(self, mbid: str) -> MBRecording | None:
        ck = _cache_key("recording", mbid)
        cached = mb_cache_get(ck)
        if cached:
            return MBRecording(**json.loads(cached))

        try:
            result = await self._run(
                musicbrainzngs.get_recording_by_id,
                mbid,
                includes=["releases", "artists", "isrcs", "tags"],
            )
            rec = _parse_recording(result.get("recording", {}))
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB get_recording %s failed: %s", mbid, exc)
            return None

        mb_cache_set(ck, json.dumps(_rec_to_cache(rec)), days=7)
        return rec

    # ── Artists ───────────────────────────────────────────────────────────────

    async def search_artists(self, query: str, limit: int = 10) -> list[MBArtist]:
        if not query:
            return []
        ck = _cache_key("artists", query, str(limit))
        cached = mb_cache_get(ck)
        if cached:
            return [MBArtist(**a) for a in json.loads(cached)]

        try:
            result = await self._run(
                musicbrainzngs.search_artists,
                artist=query,
                limit=limit,
            )
            artists = [_parse_artist(a) for a in result.get("artist-list", [])]
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB search_artists failed: %s", exc)
            return []

        mb_cache_set(ck, json.dumps([a.to_dict() for a in artists]), days=7)
        return artists

    async def artist_name_variants(self, name: str) -> list[str]:
        """Other spellings of an artist that peers may file music under.

        Only when `name` is an alias of a clear MusicBrainz match — e.g. the
        transliterated "Skryabin" gives "Скрябін" (plus "Скрябин"), "Okean
        Elzy" gives "Океан Ельзи". A name that already is the main one only
        adds its plain Latin sort name ("Скрябін" -> "Skryabin"), so "Kendrick
        Lamar" adds nothing and no extra Soulseek queries are spent on it.
        """
        name = (name or "").strip()
        if not name:
            return []
        ck = _cache_key("artist_variants", name.casefold())
        cached = mb_cache_get(ck)
        if cached:
            return json.loads(cached)
        q = name.replace('"', "")
        try:
            result = await self._run(
                musicbrainzngs.search_artists,
                query=f'artist:"{q}" OR alias:"{q}" OR sortname:"{q}"',
                limit=5,
            )
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB artist variants failed for %r: %s", name, exc)
            return []
        key = name.casefold()
        matches = []
        for a in result.get("artist-list", []):
            if int(a.get("ext:score", 0) or 0) < 95:
                continue
            aliases = [x.get("alias", "") for x in a.get("alias-list", [])]
            if key in {a.get("name", "").casefold(), a.get("sort-name", "").casefold(),
                       *(x.casefold() for x in aliases)}:
                matches.append((a, aliases))
        out: list[str] = []
        if len(matches) == 1:           # two different artists answer to it: guessing would mislead
            a, aliases = matches[0]
            main, sort = a.get("name", ""), a.get("sort-name", "")
            cands = []
            if main.casefold() != key:
                cands.append(main)
                # Short single-artist spellings only — not "X i Y", "X, Y" collaborations.
                cands += [x for x in aliases if "," not in x and len(x) <= len(main) + 4]
            if sort and "," not in sort:
                cands.append(sort)
            seen = {key}
            for c in cands:
                if c and c.casefold() not in seen:
                    seen.add(c.casefold())
                    out.append(c)
            out = out[:3]
        mb_cache_set(ck, json.dumps(out), days=30)
        return out

    # ── Releases ──────────────────────────────────────────────────────────────

    async def search_releases(
        self,
        *,
        artist: str = "",
        title: str = "",
        label: str = "",
        year: int | None = None,
        limit: int = 10,
    ) -> list[MBRelease]:
        parts: list[str] = []
        if artist:
            parts.append(f'artist:"{artist}"')
        if title:
            parts.append(f'release:"{title}"')
        if label:
            parts.append(f'label:"{label}"')
        if year:
            parts.append(f"date:{year}")
        lucene = " AND ".join(parts)
        if not lucene:
            return []

        ck = _cache_key("releases", lucene, str(limit))
        cached = mb_cache_get(ck)
        if cached:
            return [MBRelease(**r) for r in json.loads(cached)]

        try:
            result = await self._run(
                musicbrainzngs.search_releases,
                query=lucene,
                limit=limit,
            )
            releases = [_parse_release(r) for r in result.get("release-list", [])]
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB search_releases failed: %s", exc)
            return []

        mb_cache_set(ck, json.dumps([r.to_dict() for r in releases]), days=7)
        return releases

    async def get_artist_releases(self, artist_mbid: str) -> list[MBRelease]:
        ck = _cache_key("artist_releases", artist_mbid)
        cached = mb_cache_get(ck)
        if cached:
            return [MBRelease(**r) for r in json.loads(cached)]

        try:
            result = await self._run(
                musicbrainzngs.get_artist_by_id,
                artist_mbid,
                includes=["release-groups"],
            )
            artist_name = result.get("artist", {}).get("name", "")
            artist_mbid_val = result.get("artist", {}).get("id", artist_mbid)

            rg_list = result.get("artist", {}).get("release-group-list", [])
            releases: list[MBRelease] = []
            for rg in rg_list:
                rg_releases = rg.get("release-list", [])
                if rg_releases:
                    rel = rg_releases[0]
                else:
                    rel = {"id": rg.get("id", ""), "title": rg.get("title", "")}
                parsed = _parse_release(rel, artist_override=artist_name, artist_mbid_override=artist_mbid_val)
                if not parsed.year:
                    parsed.year = _pick_year(rg)
                releases.append(parsed)

            releases.sort(key=lambda r: r.year or 9999)
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB get_artist_releases %s failed: %s", artist_mbid, exc)
            return []

        mb_cache_set(ck, json.dumps([r.to_dict() for r in releases]), days=7)
        return releases

    def get_cover_art(self, release_mbid: str) -> str:
        return f"{config.musicbrainz.cover_art_url}/release/{release_mbid}/front"

    async def get_release_tracks(
        self, *, artist: str, album: str
    ) -> list[dict]:
        """Return [{position, disc, title, duration_ms, recording_mbid}] for the
        best-matching release.

        Tries the cache first; falls back to MB search → get_release_by_id.
        Returns an empty list if MusicBrainz has no match or the call fails.
        """
        if not artist or not album:
            return []

        ck = _cache_key("release_tracks2", artist, album)
        cached = mb_cache_get(ck)
        if cached:
            return json.loads(cached)

        # Step 1: find the release MBID
        releases = await self.search_releases(artist=artist, title=album, limit=3)
        if not releases:
            return []
        release_mbid = releases[0].mbid
        if not release_mbid:
            return []

        # Step 2: fetch full tracklist
        try:
            result = await self._run(
                musicbrainzngs.get_release_by_id,
                release_mbid,
                includes=["recordings"],
            )
            tracks: list[dict] = []
            for n, medium in enumerate(result.get("release", {}).get("medium-list", []), 1):
                try:
                    disc = int(medium.get("position") or n)
                except (ValueError, TypeError):
                    disc = n
                for t in medium.get("track-list", []):
                    rec = t.get("recording", {})
                    try:
                        pos = int(t.get("position") or t.get("number") or 0)
                    except (ValueError, TypeError):
                        pos = 0
                    title = rec.get("title") or t.get("title") or ""
                    dur = int(rec.get("length") or 0)
                    if title:
                        tracks.append({"position": pos, "disc": disc, "title": title, "duration_ms": dur,
                                       "recording_mbid": rec.get("id") or ""})
        except musicbrainzngs.MusicBrainzError as exc:
            logger.warning("MB get_release_tracks %s/%s failed: %s", artist, album, exc)
            return []

        mb_cache_set(ck, json.dumps(tracks), days=30)
        return tracks
