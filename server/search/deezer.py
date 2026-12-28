from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import aiohttp

from search import namesakes, soundtracks

logger = logging.getLogger(__name__)

_API = "https://api.deezer.com"
_CACHE_TTL = 3600
# Track answers carry preview links that Deezer signs for 15 minutes: kept
# longer, they'd be handed out dead.
_PREVIEW_TTL = 600
_PAGE_MAX = 100  # Deezer's per-request cap on `limit`

# Deezer splits a track name into title_short + title_version. Versions like
# "(Album Version Explicit)" or "(Edited)" only say which cut of the same
# recording it is, and would hurt the Soulseek search the ↓ button starts, so
# they are dropped. Remixes, live takes, remasters etc. are kept.
_NOISE_VERSION = re.compile(
    r"^\(?\s*(album version|single version|explicit|clean|edited|edit|lp version|"
    r"album version explicit|album version edited|explicit version|clean version)\s*\)?$",
    re.I,
)


_DISK_DAYS = 30   # an artist or album not opened for a month is let go


def _kept(path: str) -> bool:
    """Artist and album answers and finding an artist by name: no signed
    preview links in them that would die."""
    return path.startswith(("/artist/", "/album/", "/search/artist"))


def _disk_get(key: str) -> tuple[dict, float] | None:
    """(answer, its age in seconds) from the disk cache."""
    import json
    from database import mb_cache_get
    try:
        raw = mb_cache_get("dz:" + key)
        if raw:
            kept = json.loads(raw)
            return kept["d"], time.time() - kept["t"]
    except Exception:
        pass
    return None


def _disk_set(key: str, data: dict) -> None:
    import json
    import random
    from database import mb_cache_prune, mb_cache_set
    try:
        mb_cache_set("dz:" + key, json.dumps({"t": time.time(), "d": data}, separators=(",", ":")), days=_DISK_DAYS)
        if random.random() < 0.01:
            mb_cache_prune()
    except Exception as exc:
        logger.debug("Deezer disk cache: %s", exc)


def _norm(s: str | None) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


def _title(t: dict) -> str:
    short = (t.get("title_short") or t.get("title") or "").strip()
    version = (t.get("title_version") or "").strip()
    if version and not _NOISE_VERSION.match(version):
        return f"{short} {version}"
    return short


