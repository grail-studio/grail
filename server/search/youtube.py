from __future__ import annotations

import asyncio
import json
import threading
import logging
import re
import urllib.parse
import urllib.request
from typing import Any

from config import config
from search.models import SearchResult, rate_quality

logger = logging.getLogger(__name__)

# What YouTube really serves as audio-only streams (measured on live videos):
# AAC ~129 kbps (itag 140) and Opus ~146 kbps (itag 251). There is no 256 kbps
# stream without a Premium session, so results are labelled with these.
_AAC_KBPS = 128
_OPUS_KBPS = 146

# Words that mean "not the studio recording" — ranked down unless the user asked for them.
_NOISE = re.compile(
    r"\b(live|cover|remix|karaoke|instrumental|8d|slowed|sped\s*up|nightcore|reverb|reaction|"
    r"tutorial|lyrics?|lyric\s*video|visuali[sz]er|mashup|acoustic|tribute|reupload|bass\s*boosted)\b",
    re.I,
)


# Titles that say outright the words are cut. "clean" only in brackets or before
# "version"/"edit": on its own it can be the song's name.
_CENSORED = re.compile(
    r"[\(\[]\s*clean\b[^\)\]]*[\)\]]|\bclean\s+(?:version|edit)\b|\bradio\s+edit\b|\b(?:un)?censored\b", re.I)

# YouTube Music's own search, "Songs" tab.
_MUSIC_API = "https://music.youtube.com/youtubei/v1/search?prettyPrint=false"
_SONGS_TAB = "EgWKAQIIAWoKEAkQBRAKEAMQBA=="


def _is_censored(title: str) -> bool:
    return any(not m.group(0).lower().startswith("un") for m in _CENSORED.finditer(title or ""))


def _list_items(node: Any):
    if isinstance(node, dict):
        if "musicResponsiveListItemRenderer" in node:
            yield node["musicResponsiveListItemRenderer"]
            return
        node = list(node.values())
    if isinstance(node, list):
        for v in node:
            yield from _list_items(v)


