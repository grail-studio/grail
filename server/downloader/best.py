""""Get it": download a track or an album with one tap, without picking a
search result by hand — the server searches and takes the best match,
the same way a manual download does. Made for the iOS app,
where a results list with formats and peers is more than a phone needs.

Tracks come from Soulseek; YouTube only when asked for (`youtube: true`).
A search takes up to a minute, so it runs as a job: POST starts it and
returns a job id at once, GET tells how it went ("searching", then
"queued" with the download ids, or "already" / "not_found" / "failed").
Jobs live in memory for an hour.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
import time

from search.models import SearchFilters

logger = logging.getLogger(__name__)

_JOB_TTL = 3600
_lock = threading.Lock()
_jobs: dict[str, dict] = {}
# Soulseek answers one search at a time. Jobs queue up here, not inside the
# engine, where waiting for a turn would eat the search's own time limit.
_turn = asyncio.Semaphore(1)


def _set(job_id: str, **kw) -> None:
    with _lock:
        if job_id in _jobs:
            _jobs[job_id].update(kw)


def get(job_id: str) -> dict | None:
    with _lock:
        now = time.time()
        for k in [k for k, v in _jobs.items() if now - v["created"] > _JOB_TTL]:
            _jobs.pop(k, None)
        job = _jobs.get(job_id)
        return {k: v for k, v in job.items() if k != "created"} if job else None


def start(loop: asyncio.AbstractEventLoop, coro_factory, what: dict) -> str:
    job_id = secrets.token_urlsafe(9)
    with _lock:
        _jobs[job_id] = {"id": job_id, "status": "searching", "created": time.time(), **what}

    async def _go():
        try:
            await coro_factory(job_id)
        except Exception as exc:
            logger.exception("Get %s failed", what)
            _set(job_id, status="failed", message=str(exc))

    asyncio.run_coroutine_threadsafe(_go(), loop)
    return job_id


async def _refused(job_id: str, artist: str) -> bool:
    """Artists from a blocked country are never downloaded (search/country_block.py)."""
    import settings
    from search import country_block
    try:
        hit = await country_block.any_blocked(artist)
    except Exception:
        logger.exception("Country check failed for %r", artist)
        return False
    if hit:
        logger.info("Get refused: %r is from a blocked country", hit)
        _set(job_id, status="blocked", message=settings.get("blocked_message"))
        return True
    return False


# Not the recording that was asked for, unless asked for.
_OTHER_VERSION = re.compile(
    r"\b(live|cover|karaoke|instrumental|acoustic|acapella|a\s?cappella|demo|8d|slowed|sped\s*up|nightcore|"
    r"reverb|tribute|mashup|clean|radio\s+edit|censored)\b", re.I)
# Between copies rated the same: what plays everywhere first.
_FORMAT_ORDER = {"FLAC": 0, "ALAC": 0, "WAV": 1, "AIFF": 1}


_FREE_WORDS = frozenset({"the", "a", "an", "of", "and", "in", "on", "to", "my", "your", "me"})


def is_named(r, title: str, artist: str = "") -> bool:
    """The song's name is in the file's own name: a folder called "Lost" holds
    other songs too. Never download one that fails this unasked.

    And the file's song name is not a longer, other song that only contains
    it: "FOOL" is not "Take The Hand Of A Fool". The part after the last
    " - " (track number, brackets and "feat." dropped) may have at most one
    word, or half as many as the title has, that is neither in the title nor
    in the artist's name."""
    from search.soulseek import _words
    wanted = _words(re.sub(r"[\(\[].*?[\)\]]", " ", title), 1) or _words(title, 1)
    name = re.split(r"[\\/]", r.extra.get("remote_path") or r.title)[-1].replace("_", " ")
    have = set(_words(name, 1))
    if sum(w in have for w in wanted) < 0.6 * len(wanted):
        return False
    song = re.sub(r"\.[a-z0-9]{2,4}$", "", name, flags=re.I).split(" - ")[-1]
    song = re.sub(r"[\(\[].*?[\)\]]", " ", song)
    song = re.split(r"\b(?:feat|ft|featuring)\b\.?", song, flags=re.I)[0]
    known = set(wanted) | set(_words(title, 1)) | set(_words(artist, 1)) | _FREE_WORDS
    extra = [w for w in _words(song, 1) if w not in known and not w.isdigit()]
    return len(extra) <= max(1, len(wanted) // 2)


_CYR = str.maketrans({"а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "ie", "ё": "e",
                      "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l", "м": "m",
                      "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h",
                      "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e",
                      "ю": "iu", "я": "ia"})
_NOT_NAMES = {"the", "and", "feat", "band", "with", "des", "les", "los", "der", "die"}


def by_artist(r, artist: str) -> bool:
    """The artist is somewhere in the copy's path (folders or file name),
    in either script: "Odyn v Kanoe" is Один в каное. A file named like the
    song in someone else's folder ("Вячеслав Мясников - Небо Италии" for
    Один в каное's "Небо") is another song. No artist known: any."""
    from difflib import SequenceMatcher
    from search.soulseek import _words

    def latin(words):
        return [w.translate(_CYR).replace("y", "i") for w in words]

    names = [w for w in _words(artist, 3) if w not in _NOT_NAMES] or _words(artist, 2)
    if not names:
        return True
    path = (r.extra.get("remote_path") or r.title or "").replace("_", " ")
    have = set(latin(_words(path, 2)))
    for w in latin(names):
        # A letter off, spelled another way ("kanoie"/"kanoe"); not any word
        # that merely shares letters ("rodina" is not "odin").
        if w in have or (len(w) >= 5 and any(h[0] == w[0] and abs(len(h) - len(w)) <= 1
                                             and SequenceMatcher(None, w, h).ratio() >= 0.8 for h in have)):
            return True
    return False


_VINYL = re.compile(r"vinyl|\b\d?lp\b|needle\s?drop|[\\/][a-d]\d-", re.I)


def _sound(r) -> float:
    """quality_rating, finer: 24-bit over 16 at the same rate, and a record
    played into a computer below the CD however big its numbers are."""
    q = float(r.quality_rating)
    if q < 4:
        return q
    if _VINYL.search(r.extra.get("remote_path") or ""):
        return 3.5
    if q == 4 and (r.bit_depth or 0) >= 24:
        return 4.5
    # Above 96 kHz is twice the size for nothing anyone hears.
    return 4.9 if (r.sample_rate_hz or 0) > 96000 else q


def rank(engine, results, ref, artist: str, title: str, youtube: bool = False) -> list[tuple]:
    """(score, result), the one to take first.

    Soulseek: of the copies that are the right song, the best sound wins —
    hi-res, then CD lossless, then 320 — and only then the closer match. The
    score alone let an MP3 with a tidier file name beat a FLAC."""
    scored = sorted(((engine.enricher.score(r, reference=ref, title=title, artist=artist), r)
                     for r in results), key=lambda x: -x[0].total)
    if youtube:
        # Every YouTube copy has the same format, so the score can't tell them
        # apart; the search's own rank does (right artist, studio recording,
        # original rather than censored).
        return sorted(scored, key=lambda x: -x[1].extra.get("rank", 0))
    asked = {m.group(0).lower() for m in _OTHER_VERSION.finditer(f"{artist} {title}")}
    top = max((s.total for s, _ in scored), default=0)

    def right_song(s, r) -> bool:
        name = " ".join(re.split(r"[\\/]", r.extra.get("remote_path") or r.title)[-2:]).replace("_", " ")
        other = {m.group(0).lower() for m in _OTHER_VERSION.finditer(name)} - asked
        return is_named(r, title, artist) and by_artist(r, artist) and not s.is_transcoded and not other and s.total >= top - 25

    return sorted(scored, key=lambda x: (
        not right_song(*x), -_sound(x[1]), not x[1].extra.get("free_slot", True),
        _FORMAT_ORDER.get((x[1].format or "").upper(), 2), -x[0].total))


def _fallbacks(ranked: list[tuple], n: int = 8) -> list[dict]:
    """Where to turn when the first copy fails: the same file at other people,
    then the next best copies, each person once."""
    best = ranked[0][1]
    if best.source != "soulseek":
        return []
    out, people = [], {best.extra.get("username")}
    rows = list(best.extra.get("others") or [])
    for _, r in ranked[1:]:
        rows.append({"download_url": r.download_url, "source_id": r.source_id, "bitrate_kbps": r.bitrate_kbps,
                     "quality_rating": r.quality_rating, "file_size_bytes": r.file_size_bytes})
        rows += r.extra.get("others") or []
    for c in rows:
        who = c["download_url"].replace("soulseek://", "").split("/", 1)[0]
        if who not in people and c["download_url"].startswith("soulseek://"):
            people.add(who)
            out.append(c)
    return out[:n]


def song_name(item: dict) -> str:
    """A queue entry's title without what the peer's file name put in front:
    "13 - Mabe", "1-05. Cmon"."""
    t = (item.get("title") or "").strip()
    return re.sub(r"^\d{1,2}(?:-\d{1,2})?\s*(?:[-._)]+\s*)(?=\D)", "", t) or t


async def elsewhere(job_id: str, engine, manager, item: dict) -> None:
    """A failed Soulseek download, from somebody else: search again, leave out
    everyone who already failed, and point the same queue entry at the best copy."""
    from database import repoint_download
    # What was asked for, not the failed peer's file name ("01 - Song (Live
    # at…)") or tags: entries from before this was kept fall back to those.
    artist = item.get("wanted_artist") or item.get("artist") or ""
    title = item.get("wanted_title") or song_name(item)
    if await _refused(job_id, artist):
        return
    # Taken off someone's queue a moment ago: let the worker finish with it
    # first, or it would mark the re-pointed download failed.
    for _ in range(60):
        if item["id"] not in getattr(manager, "processing", ()):
            break
        await asyncio.sleep(0.5)
    tried = {item["download_url"]} | {c["download_url"] for c in json.loads(item.get("candidates_json") or "[]")}
    failed = {u.replace("soulseek://", "").split("/", 1)[0] for u in tried if u.startswith("soulseek://")}
    async with _turn:
        results, ref = await engine.search(artist=artist, track=title, album="",
                                           filters=SearchFilters(sources=["soulseek"], flac_only=False))
    fresh = []
    for r in results:
        if not is_named(r, title, artist) or not by_artist(r, artist):
            continue
        # A copy whose first owner failed may still be had from another one.
        if r.extra.get("username") in failed:
            other = next((o for o in r.extra.get("others") or []
                          if o["download_url"].replace("soulseek://", "").split("/", 1)[0] not in failed), None)
            if not other:
                continue
            r.download_url, r.source_id = other["download_url"], other["source_id"]
            r.file_size_bytes, r.bitrate_kbps = other["file_size_bytes"], other["bitrate_kbps"]
            r.extra["username"], r.extra["remote_path"] = r.download_url.replace("soulseek://", "").split("/", 1)
        r.extra["others"] = [o for o in r.extra.get("others") or []
                             if o["download_url"].replace("soulseek://", "").split("/", 1)[0] not in failed]
        fresh.append(r)
    if not fresh:
        _set(job_id, status="not_found", message="Nobody else has it on Soulseek right now")
        return
    ranked = rank(engine, fresh, ref, artist, title)
    best = ranked[0][1]
    fallbacks = _fallbacks(ranked)
    if not repoint_download(item["id"], download_url=best.download_url, source_id=best.source_id, fmt=best.format,
                            bitrate_kbps=best.bitrate_kbps, sample_rate_hz=best.sample_rate_hz,
                            bit_depth=best.bit_depth, file_size_bytes=best.file_size_bytes,
                            quality_rating=best.quality_rating,
                            candidates_json=json.dumps(fallbacks) if fallbacks else None):
        _set(job_id, status="failed", message="This download is already running")
        return
    logger.info("Download %d %r - %r: now from %s (%s)", item["id"], artist, title,
                best.extra.get("username"), best.format)
    _set(job_id, status="queued", download_ids=[item["id"]],
         message=f"{best.format} from {best.extra.get('username')}")


async def track(job_id: str, engine, manager, beets, artist: str, title: str, album: str = "",
                youtube: bool = False) -> None:
    """Soulseek only, unless the person asked for YouTube (after Soulseek
    found nothing): a YouTube rip is a lossy re-encode of a video's sound,
    never a silent stand-in for a real copy."""
    if await _refused(job_id, artist):
        return
    if beets.track_exists(title, artist):
        _set(job_id, status="already", message="Already in the library")
        return
    from search.engine import disabled_sources
    off = disabled_sources()
    if not youtube and "soulseek" in off and "youtube" not in off:
        youtube = True   # Soulseek turned off: YouTube is the source there is
    if ("youtube" if youtube else "soulseek") in off:
        _set(job_id, status="not_found",
             message=f"{'YouTube' if youtube else 'Soulseek'} is turned off in Settings")
        return
    sources = ["youtube"] if youtube else ["soulseek"]
    results, ref = [], None
    # A Soulseek search sometimes comes back empty for no reason of its own
    # (slskd hiccup, a moment without peers): one more try before giving up.
    for attempt in range(1 if youtube else 2):
        if attempt:
            await asyncio.sleep(3)
        async with _turn:
            results, ref = await engine.search(
                artist=artist, track=title, album=album,
                filters=SearchFilters(sources=sources, flac_only=False),
            )
        if not youtube:
            results = [r for r in results if is_named(r, title, artist) and by_artist(r, artist)]
        if results:
            break
    if not results:
        _set(job_id, status="not_found",
             message="Nothing on YouTube either" if youtube else "Not on Soulseek right now")
        return
    ranked = rank(engine, results, ref, artist, title, youtube=youtube)
    best_score, best = ranked[0]
    fallbacks = _fallbacks(ranked)
    download_id = manager.enqueue(
        source=best.source, title=best.title, download_url=best.download_url,
        source_id=best.source_id, artist=best.artist, album=best.album,
        fmt=best.format, bitrate_kbps=best.bitrate_kbps, sample_rate_hz=best.sample_rate_hz,
        bit_depth=best.bit_depth, file_size_bytes=best.file_size_bytes,
        quality_rating=best.quality_rating,
        candidates_json=json.dumps(fallbacks) if fallbacks else None,
        wanted_title=title, wanted_artist=artist,
    )
    logger.info("Get track %r - %r: queued %d (%s, score %d)", artist, title, download_id,
                best.source, best_score.total)
    _set(job_id, status="queued", download_ids=[download_id],
         message=f"{best.format or best.source} from {best.source}")


async def album(job_id: str, engine, manager, beets, artist: str, name: str, year: int | None = None) -> None:
    from search.album_match import album_reference, annotate_results

    if await _refused(job_id, artist):
        return
    from search.engine import disabled_sources
    if "soulseek" in disabled_sources():
        _set(job_id, status="not_found", message="Soulseek is turned off in Settings")
        return
    ref_task = asyncio.ensure_future(album_reference(artist, name))
    results = await engine._soulseek.search_album(artist=artist, album=name)
    try:
        reference = await ref_task
    except Exception:
        reference = None
    results = annotate_results(results, reference, artist=artist, album=name)
    if not results:
        _set(job_id, status="not_found", message="No copy of this album on Soulseek right now")
        return
    best = results[0]
    files = best.get("files") or []
    # Only the album's own tracks when the folder was matched to the tracklist.
    if best.get("match"):
        files = [f for f in files if f.get("in_album")] or files
    have = beets.tracks_exist([(f.get("album_track") or f.get("filename", ""), artist, name,
                                f.get("duration_seconds")) for f in files])
    files = [f for f, h in zip(files, have) if not h]
    if not files:
        _set(job_id, status="already", message="Already in the library")
        return
    ids = manager.enqueue_album(username=best["username"], files=files, artist=artist, album=name, year=year)
    m = best.get("match") or {}
    note = f"{len(ids)} tracks, {best.get('best_format', '')}"
    if m.get("missing"):
        note += f" · {len(m['missing'])} missing from this copy"
    logger.info("Get album %r - %r: queued %d files from %s", artist, name, len(ids), best["username"])
    _set(job_id, status="queued", download_ids=ids, message=note)