class DeezerClient:
    """Deezer public API — no auth, no country restriction. Backs search
    (dropdown + full results) and artist pages: it ranks far better than
    iTunes and isn't limited to one storefront — iTunes' UA store lacks many
    releases (e.g. Eminem "Go To Sleep"). Failures raise; only successful
    answers are cached."""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[Any, float]] = {}
        # A namesake's albums on somebody's page (search/namesakes.py): all
        # found so far, and per artist for the titles that were in question.
        self._foreign: set[int] = set()
        self._refreshing: set[str] = set()
        self._checked: dict[int, frozenset[int]] = {}

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self._session

    async def _get(self, path: str, params: dict | None = None) -> dict:
        key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
        entry = self._cache.get(key)
        if entry and time.time() < entry[1]:
            return entry[0]
        # Artist and album pages are kept on disk too: shown at once from
        # there, and once older than an hour asked again in the background,
        # so the next visit has what is new (a release, a changed top list).
        kept = _kept(path)
        if kept:
            hit = _disk_get(key)
            if hit is not None:
                data, age = hit
                self._cache[key] = (data, time.time() + max(60, _CACHE_TTL - age))
                if age > _CACHE_TTL and key not in self._refreshing:
                    self._refreshing.add(key)
                    asyncio.ensure_future(self._refresh(key, path, params))
                return data
        return await self._fetch(key, path, params)

    async def _refresh(self, key: str, path: str, params: dict | None) -> None:
        try:
            await self._fetch(key, path, params)
        except Exception as exc:
            logger.info("Deezer refresh of %s: %s", path, exc)
        finally:
            self._refreshing.discard(key)

    async def _fetch(self, key: str, path: str, params: dict | None) -> dict:
        for attempt in range(3):
            async with self._get_session().get(f"{_API}{path}", params=params) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
            err = data.get("error") if isinstance(data, dict) else None
            # Code 4: over the 50-requests-per-5-seconds quota — wait it out.
            if err and isinstance(err, dict) and err.get("code") == 4 and attempt < 2:
                await asyncio.sleep(2.5 * (attempt + 1))
                continue
            break
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(f"Deezer: {data['error']}")
        if len(self._cache) > 2000:
            self._cache.clear()
        # Deezer now and then answers a search with an empty list it fills a
        # moment later: don't hold on to "nothing found".
        empty = path.startswith("/search") and not data.get("data")
        ttl = 20 if empty else _PREVIEW_TTL if path.startswith("/search/track") else _CACHE_TTL
        self._cache[key] = (data, time.time() + ttl)
        if _kept(path) and not empty:
            _disk_set(key, data)
        return data

    async def _itunes(self, path: str, params: dict) -> list[dict]:
        async with self._get_session().get(f"https://itunes.apple.com/{path}",
                                           params={**params, "country": "us"}) as resp:
            resp.raise_for_status()
            return (await resp.json(content_type=None)).get("results") or []

    async def _album_rows(self, artist_id: int) -> list[dict]:
        rows: list[dict] = []
        while True:
            data = await self._get(f"/artist/{int(artist_id)}/albums",
                                   {"index": len(rows), "limit": _PAGE_MAX})
            page = data.get("data") or []
            rows += page
            if not page or len(rows) >= (data.get("total") or 0) or len(rows) >= 1000:
                return [r for r in rows if r.get("title")]

    async def _own_rows(self, artist_id: int) -> list[dict]:
        """The artist's releases without a namesake's."""
        rows = await self._album_rows(artist_id)
        odd = frozenset(r["id"] for r in namesakes.suspects(rows))
        if odd and self._checked.get(int(artist_id)) != odd:
            async def label_of(album_id: int) -> str:
                return (await self._get(f"/album/{int(album_id)}")).get("label") or ""
            try:
                name = (await self._get(f"/artist/{int(artist_id)}")).get("name") or ""
                found = await namesakes.foreign(name, rows, label_of, self._itunes)
            except Exception as exc:
                # Shown as before; the next visit checks again.
                logger.warning("Namesake check for artist %s failed: %s", artist_id, exc)
            else:
                self._foreign = (self._foreign - odd) | found
                self._checked[int(artist_id)] = odd
        return [r for r in rows if r["id"] not in self._foreign]

    async def _own_tracks(self, rows: list[dict]) -> list[dict]:
        """Track rows without those of a namesake."""
        for artist_id in {(t.get("artist") or {}).get("id") for t in rows
                          if namesakes.is_russian(t.get("title"))} - {None}:
            try:
                await self._own_rows(artist_id)
            except Exception as exc:
                logger.warning("Releases of artist %s: %s", artist_id, exc)
        return [t for t in rows if (t.get("album") or {}).get("id") not in self._foreign]

    async def search(self, kind: str, query: str, offset: int = 0, limit: int = 50,
                     as_typed: bool = False) -> dict:
        """kind: "tracks" | "artists" | "albums". Returns {items, total}.
        Albums: "<film> ost" looks for its soundtracks, unless `as_typed`."""
        path = {"tracks": "/search/track", "artists": "/search/artist", "albums": "/search/album"}[kind]
        limit = max(1, min(int(limit), _PAGE_MAX))
        of = soundtracks.subject(query) if kind == "albums" and not as_typed else None
        if of:
            data = await self._soundtracks(query, of, max(0, int(offset)), limit)
        else:
            data = await self._get(path, {"q": query, "index": max(0, int(offset)), "limit": limit})
        rows = data.get("data") or []
        # What is known by now; a list of fifty artists isn't checked one by one.
        if kind == "tracks":
            rows = [t for t in rows if (t.get("album") or {}).get("id") not in self._foreign]
        elif kind == "albums":
            rows = [a for a in rows if a.get("id") not in self._foreign]
        if kind == "tracks":
            items = [{
                "title": _title(t),
                "artist": (t.get("artist") or {}).get("name", ""),
                "album": (t.get("album") or {}).get("title", ""),
                "album_id": (t.get("album") or {}).get("id"),
                "duration": t.get("duration") or None,
                "cover_url": (t.get("album") or {}).get("cover_medium"),
            } for t in rows if t.get("title")]
        elif kind == "artists":
            items = [{
                "name": a["name"],
                "image_url": a.get("picture_medium"),
                "fans": a.get("nb_fan") or 0,
                "albums": a.get("nb_album") or 0,
            } for a in rows if a.get("name")]
            # Namesakes: Deezer has six "Little Big"s. An artist page opens by
            # name, so they can't be told apart here; the best known one stays.
            best: dict[str, dict] = {}
            for it in items:
                k = it["name"].casefold()
                if k not in best or it["fans"] > best[k]["fans"]:
                    best[k] = it
            items = [it for it in items if best[it["name"].casefold()] is it]
        else:
            items = [{
                "name": a["title"],
                "artist": (a.get("artist") or {}).get("name", ""),
                "deezer_id": a.get("id"),
                "image_url": a.get("cover_medium"),
                "track_count": a.get("nb_tracks") or 0,
                "record_type": a.get("record_type") or "",
            } for a in rows if a.get("title")]
        return {"items": items, "total": data.get("total") or len(items)}

    async def _soundtracks(self, query: str, of: str, offset: int, limit: int) -> dict:
        """A page of "<film> ost" (search/soundtracks.py), shaped like Deezer's."""
        answers = await asyncio.gather(
            *(self._get("/search/album", {"q": q, "index": 0, "limit": 50}) for q in soundtracks.queries(query, of)),
            return_exceptions=True)
        good = [a.get("data") or [] for a in answers if not isinstance(a, BaseException)]
        if not good:
            raise answers[0]
        rows = [a for a in soundtracks.order(of, good) if a["id"] not in self._foreign]
        return {"data": rows[offset:offset + limit], "total": len(rows)}

    async def find_artist(self, name: str) -> dict | None:
        """The Deezer artist whose name matches exactly (case, punctuation and
        spacing ignored); with several, the one with the most fans. No fuzzy
        fallback: a near miss would show some other artist's page."""
        target = _norm(name)
        if not target:
            return None
        data = await self._get("/search/artist", {"q": name, "limit": 25})
        same = [a for a in data.get("data") or [] if _norm(a.get("name")) == target]
        if not same:
            return None
        a = max(same, key=lambda a: a.get("nb_fan") or 0)
        return {
            "id": a["id"],
            "name": a["name"],
            "image_url": a.get("picture_xl") or a.get("picture_big"),
            "fans": a.get("nb_fan") or 0,
        }

    async def artist_top_tracks(self, artist_id: int, limit: int = 100) -> list[dict]:
        data = await self._get(f"/artist/{int(artist_id)}/top", {"limit": max(1, min(limit, _PAGE_MAX))})
        seen: set[str] = set()
        out = []
        for t in await self._own_tracks(data.get("data") or []):
            title = _title(t)
            if not title or _norm(title) in seen:
                continue
            seen.add(_norm(title))
            out.append({
                "title": title,
                "artist": (t.get("artist") or {}).get("name", ""),
                "album": (t.get("album") or {}).get("title", ""),
                "album_id": (t.get("album") or {}).get("id"),
                "duration": t.get("duration") or 0,
                "cover_url": (t.get("album") or {}).get("cover_medium"),
                "rank": t.get("rank") or 0,
            })
        return out

    async def artist_albums(self, artist_id: int) -> list[dict]:
        """Every release, albums first, then EPs, then singles; newest
        first within each."""
        rows = await self._own_rows(artist_id)
        order = {"album": 0, "ep": 1, "single": 2}
        rows.sort(key=lambda a: a.get("release_date") or "", reverse=True)
        rows.sort(key=lambda a: order.get(a.get("record_type"), 3))
        return [{
            "deezer_id": a["id"],
            "name": a.get("title", ""),
            "image_url": a.get("cover_big") or a.get("cover_medium"),
            "year": (a.get("release_date") or "")[:4],
            "release_date": a.get("release_date") or "",
            "record_type": a.get("record_type") or "",
        } for a in rows if a.get("title")]

    async def related_artists(self, artist_id: int, limit: int = 8) -> list[dict]:
        data = await self._get(f"/artist/{int(artist_id)}/related", {"limit": limit})
        return [{
            "name": a["name"],
            "id": a.get("id"),
            "image_url": a.get("picture_medium"),
            "fans": a.get("nb_fan") or 0,
        } for a in data.get("data") or [] if a.get("name")]

    async def album_tracks(self, album_id: int) -> dict:
        """{name, artist, image_url, year, tracks}."""
        a = await self._get(f"/album/{int(album_id)}")
        album_artist = (a.get("artist") or {}).get("name", "")
        tracks = [{
            "title": _title(t),
            "duration": t.get("duration") or 0,
            "rank": i + 1,
            "artist": (t.get("artist") or {}).get("name", "") or album_artist,
        } for i, t in enumerate((a.get("tracks") or {}).get("data") or [])]
        return {
            "name": a.get("title", ""),
            "artist": album_artist,
            "image_url": a.get("cover_big"),
            "year": (a.get("release_date") or "")[:4],
            "tracks": tracks,
        }

    async def find_track(self, artist: str, title: str) -> dict | None:
        """One specific track: exact title + artist match first (Deezer's
        advanced query), then the top hit of that query. None when Deezer
        has nothing for it."""
        q = f'artist:"{artist}" track:"{title}"' if artist else f'track:"{title}"'
        rows = (await self._get("/search/track", {"q": q, "limit": 10})).get("data") or []
        ta, tt = _norm(artist), _norm(title)
        if not rows:
            # The advanced query often finds nothing even for tracks Deezer
            # itself recommends (Cyrillic, "feat.", punctuation): a plain
            # query, kept only if title and artist really match.
            plain = (await self._get("/search/track", {"q": f"{artist} {title}".strip(), "limit": 10})).get("data") or []
            rows = [r for r in plain if _norm(r.get("title_short")) == tt
                    and (not ta or ta in _norm((r.get("artist") or {}).get("name"))
                         or _norm((r.get("artist") or {}).get("name")) in ta)]
        exact = [r for r in rows if _norm((r.get("artist") or {}).get("name")) == ta]
        if exact:
            # A namesake's song is no preview of this artist.
            own = await self._own_tracks(exact)
            rows = [r for r in rows if r not in exact or r in own]
        if not rows:
            return None
        t = next((r for r in rows if _norm(r.get("title_short")) == tt
                  and _norm((r.get("artist") or {}).get("name")) == ta), rows[0])
        album = t.get("album") or {}
        return {
            "id": t.get("id"),
            "name": _title(t),
            "artist": (t.get("artist") or {}).get("name", ""),
            "album": album.get("title", ""),
            "duration": t.get("duration") or 0,
            "image_url": album.get("cover_big"),
            "preview_url": t.get("preview") or None,
        }

    async def track_tags(self, artist: str, title: str) -> dict | None:
        """Album, year, track and disc number and cover of one track: the
        stand-in tags while MusicBrainz doesn't answer (metadata/mb_pending.py).
        None when Deezer doesn't know the track."""
        found = await self.find_track(artist, title)
        if not found or not found.get("id"):
            return None
        t = await self._get(f"/track/{found['id']}")
        album = t.get("album") or {}
        date = t.get("release_date") or album.get("release_date") or ""
        return {
            "album": album.get("title") or found.get("album") or "",
            "year": int(date[:4]) if date[:4].isdigit() and date[:4] != "0000" else None,
            "track": t.get("track_position") or None,
            "disc": t.get("disk_number") or None,
            "cover_url": album.get("cover_xl") or album.get("cover_big") or found.get("image_url"),
        }

    async def chart_tracks(self, limit: int = 30) -> list[dict]:
        """Deezer's worldwide chart (what's popular right now)."""
        data = await self._get("/chart/0/tracks", {"limit": max(1, min(limit, _PAGE_MAX))})
        return [{
            "title": _title(t),
            "artist": (t.get("artist") or {}).get("name", ""),
            "album": (t.get("album") or {}).get("title", ""),
            "duration": t.get("duration") or 0,
            "cover_url": (t.get("album") or {}).get("cover_medium"),
        } for t in data.get("data") or [] if t.get("title")]

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
