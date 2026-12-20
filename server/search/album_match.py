"""Compare a Soulseek album folder with the album's real tracklist.

A folder named after the album is often not the album: a deluxe edition with
bonus tracks, a "discography" folder with singles mixed in, a rip missing
half the songs. The tracklist (iTunes, else MusicBrainz) says how many tracks
the album has and which ones; each folder's files are matched to it so the UI
can rank the closest copies first, flag a different track count, and let the
user leave out the files that are not on the album.
"""
from __future__ import annotations

import asyncio
import logging
import re
from difflib import SequenceMatcher

from search.soulseek import _words
from search.soundtracks import is_various

logger = logging.getLogger(__name__)

# Words that say what kind of version a track is, not which song it is.
_VERSION_NOISE = frozenset({
    "feat", "ft", "featuring", "remaster", "remastered", "version", "edit",
    "explicit", "clean", "album", "original", "mono", "stereo", "bonus", "track",
    "flac", "mp3", "kbps", "320", "24bit", "16bit",
})

_TRACK_NO = re.compile(r"^\s*(?:(?:cd|disc)\s*\d+\s*[-_. ]\s*|\d\s*[-_.]\s*(?=\d{2}))?(\d{1,3})(?!\d)")

_itunes_client = None
_mb_client = None


def _basename(filename: str) -> str:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[0] if "." in name else name


def _track_number(base: str) -> int | None:
    m = _TRACK_NO.match(base)
    if not m:
        return None
    n = int(m.group(1))
    # "1999 - Song" is a year, not track 1999.
    return n if 0 < n < 200 else None


def _title_tokens(text: str) -> list[str]:
    return [w for w in _words(text, 1) if w not in _VERSION_NOISE]


def _core(text: str) -> str:
    """Title without (feat. …) / [Remastered] parts."""
    return re.sub(r"[\[(][^\])]*[\])]", " ", text or "")


def _pair_score(file_tokens: list[str], file_text: str, title: str) -> float:
    """How well a file name names this track title, 0..1."""
    best = 0.0
    for variant in {title, _core(title)}:
        t_tokens = _title_tokens(variant)
        if not t_tokens:
            continue
        fset = set(file_tokens)
        recall = sum(1 for w in t_tokens if w in fset) / len(t_tokens)
        # File words that the title explains: "07 - Kendrick Lamar - tv off"
        # still has the artist in it, so precision only nudges the score.
        tset = set(t_tokens)
        precision = sum(1 for w in file_tokens if w in tset) / max(len(file_tokens), 1)
        ratio = SequenceMatcher(None, " ".join(t_tokens), file_text).ratio()
        score = max(0.75 * recall + 0.25 * precision, ratio if recall >= 0.5 else 0)
        best = max(best, score)
    return best


def match_folder(files: list[dict], tracks: list[dict], *, artist: str = "", album: str = "") -> dict:
    """Assign folder files to tracklist entries.

    Returns {"expected", "matched", "extra": [filename], "missing": [title],
    "exact"} and marks every file with "in_album" and "album_track".
    """
    # Words of the artist / album name in a file name say nothing about which track it is.
    noise = set(_words(artist, 1)) | set(_words(album, 1))
    prepared = []
    for f in files:
        base = _basename(f.get("filename", ""))
        num = _track_number(base)
        tokens = [w for w in _title_tokens(base) if w not in noise and not w.isdigit()]
        if not tokens:  # the title is the artist's or album's name ("Птахи" on "Птахи")
            tokens = [w for w in _title_tokens(base) if not w.isdigit()]
        prepared.append((num, tokens, " ".join(tokens)))

    pairs: list[tuple[float, int, int]] = []
    for fi, (num, tokens, text) in enumerate(prepared):
        dur = files[fi].get("duration_seconds")
        for ti, t in enumerate(tracks):
            s = _pair_score(tokens, text, t.get("title", ""))
            if s < 0.45:
                continue
            if num and t.get("rank") and num == t["rank"]:
                s += 0.15
            td = t.get("duration") or 0
            if dur and td:
                diff = abs(dur - td)
                s += 0.1 if diff <= 5 else (-0.25 if diff > 30 else 0)
            if s >= 0.6:
                pairs.append((s, fi, ti))

    pairs.sort(reverse=True)
    file_to_track: dict[int, int] = {}
    used_tracks: set[int] = set()
    for _, fi, ti in pairs:
        if fi in file_to_track or ti in used_tracks:
            continue
        file_to_track[fi] = ti
        used_tracks.add(ti)

    extra: list[str] = []
    for fi, f in enumerate(files):
        ti = file_to_track.get(fi)
        f["in_album"] = ti is not None
        f["album_track"] = tracks[ti].get("title") if ti is not None else None
        if ti is None:
            extra.append(f.get("filename", ""))
    missing = [t.get("title", "") for ti, t in enumerate(tracks) if ti not in used_tracks]
    return {
        "expected": len(tracks),
        "matched": len(file_to_track),
        "extra": extra,
        "missing": missing,
        "exact": not extra and not missing,
    }