def _explicit_flags(query: str) -> dict[str, bool]:
    """video id → has the "E" badge, for the Songs results. The catalogue often
    holds the same track twice, original and censored, with the same title and
    length; the badge is the only difference and yt-dlp doesn't pass it on."""
    body = {"context": {"client": {"clientName": "WEB_REMIX", "clientVersion": "1.20261201.01.00",
                                   "hl": "en", "gl": "US"}},
            "query": query, "params": _SONGS_TAB}
    req = urllib.request.Request(_MUSIC_API, json.dumps(body).encode(), {
        "Content-Type": "application/json", "User-Agent": "Mozilla/5.0",
        "Origin": "https://music.youtube.com"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.load(resp)
        flags = {}
        for it in _list_items(data):
            vid = (it.get("playlistItemData") or {}).get("videoId")
            if vid:
                flags[vid] = "MUSIC_EXPLICIT_BADGE" in json.dumps(it.get("badges") or [])
        return flags
    except Exception as exc:
        logger.warning("YouTube Music explicit badges unavailable: %s", exc)
        return {}


def _run_search(url: str, max_results: int) -> list[dict]:
    """Synchronous yt-dlp listing — run in an executor."""
    import yt_dlp  # type: ignore

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "playlistend": max_results,
        "cookiesfrombrowser": (config.ytdlp.cookies_from_browser,) if config.ytdlp.cookies_from_browser else None,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        logger.warning("yt-dlp search failed (%s): %s", url[:80], exc)
        return []
    return [e for e in ((info or {}).get("entries") or []) if e]


# Several searches at once (Choose a copy on a few tracks) each read five
# videos; all of them together are held to a few at a time.
_DETAIL_TURNS = threading.BoundedSemaphore(3)


def _detail(video_id: str) -> dict:
    """Full metadata for one candidate (artist, track, album, duration). The
    catalogue listing is "flat" and carries only the title, which isn't enough
    to tell the studio track from someone's cover."""
    import yt_dlp  # type: ignore
    # Only the metadata is read: without the player's JavaScript yt-dlp
    # starts no deno process (~200 MB each, five per search).
    opts = {"quiet": True, "no_warnings": True, "skip_download": True,
            "ignore_no_formats_error": True,
            "extractor_args": {"youtube": {"player_skip": ["js"]}}}
    try:
        with _DETAIL_TURNS, yt_dlp.YoutubeDL(opts) as ydl:
            i = ydl.extract_info(f"{config.ytdlp.youtube_watch_url}{video_id}", download=False) or {}
    except Exception as exc:
        logger.debug("yt-dlp detail failed for %s: %s", video_id, exc)
        return {}
    return {
        "artist": (i.get("artist") or i.get("creator") or "").split(",")[0].strip(),
        "track": i.get("track") or "",
        "album": i.get("album") or "",
        "duration": i.get("duration"),
        "uploader": i.get("uploader") or i.get("channel") or "",
        "thumbnail": i.get("thumbnail"),
    }


def _enrich_songs(entries: list[dict], limit: int = 5) -> None:
    """Fill in metadata for the first few catalogue results, in parallel."""
    from concurrent.futures import ThreadPoolExecutor
    head = entries[:limit]
    with ThreadPoolExecutor(max_workers=limit) as pool:
        for entry, d in zip(head, pool.map(lambda e: _detail(e["id"]), head)):
            entry["_detail"] = d


def _search_all(query: str, max_results: int) -> tuple[list[dict], list[dict]]:
    """(YouTube Music "Songs", plain YouTube videos).

    The Songs listing is YouTube's own catalogue of studio recordings — the
    clean audio track, without intros, skits or lyric-video re-uploads — so it
    is the first choice. Plain search is kept as a fallback for what the
    catalogue doesn't have (unreleased, remixes, bootlegs)."""
    songs = _run_search(
        config.ytdlp.youtube_music_search_url + urllib.parse.quote_plus(query) + "#songs", max_results)
    _enrich_songs(songs)
    flags = _explicit_flags(query) if songs else {}
    for e in songs:
        e["_explicit"] = flags.get(e.get("id"))
    videos = _run_search(f"{config.ytdlp.ytdlp_search_prefix}{max_results}:{query}", max_results)
    return songs, videos


def catalog_videos(query: str, limit: int = 8) -> list[dict]:
    """Plain YouTube's answer to a typed query, shaped like Deezer's track
    search: for songs no catalogue carries (live takes, a band's unreleased
    track). "Artist - Title" videos and "Artist - Topic" channels only; the
    caller keeps those that fit what was typed. Synchronous (an executor)."""
    out = []
    for e in _run_search(f"{config.ytdlp.ytdlp_search_prefix}{limit}:{query}", limit):
        title = (e.get("title") or "").strip()
        channel = (e.get("channel") or e.get("uploader") or "").strip()
        if channel.endswith(" - Topic"):
            artist = channel[: -len(" - Topic")]
        elif " - " in title:
            artist, title = (x.strip() for x in title.split(" - ", 1))
        else:
            continue
        if not (artist and title):
            continue
        thumbs = e.get("thumbnails") or []
        out.append({"title": title, "artist": artist, "album": "", "album_id": None,
                    "duration": e.get("duration") or None,
                    "cover_url": thumbs[-1].get("url") if thumbs else None,
                    "source": "youtube"})
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def _core_title(title: str) -> str:
    """Title without "(feat. …)", "(Clean)", "(Explicit)" and the like, to pair
    the two cuts of one song. Other brackets (remix, live) stay: those differ."""
    t = re.sub(r"[\(\[]\s*(?:feat|ft|with|clean|explicit|censored|uncensored|radio edit)\b[^\)\]]*[\)\]]",
               " ", title or "", flags=re.I)
    return _norm(t)


def _prefer_explicit(results: list[SearchResult], query: str) -> None:
    """Rank the censored cut of a song below its original. A copy whose badge is
    unknown (the two listings don't always match) also yields to a sure original,
    but isn't labelled."""
    originals = {(_norm(r.artist), _core_title(r.title)) for r in results if r.extra.get("explicit")}
    for r in results:
        paired = (r.extra["kind"] == "song" and not r.extra.get("explicit")
                  and (_norm(r.artist), _core_title(r.title)) in originals)
        said = _is_censored(r.title) and not _is_censored(query)
        if paired or said:
            r.extra["rank"] -= 45
            r.extra["censored"] = said or r.extra.get("explicit") is False


def _rank(*, kind: str, title: str, uploader: str, artist: str, query: str,
          duration: int | None, expected_s: int | None, found_artist: str = "",
          wanted_track: str = "") -> int:
    score = 0
    if kind == "song":
        score += 50
    if found_artist and artist:
        # The catalogue says who actually performs it: the right artist is a
        # strong signal, a different one (covers, karaoke) disqualifies.
        a, f = _norm(artist), _norm(found_artist)
        score += 40 if (a == f or a in f or f in a) else -60
    if wanted_track:
        # The listing pads itself with the artist's other songs; those must never
        # win over the asked-for one, even when its details couldn't be read.
        want, got = _core_title(wanted_track), _core_title(title)
        if want == got:
            score += 15
        elif want and got and f" {want} " not in f" {got} " and f" {got} " not in f" {want} ":
            score -= 100
    up, ar = _norm(uploader), _norm(artist)
    if up.endswith(" topic") or (ar and up == ar):
        score += 30                      # auto-generated "Artist - Topic" / the artist's own channel
    if "official audio" in title.lower():
        score += 10
    q = query.lower()
    for word in {m.group(0).lower() for m in _NOISE.finditer(title)}:
        if word not in q:
            score -= 25
    if expected_s and duration:
        diff = abs(duration - expected_s)
        score += 20 if diff <= 3 else 10 if diff <= 8 else -20 if diff > 15 else 0
    return score


def _entry_to_result(entry: dict, *, kind: str, artist: str, query: str,
                     expected_s: int | None, track: str = "") -> SearchResult | None:
    video_id = entry.get("id")
    if not video_id:
        return None

    det = entry.get("_detail") or {}
    title: str = det.get("track") or entry.get("title", "")
    uploader: str = det.get("uploader") or entry.get("uploader") or entry.get("channel") or ""
    duration: int | None = det.get("duration") or entry.get("duration")
    found_artist: str = det.get("artist", "")

    # Native stream we will download without re-encoding (see downloader/youtube.py).
    if config.ytdlp.audio == "opus":
        fmt, bitrate_kbps = "Opus", _OPUS_KBPS
    else:
        fmt, bitrate_kbps = "AAC", _AAC_KBPS

    if kind == "song":
        # Prefer the performer the catalogue names; only fall back to the
        # searched-for artist when we couldn't read the details.
        artist_name, track_title = found_artist or artist or uploader, title
    else:
        artist_name, track_title = uploader, title
        if " - " in title:
            a, t = title.split(" - ", 1)
            artist_name, track_title = a.strip(), t.strip()
        if uploader.endswith(" - Topic"):
            artist_name = uploader[: -len(" - Topic")]

    return SearchResult(
        source="youtube",
        source_id=video_id,
        title=track_title,
        artist=artist_name,
        format=fmt,
        bitrate_kbps=bitrate_kbps,
        sample_rate_hz=entry.get("asr"),
        duration_seconds=duration,
        file_size_bytes=entry.get("filesize_approx"),
        quality_rating=rate_quality(fmt, bitrate_kbps, 44100, None),
        download_url=f"{config.ytdlp.youtube_watch_url}{video_id}",
        album=det.get("album", ""),
        cover_url=det.get("thumbnail") or entry.get("thumbnail"),
        extra={
            "view_count": entry.get("view_count"),
            "webpage_url": entry.get("webpage_url"),
            "kind": kind,
            "explicit": entry.get("_explicit"),
            "rank": _rank(kind=kind, title=title, uploader=uploader, artist=artist,
                          query=query, duration=duration, expected_s=expected_s,
                          found_artist=found_artist, wanted_track=track),
        },
    )


class YouTubeSearcher:
    async def search(
        self,
        *,
        artist: str = "",
        album: str = "",
        track: str = "",
        label: str = "",
        year: int | None = None,
        expected_duration_s: int | None = None,
    ) -> list[SearchResult]:
        query_parts = [p for p in (artist, track, album) if p]
        query = " ".join(query_parts).strip()
        if not query:
            return []

        loop = asyncio.get_event_loop()
        try:
            songs, videos = await loop.run_in_executor(
                None, _search_all, query, min(20, config.search.max_results_per_source))
        except Exception as exc:
            logger.error("YouTube search error: %s", exc)
            return []

        results: list[SearchResult] = []
        seen: set[str] = set()
        for kind, entries in (("song", songs), ("video", videos)):
            for entry in entries:
                r = _entry_to_result(entry, kind=kind, artist=artist, query=query,
                                     expected_s=expected_duration_s, track=track)
                if r and r.source_id not in seen:
                    seen.add(r.source_id)
                    results.append(r)
        _prefer_explicit(results, query)
        # Best candidates first; the engine's sort is stable and keeps this order within equal quality.
        results.sort(key=lambda r: -r.extra.get("rank", 0))
        return results

    async def close(self) -> None:
        pass