def _name_fits(found: str, wanted: str) -> bool:
    """Is the tracklist's album the one asked for? iTunes falls back to its
    first search hit, which can be another album entirely."""
    a, b = set(_words(_core(found), 1)), set(_words(_core(wanted), 1))
    if not a or not b:
        return False
    return a <= b or b <= a or len(a & b) / len(a | b) >= 0.6


async def album_reference(artist: str, album: str) -> dict | None:
    """The album's tracklist: {"source", "name", "tracks": [{title, duration, rank}]}
    or None when no source knows it."""
    global _itunes_client, _mb_client
    if not album.strip():
        return None
    if is_various(artist):
        artist = ""
    try:
        if _itunes_client is None:
            from search.itunes import ITunesClient
            _itunes_client = ITunesClient()
        data = await asyncio.wait_for(_itunes_client.get_album_tracks(artist, album), timeout=10)
        tracks = [t for t in data.get("tracks") or [] if t.get("title")]
        if tracks and _name_fits(data.get("name", ""), album):
            return {"source": "iTunes", "name": data.get("name") or album, "tracks": tracks}
    except Exception as exc:
        logger.info("iTunes tracklist for %r / %r failed: %s", artist, album, exc)
    try:
        if _mb_client is None:
            from search.musicbrainz import MBSearchClient
            _mb_client = MBSearchClient()
        mb = await asyncio.wait_for(_mb_client.get_release_tracks(artist=artist, album=album), timeout=15)
        tracks = [
            {"title": t["title"], "duration": int((t.get("duration_ms") or 0) / 1000), "rank": t.get("position") or 0}
            for t in mb or [] if t.get("title")
        ]
        if tracks:
            return {"source": "MusicBrainz", "name": album, "tracks": tracks}
    except Exception as exc:
        logger.info("MusicBrainz tracklist for %r / %r failed: %s", artist, album, exc)
    return None


def annotate_results(results: list[dict], reference: dict | None, *, artist: str, album: str) -> list[dict]:
    """Add "match" to every folder and put the closest copies of the album first:
    the exact tracklist, then complete-with-extras, then fewest missing — and
    by the old quality/relevance score within each."""
    if not reference or not results:
        return results
    tracks = reference["tracks"]
    for r in results:
        m = match_folder(r.get("files") or [], tracks, artist=artist, album=album)
        m["source"] = reference["source"]
        r["match"] = m

    # If no folder covers even half of the tracklist, the tracklist is most
    # likely another edition or album: don't let it reorder or flag anything.
    best = max(r["match"]["matched"] for r in results)
    if best * 2 < len(tracks):
        logger.info("Tracklist (%s, %d tracks) fits no folder of %r / %r — ignored",
                    reference["source"], len(tracks), artist, album)
        for r in results:
            r.pop("match", None)
            for f in r.get("files") or []:
                f.pop("in_album", None)
                f.pop("album_track", None)
        return results

    def key(r: dict) -> tuple:
        m = r["match"]
        tier = 0 if m["exact"] else (1 if not m["missing"] else 2)
        return (tier, len(m["missing"]), len(m["extra"]), -(r.get("score") or 0))

    results.sort(key=key)
    return results
