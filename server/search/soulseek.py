from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import aiohttp

from config import config
from search.models import SearchResult, format_size_mb, quality_label, rate_quality
from search.soundtracks import is_various

logger = logging.getLogger(__name__)

# Map common file extensions to canonical format names
_EXT_FORMAT: dict[str, str] = {
    "flac": "FLAC",
    "mp3": "MP3",
    "m4a": "AAC",
    "aac": "AAC",
    "ogg": "OGG",
    "opus": "OPUS",
    "wav": "WAV",
    "aiff": "AIFF",
    "ape": "APE",
    "wv": "WavPack",
}

# Regex to extract bitrate from filename hints like "320kbps" or "(320)"
_BITRATE_RE = re.compile(r"(\d{2,3})\s*kbps", re.IGNORECASE)
_SAMPLERATE_RE = re.compile(r"(\d{2,3}(?:\.\d)?)\s*k(?:hz)?", re.IGNORECASE)
_BITDEPTH_RE = re.compile(r"\b(16|24|32)\s*bit\b", re.IGNORECASE)


def _search_done(state: Any) -> bool:
    """Whether a slskd search has finished.

    slskd reports the state as a flags string — "Completed, TimedOut",
    "Completed, ResponseLimitReached", … — or, on older versions, an int
    (2=Completed, 3=Stopped). Comparing against the bare word "Completed"
    never matched the flags form, so every search sat out the whole
    soulseek_search_timeout_seconds even when slskd had finished in 2s.
    """
    if state in (2, 3):
        return True
    s = str(state or "")
    return "Completed" in s or "Stopped" in s


# Latin letters that look like Cyrillic ones. Peers mix them freely
# ("Мудрий, бо нiмий" with a Latin i), so both sides of every comparison are
# folded the same way — a Latin word folds identically on both sides too.
_LOOKALIKES = str.maketrans({
    "a": "а", "c": "с", "e": "е", "i": "і", "o": "о", "p": "р", "x": "х", "y": "у",
    "ї": "і", "ё": "е",
})


def _fold(text: str) -> str:
    return (text or "").casefold().translate(_LOOKALIKES)


def _words(text: str, min_len: int = 3) -> list[str]:
    """Folded words of any script (the old [a-z0-9] pattern saw nothing at all
    in a Cyrillic album title)."""
    return [w for w in re.findall(r"[^\W_]+", _fold(text)) if len(w) >= min_len]


def _bare_album_name(folder_name: str) -> str:
    """A folder name without year, [tags] and (format): "1995 - Птахи" ->
    "птахи", "[2003] Натура" -> "натура", "GNX (2024) [FLAC]" -> "gnx"."""
    s = re.sub(r"[\[(][^\])]*[\])]", " ", folder_name)
    s = re.sub(r"^\s*\d{4}\s*[-–—.]?\s*", " ", s)
    s = re.sub(r"\s*[-–—]\s*\d{4}\s*$", " ", s)
    return " ".join(_words(s, 1))


def _album_queries(artist: str, album: str, variants: list[str] | None = None) -> list[tuple[str, bool]]:
    """Soulseek query texts to try for an album, best first, each with
    whether it is artist-only (then the album must be found in folder names).

    - The Soulseek server hands clients a list of excluded search phrases
      (names under takedown requests — "Kendrick Lamar" is one), and peers
      silently ignore any search containing them: "Kendrick Lamar GNX" gets
      0 responses while "Kendrick GNX" gets 100. So parts of the artist name
      are dropped in turn.
    - Peers file music under the artist's own spelling: "Скрябін", not the
      transliterated "Skryabin" the metadata may carry. `variants` (from
      MusicBrainz aliases) are tried first.
    - Some keep an album in a folder named only after it ("Дискографія/1995 -
      Птахи"), so the album title alone is tried, and finally the artist alone
      — whose results are then searched for the album.
    Relevance is always checked locally (_group_by_folder).
    """
    artist, album = artist.strip(), album.strip()
    out: list[tuple[str, bool]] = []
    seen: set[str] = set()

    def add(q: str, artist_only: bool = False) -> None:
        q = " ".join(q.split())
        if q and _fold(q) not in seen:
            seen.add(_fold(q))
            out.append((q, artist_only))

    # The main spelling only: every query nobody answers costs a full timeout.
    # (All spellings still count when checking results.)
    names = [v for v in (variants or []) if v.strip()][:1] + [artist]
    if album:
        for n in names:
            add(f"{n} {album}")
        words = artist.split()
        if len(words) > 1:
            for w in words:              # one artist word at a time: "Kendrick GNX", "Lamar GNX"
                if len(w) > 2:
                    add(f"{w} {album}")
        add(album)
        if names[0]:
            add(names[0], artist_only=True)
    else:
        for n in names:
            add(n, artist_only=True)
        words = artist.split()
        if len(words) > 1:
            for w in words:
                if len(w) > 2:
                    add(w, artist_only=True)
    return out[:6]


def _parse_filename_hints(filename: str) -> dict[str, Any]:
    hints: dict[str, Any] = {}
    m = _BITRATE_RE.search(filename)
    if m:
        hints["bitrate_kbps"] = int(m.group(1))
    m = _SAMPLERATE_RE.search(filename)
    if m and float(m.group(1)) in (44.1, 48, 88.2, 96, 176.4, 192):   # "320k" is a bitrate
        hints["sample_rate_hz"] = int(float(m.group(1)) * 1000)
    m = _BITDEPTH_RE.search(filename)
    if m:
        hints["bit_depth"] = int(m.group(1))
    return hints


def _ext_from_path(path: str) -> str:
    return path.rsplit(".", 1)[-1].lower() if "." in path else ""


def _availability_tier(presence: str, has_free_slot: bool | None) -> str:
    """Classify a peer's reachability for a new download request.

    "available"  — online right now and will start sending immediately.
    "queued"     — online, but every upload slot is taken; expect a wait
                   (potentially a very long or indefinite one).
    "away"       — Soulseek client marked itself away; often still reachable
                   but slower/less reliable.
    "offline"    — not connected at all; a download request will never complete.
    "unknown"    — the status lookup itself failed or timed out.
    """
    if presence == "Offline":
        return "offline"
    if has_free_slot is True:
        return "available"
    if presence == "Online":
        return "queued"
    if presence == "Away":
        return "away"
    return "unknown"


def _parse_file_result(file: dict) -> dict[str, Any]:
    """Extract audio metadata from a single slskd search file entry."""
    filename: str = file.get("filename", "")
    ext = _ext_from_path(filename)
    fmt = _EXT_FORMAT.get(ext, ext.upper())

    hints = _parse_filename_hints(filename)

    attributes: list[dict] = file.get("attributes", [])
    attr_map = {a.get("type"): a.get("value") for a in attributes}

    # slskd gives these as plain fields; older versions as an attribute list
    # (0=bitrate, 1=duration, 4=samplerate, 5=bitdepth). Guesses from the name last.
    bitrate = file.get("bitRate") or attr_map.get(0) or hints.get("bitrate_kbps")
    duration = file.get("length") or attr_map.get(1)
    sample_rate = file.get("sampleRate") or attr_map.get(4) or hints.get("sample_rate_hz")
    bit_depth = file.get("bitDepth") or attr_map.get(5) or hints.get("bit_depth")

    return {
        "format": fmt,
        "bitrate_kbps": int(bitrate) if bitrate else None,
        "duration_seconds": int(duration) if duration else None,
        "sample_rate_hz": int(sample_rate) if sample_rate else None,
        "bit_depth": int(bit_depth) if bit_depth else None,
        "file_size_bytes": file.get("size"),
        "filename": filename,
    }


def _main_artist(artist: str) -> str:
    return re.split(r"\s+(?:feat|ft|featuring|with)\b\.?", artist or "", flags=re.I)[0].strip(" .")


def _peer_order(r: SearchResult) -> tuple:
    """Best sound first, then who can send it now: a free slot, a short queue, a fast line."""
    e = r.extra
    return (-r.quality_rating, not e.get("free_slot"), e.get("queue_length") or 0, -(e.get("speed") or 0))


_TRACK_NUM_RE = re.compile(r"^\d{1,3}[.\s\-]+")
_ARTIST_STOPWORDS = frozenset({"the", "a", "an", "and", "of", "feat", "ft", "vs", "with", "by"})
# Roman numerals are common, short album titles ("III", "IV", "X"...) but far too
# generic to trust as a relevance signal on their own — "III" alone matches any
# folder that happens to contain a sequel/volume number. Still sent as part of
# the actual Soulseek query text (see search_album); only excluded from scoring.
_ROMAN_NUMERAL_WORDS = frozenset({
    "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x",
    "xi", "xii", "xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx",
})


def _artist_keywords(artist: str) -> list[str]:
    """Distinctive lowercase tokens from artist name for relevance filtering.
    Latin-only: Soulseek peers store files in Latin paths, so Cyrillic keywords
    would over-filter. Non-Latin artists return [] → artist filter skipped;
    wrong-song fallbacks are handled at the candidates level via title similarity.
    """
    words = [w for w in re.findall(r"[a-z0-9]+", artist.lower())
             if w not in _ARTIST_STOPWORDS and len(w) > 2]
    return words or re.findall(r"[a-z0-9]+", artist.lower())[:1]


def _infer_artist_title(filename: str, query_artist: str, query_track: str) -> tuple[str, str]:
    """Best-effort extraction from 'Artist - Title.ext' patterns."""
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    base = base.rsplit(".", 1)[0]  # strip extension
    base = _TRACK_NUM_RE.sub("", base).strip()  # strip leading track numbers like "12 - "
    if " - " in base:
        parts = base.split(" - ", 1)
        # discard if left side looks like a track number
        if parts[0].strip().isdigit():
            return query_artist, parts[1].strip()
        return parts[0].strip(), parts[1].strip()
    return query_artist, query_track or base


_mb_client = None


async def _artist_variants(artist: str) -> list[str]:
    """MusicBrainz spellings of the artist (see MBSearchClient.artist_name_variants);
    never lets a MusicBrainz problem stop a Soulseek search."""
    global _mb_client
    if not artist.strip():
        return []
    try:
        if _mb_client is None:
            from search.musicbrainz import MBSearchClient
            _mb_client = MBSearchClient()
        variants = await asyncio.wait_for(_mb_client.artist_name_variants(artist), timeout=8)
        if variants:
            logger.info("Artist %r is also filed as %s", artist, variants)
        return variants
    except Exception as exc:
        logger.info("No artist variants for %r: %s", artist, exc)
        return []


_search_sem = asyncio.Semaphore(1)  # slskd rejects concurrent searches with 409


class SoulseekSearcher:
    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._searches_cleared = False

    async def _delete_all_searches(self, session: aiohttp.ClientSession | None = None) -> None:
        s = session or self._get_session()
        try:
            async with s.get(config.slskd.endpoint("/searches")) as resp:
                if resp.ok:
                    for item in (await resp.json() or []):
                        sid = item.get("id")
                        if sid:
                            try:
                                await s.delete(config.slskd.endpoint(f"/searches/{sid}"))
                            except Exception:
                                pass
        except Exception:
            pass

    async def _clear_stale_searches(self) -> None:
        if self._searches_cleared:
            return
        self._searches_cleared = True
        await self._delete_all_searches()

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {"X-API-Key": config.slskd.api_key}
            self._session = aiohttp.ClientSession(
                base_url=config.slskd.url,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=config.search.soulseek_search_timeout_seconds + 5),
                connector=aiohttp.TCPConnector(ssl=False),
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
        expected_duration_s: int | None = None,
    ) -> list[SearchResult]:
        if not (track or artist):
            return []
        await self._clear_stale_searches()
        session = self._get_session()

        # "Artist Title" first: every answer is about this song. The title alone
        # comes second, for files that carry no artist name and for artists the
        # server doesn't search by; a common title ("Lost", "Moonlight") fills
        # up with other people's songs, so it needs a much higher file limit.
        # "A feat. B" is rarely all in the file name: the main artist is enough.
        main = _main_artist(artist)
        queries = ([(f"{main} {track}", config.search.max_results_per_source, 16.0)] if artist and track else [])
        queries.append((track or artist, 5000, 12.0))
        responses: list[dict] = []
        results: list[SearchResult] = []
        async with _search_sem:
            for query, file_limit, wait in queries:
                responses += await self._run_query(session, query, file_limit, wait)
                results = self._parse_responses(responses, artist, track, album, expected_duration_s)
                if not results and expected_duration_s:
                    # The reference may be another edit of the song: any length is better than none.
                    results = self._parse_responses(responses, artist, track, album)
                if len(results) >= 4:
                    break
        return results

    async def _run_query(self, session: aiohttp.ClientSession, query: str,
                         file_limit: int, wait: float) -> list[dict]:
        """One slskd search: submit, wait (at most `wait` s; what came by then counts), fetch."""
        search_id: str | None = None
        try:
            search_id = await self._submit_search(session, query, file_limit=file_limit, timeout_ms=6000)
            if not search_id:
                return []
            expected = await self._wait_for_completion(session, search_id, wait)
            if expected < 0:
                # Still going: answers can only be read once it ends, so end it.
                async with session.put(config.slskd.endpoint(f"/searches/{search_id}")):
                    pass
                expected = -expected
            responses: list[dict] = []
            # slskd says "Completed" a moment before the answers can be read.
            for _ in range(6):
                async with session.get(config.slskd.endpoint(f"/searches/{search_id}/responses")) as resp:
                    resp.raise_for_status()
                    responses = await resp.json() or []
                if responses or not expected:
                    break
                await asyncio.sleep(0.5)
            logger.info("slskd responses for '%s': %d peers", query, len(responses))
            return responses
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            logger.error("Soulseek API error: %s", exc)
            return []
        finally:
            if search_id:
                try:
                    await session.delete(config.slskd.endpoint(f"/searches/{search_id}"))
                except Exception:
                    pass

    async def _wait_for_completion(self, session: aiohttp.ClientSession, search_id: str,
                                   wait: float | None = None) -> int:
        """Returns how many peers slskd says have answered, negative if it was still searching."""
        answered = 0
        deadline = asyncio.get_running_loop().time() + (wait or config.search.soulseek_search_timeout_seconds)
        while asyncio.get_running_loop().time() < deadline:
            try:
                async with session.get(config.slskd.endpoint(f"/searches/{search_id}")) as resp:
                    resp.raise_for_status()
                    data = await resp.json()
                    raw_state = data.get("state")
                    answered = data.get("responseCount") or 0
                    logger.debug("slskd search state: %r", raw_state)
                    if _search_done(raw_state):
                        return answered
            except aiohttp.ClientError:
                return answered
            await asyncio.sleep(0.5)
        return -max(answered, 1)

    def _parse_responses(
        self,
        responses: list[dict],
        query_artist: str,
        query_track: str,
        query_album: str,
        expected_duration_s: int | None = None,
    ) -> list[SearchResult]:
        results: list[SearchResult] = []
        seen: set[str] = set()

        total_files = sum(len(p.get("files", [])) for p in responses)
        logger.info(
            "Parsing %d peers / %d files for '%s - %s'",
            len(responses), total_files, query_artist, query_track,
        )

        skipped_ext = skipped_remix = skipped_dedup = skipped_duration = skipped_relevance = 0
        # Most of the main artist's name must be there: "Paul" alone is not "Swimming Paul".
        artist_kws = _artist_keywords(_main_artist(query_artist)) if query_artist else []
        _DUR_TOLERANCE = 15
        copies: dict[tuple, list[SearchResult]] = {}
        best: dict[tuple, SearchResult] = {}  # (title_lower, artist_lower, fmt) → best result

        for peer in responses:
            username: str = peer.get("username", "")
            for file in peer.get("files", []):
                filename: str = file.get("filename", "")
                if not filename:
                    continue

                parsed = _parse_file_result(file)
                ext = _ext_from_path(filename)
                if ext not in _EXT_FORMAT:
                    skipped_ext += 1
                    continue  # skip non-audio

                dedup_key = f"{username}:{filename}"
                if dedup_key in seen:
                    skipped_dedup += 1
                    continue
                seen.add(dedup_key)

                # Artist relevance filter: require artist keywords in the folder path or
                # the inferred "Artist - Title" prefix — NOT the full filename, so that
                # "Stardust Kids (David Bowie vs. MGMT).flac" doesn't pass an MGMT filter.
                if artist_kws:
                    _parts = filename.replace("\\", "/").rsplit("/", 1)
                    folder_lower = _parts[0].lower() if len(_parts) > 1 else ""
                    inferred_artist, _ = _infer_artist_title(filename, "", "")
                    inferred_lower = inferred_artist.lower()
                    hits = sum(kw in folder_lower or kw in inferred_lower for kw in artist_kws)
                    if hits < 0.6 * len(artist_kws):
                        skipped_relevance += 1
                        continue

                # Skip remixes/edits unless the original query requests one
                _REMIX_WORDS = ("remix", " edit", "bootleg", "rework", "extended", "mashup")
                query_is_remix = any(w in (query_track or "").lower() for w in _REMIX_WORDS)
                if not query_is_remix and query_track:  # only filter remixes for specific-track searches
                    fname_lower = filename.lower()
                    if any(w in fname_lower for w in _REMIX_WORDS):
                        skipped_remix += 1
                        continue

                # Filter by duration if we have a reference (skip files >15s off)
                if expected_duration_s and parsed["duration_seconds"]:
                    diff = abs(parsed["duration_seconds"] - expected_duration_s)
                    if diff > _DUR_TOLERANCE:
                        skipped_duration += 1
                        continue

                artist, title = _infer_artist_title(filename, query_artist, query_track)
                quality = rate_quality(
                    parsed["format"],
                    parsed["bitrate_kbps"],
                    parsed["sample_rate_hz"],
                    parsed["bit_depth"],
                )

                result = SearchResult(
                    source="soulseek",
                    source_id=f"{username}/{filename}",
                    title=title,
                    artist=artist,
                    album=query_album,
                    format=parsed["format"],
                    bitrate_kbps=parsed["bitrate_kbps"],
                    sample_rate_hz=parsed["sample_rate_hz"],
                    bit_depth=parsed["bit_depth"],
                    duration_seconds=parsed["duration_seconds"],
                    file_size_bytes=parsed["file_size_bytes"],
                    quality_rating=quality,
                    download_url=f"soulseek://{username}/{filename}",
                    extra={"username": username, "remote_path": filename,
                           "free_slot": bool(peer.get("hasFreeUploadSlot")),
                           "availability": "available" if peer.get("hasFreeUploadSlot") else "queued",
                           "queue_length": peer.get("queueLength") or 0,
                           "speed": peer.get("uploadSpeed") or 0},
                )
                # Keep best result per (title, artist, format, ~10MB size bucket).
                # Different size buckets = different remasters/encodes of the same song.
                fmt_lower = (parsed["format"] or "").lower()
                size_bucket = (parsed["file_size_bytes"] or 0) // (10 * 1024 * 1024)
                dedup_key = (title.lower(), artist.lower(), fmt_lower, size_bucket)
                existing = best.get(dedup_key)
                if existing is None or _peer_order(result) < _peer_order(existing):
                    best[dedup_key] = result
                # The same file at other peers: somewhere to turn when this one fails.
                copies.setdefault(dedup_key, []).append(result)

        results = list(best.values())
        for key, r in best.items():
            r.extra["others"] = [
                {"download_url": c.download_url, "source_id": c.source_id, "bitrate_kbps": c.bitrate_kbps,
                 "quality_rating": c.quality_rating, "file_size_bytes": c.file_size_bytes}
                for c in sorted(copies[key], key=_peer_order)
                if c.extra["username"] != r.extra["username"] and c.quality_rating >= r.quality_rating][:5]
        logger.info(
            "Parse done '%s - %s': %d results (skipped ext=%d relevance=%d remix=%d dedup=%d duration=%d)",
            query_artist, query_track, len(results),
            skipped_ext, skipped_relevance, skipped_remix, skipped_dedup, skipped_duration,
        )
        return results

    async def _submit_search(
        self, session: aiohttp.ClientSession, query: str, *, file_limit: int, timeout_ms: int,
    ) -> str | None:
        """POST a search to slskd, retrying while it is busy (409). Returns the search id."""
        for attempt in range(5):
            async with session.post(
                config.slskd.endpoint("/searches"),
                json={
                    "searchText": query,
                    "fileLimit": file_limit,
                    "responseLimit": 100,
                    "filterResponses": False,
                    "searchTimeout": timeout_ms,
                },
            ) as resp:
                if resp.status == 409:
                    await self._delete_all_searches(session)
                    await asyncio.sleep(5 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = await resp.json()
                return data.get("id")
        logger.warning("slskd 409 after all retries: %s", query)
        return None

    async def search_polling(
        self,
        *,
        artist: str = "",
        album: str = "",
        track: str = "",
        expected_duration_s: int | None = None,
        poll_interval: float = 2.5,
    ):
        """Async generator that yields full deduplicated result lists as slskd accumulates peers.

        Each yield is a complete list (replace, don't append). Stops when slskd marks the search
        done or the soulseek_search_timeout_seconds deadline is reached.

        With a track title the query is artist + title, then the title alone.
        Without one it is artist + album, and if that draws no peers at all — typically an
        artist name on the server's excluded-phrases list — the shorter
        variants from _album_queries are tried in turn.
        """
        if track:
            main = _main_artist(artist)
            queries = [f"{main} {track}", track] if main else [track]
        else:
            queries = [q for q, _ in _album_queries(artist, album, await _artist_variants(artist))]
        if not queries:
            return

        await self._clear_stale_searches()
        session = self._get_session()

        async with _search_sem:
            for qi, query in enumerate(queries):
                search_id: str | None = None
                got_any = False
                try:
                    search_id = await self._submit_search(
                        session, query, file_limit=config.search.max_results_per_source, timeout_ms=8000,
                    )
                    if not search_id:
                        return

                    deadline = asyncio.get_running_loop().time() + config.search.soulseek_search_timeout_seconds
                    last_peer_count = -1
                    avail_cache: dict[str, dict] = {}  # username -> lookup result, across the whole search

                    while True:
                        is_done = asyncio.get_running_loop().time() >= deadline
                        if not is_done:
                            try:
                                async with session.get(config.slskd.endpoint(f"/searches/{search_id}")) as resp:
                                    resp.raise_for_status()
                                    d = await resp.json()
                                    is_done = _search_done(d.get("state"))
                            except aiohttp.ClientError:
                                is_done = True

                        try:
                            async with session.get(config.slskd.endpoint(f"/searches/{search_id}/responses")) as resp:
                                resp.raise_for_status()
                                responses = await resp.json() or []
                        except aiohttp.ClientError:
                            responses = []

                        peer_count = len(responses)
                        logger.info("slskd stream poll '%s': %d peers done=%s", query, peer_count, is_done)

                        if peer_count != last_peer_count or is_done:
                            last_peer_count = peer_count
                            if responses:
                                batch = self._parse_responses(responses, artist, track, album, expected_duration_s)
                                got_any = got_any or bool(batch)
                                # Only look up peers we haven't already checked this
                                # search — usernames accumulate across polls, so
                                # later batches mostly hit the cache.
                                new_usernames = {
                                    r.extra.get("username") for r in batch
                                    if r.extra.get("username") and r.extra["username"] not in avail_cache
                                }
                                if new_usernames:
                                    avail_cache.update(await self._lookup_availability(new_usernames))
                                for r in batch:
                                    info = avail_cache.get(r.extra.get("username"))
                                    if info:
                                        r.extra["availability"] = info["availability"]
                                        r.extra["queue_length"] = info["queue_length"]
                                yield batch

                        if is_done:
                            break

                        await asyncio.sleep(poll_interval)

                finally:
                    if search_id:
                        try:
                            await session.delete(config.slskd.endpoint(f"/searches/{search_id}"))
                        except Exception:
                            pass

                if got_any:
                    return
                if qi + 1 < len(queries):
                    logger.info("slskd: nothing for '%s', trying '%s'", query, queries[qi + 1])

    async def search_album(
        self,
        *,
        artist: str = "",
        album: str = "",
    ) -> list[dict]:
        """Search Soulseek for a complete album. Returns folders ranked by quality + completeness.

        Tries the query variants from _album_queries until one yields matching
        folders (see there for why "Artist Album" alone is not enough).
        """
        if is_various(artist):
            artist = ""
        variants = await _artist_variants(artist)
        queries = _album_queries(artist, album, variants)
        if not queries:
            return []

        await self._clear_stale_searches()
        session = self._get_session()
        folders: list[dict] = []

        async with _search_sem:
            for qi, (query, artist_only) in enumerate(queries):
                search_id: str | None = None
                responses: list[dict] = []
                try:
                    # A query nobody answers waits out the whole timeout, so the
                    # fallbacks get a shorter one.
                    search_id = await self._submit_search(
                        session, query, file_limit=2000, timeout_ms=12000 if qi == 0 else 7000,
                    )
                    if not search_id:
                        return []

                    await self._wait_for_completion(session, search_id)

                    async with session.get(config.slskd.endpoint(f"/searches/{search_id}/responses")) as resp:
                        resp.raise_for_status()
                        responses = await resp.json() or []
                        logger.info("Album search '%s': %d peers", query, len(responses))

                except aiohttp.ClientError as exc:
                    logger.error("Soulseek album search error: %s", exc)
                    return []
                finally:
                    if search_id:
                        try:
                            await session.delete(config.slskd.endpoint(f"/searches/{search_id}"))
                        except Exception:
                            pass

                # The query may have left out (part of) the artist name, so the
                # artist must then be confirmed locally — otherwise "Greatest
                # Hits" alone would match everybody's (see _group_by_folder).
                q_fold = _fold(query)
                artist_in_query = any(
                    all(w in q_fold for w in _words(n, 1)) for n in [artist, *variants] if n.strip()
                )
                folders = self._group_by_folder(
                    responses, artist=artist, album=album, variants=variants,
                    require_artist=not artist_in_query, require_album=artist_only,
                )
                if folders:
                    break

        return await self._enrich_peer_availability(folders)

    async def _lookup_availability(self, usernames: set[str]) -> dict[str, dict]:
        """Live presence/upload-slot info per peer, so the UI can show whether
        a source is actually reachable before the user picks it — rather than
        finding out 15 minutes into a stuck download. Shared by the album-peer
        view and (per-batch, with caching) track search."""
        session = self._get_session()

        async def _status(username: str) -> str:
            try:
                async with asyncio.timeout(8):
                    async with session.get(config.slskd.endpoint(f"/users/{username}/status")) as resp:
                        if resp.ok:
                            return (await resp.json()).get("presence", "Unknown")
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            return "Unknown"

        async def _info(username: str) -> tuple[bool | None, int | None]:
            try:
                async with asyncio.timeout(8):
                    async with session.get(config.slskd.endpoint(f"/users/{username}/info")) as resp:
                        if resp.ok:
                            info = await resp.json()
                            return info.get("hasFreeUploadSlot"), info.get("queueLength")
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            return None, None

        async def _lookup(username: str) -> tuple[str, dict]:
            # status + info are independent slskd calls — run concurrently so a slow
            # peer costs one timeout window, not two, on top of the search itself.
            presence, (has_free_slot, queue_length) = await asyncio.gather(
                _status(username), _info(username)
            )
            return username, {
                "presence": presence,
                "has_free_slot": has_free_slot,
                "queue_length": queue_length,
                "availability": _availability_tier(presence, has_free_slot),
            }

        results = await asyncio.gather(*(_lookup(u) for u in usernames), return_exceptions=True)
        return dict(r for r in results if not isinstance(r, BaseException))

    async def _enrich_peer_availability(self, folders: list[dict]) -> list[dict]:
        usernames = {f["username"] for f in folders}
        by_user = await self._lookup_availability(usernames)
        unknown = {
            "presence": "Unknown", "has_free_slot": None,
            "queue_length": None, "availability": "unknown",
        }
        for f in folders:
            f.update(by_user.get(f["username"], unknown))
        return folders

    def _group_by_folder(
        self, responses: list[dict], *, artist: str, album: str, require_artist: bool = False,
        variants: list[str] | None = None, require_album: bool = False,
    ) -> list[dict]:
        """Group search results by (username, folder) and rank by completeness + quality."""
        folders: dict[tuple[str, str], dict] = {}

        for peer in responses:
            username: str = peer.get("username", "")
            for file in peer.get("files", []):
                filename: str = file.get("filename", "")
                if not filename:
                    continue
                ext = _ext_from_path(filename)
                if ext not in _EXT_FORMAT:
                    continue

                folder = filename.replace("\\", "/").rsplit("/", 1)[0]
                key = (username, folder)
                if key not in folders:
                    folders[key] = {"username": username, "folder": folder, "files": []}

                parsed = _parse_file_result(file)
                quality = rate_quality(
                    parsed["format"], parsed["bitrate_kbps"],
                    parsed["sample_rate_hz"], parsed["bit_depth"],
                )
                size_bytes = file.get("size")
                folders[key]["files"].append({
                    "filename": filename,
                    "size": size_bytes,
                    "size_mb": format_size_mb(size_bytes),
                    "format": parsed["format"],
                    "bitrate_kbps": parsed["bitrate_kbps"],
                    "sample_rate_hz": parsed["sample_rate_hz"],
                    "bit_depth": parsed["bit_depth"],
                    "duration_seconds": parsed["duration_seconds"],
                    "quality_rating": quality,
                    "quality_label": quality_label(
                        parsed["format"], parsed["bitrate_kbps"],
                        parsed["sample_rate_hz"], parsed["bit_depth"],
                    ),
                })

        album_words = [w for w in _words(album) if w not in _ROMAN_NUMERAL_WORDS]
        album_bare = " ".join(_words(album, 1))
        # Every spelling of the artist counts ("Skryabin", "Скрябін", "Скрябiн").
        artist_kws = sorted({
            w for n in [artist, *(variants or [])] if n.strip()
            for w in _words(n) if w not in _ARTIST_STOPWORDS
        })
        has_query_terms = bool(album_words or artist_kws)
        results = []

        for (username, folder), data in folders.items():
            files = data["files"]
            if len(files) < 2:
                continue

            folder_f = _fold(folder)
            folder_name = folder.rsplit("/", 1)[-1] or folder
            album_hits = sum(1 for w in album_words if w in folder_f)
            artist_hit = any(w in folder_f for w in artist_kws)
            # The folder is named exactly after the album, give or take a year
            # and tags: "1995 - Птахи" for "Птахи".
            exact_album = bool(album_bare) and _bare_album_name(folder_name) == album_bare
            relevance = 2 * album_hits + (1 if artist_hit else 0) + (2 if exact_album else 0)

            # Keywords to check against but zero matches: this folder is almost
            # certainly unrelated, regardless of how good its quality/track count
            # looks — drop it rather than let those inflate the score past a
            # real match.
            if has_query_terms and relevance == 0:
                continue
            # Artist-only query: its results are the artist's whole collection,
            # so the album itself has to be in the folder name.
            if require_album and album_words and not (exact_album or album_hits == len(album_words)):
                continue
            # The query left the artist out: confirm it from the path — or
            # accept a folder named exactly after the album (some peers keep
            # "Дискографія/1995 - Птахи" with no artist anywhere), ranked lower.
            artist_unverified = False
            if require_artist and artist_kws and not artist_hit:
                if not exact_album:
                    continue
                artist_unverified = True

            avg_quality = sum(f["quality_rating"] for f in files) / len(files)
            flac_count = sum(1 for f in files if "FLAC" in (f["format"] or "").upper())
            flac_ratio = flac_count / len(files)

            score = relevance * 10 + avg_quality * 5 + flac_ratio * 15 + min(len(files), 20)
            if artist_unverified:
                score -= 25

            results.append({
                "username": username,
                "folder": folder,
                "folder_name": folder_name,
                "track_count": len(files),
                "avg_quality": round(avg_quality, 1),
                "best_format": "FLAC" if flac_ratio > 0.5 else "MP3",
                "files": sorted(files, key=lambda f: f["filename"]),
                "score": round(score, 1),
                "artist_unverified": artist_unverified,
            })

        results.sort(key=lambda r: -r["score"])
        return results[:10]

    async def browse_user(self, username: str, timeout: float = 60) -> list[dict]:
        """Browse a user's shares via slskd.
        Returns list of {directory, files} dicts where files have filename/size/format etc.
        """
        session = self._get_session()
        # Initiate browse (POST). 405 means browse already in progress — skip straight to polling.
        try:
            async with session.post(config.slskd.endpoint(f"/users/{username}/browse")) as resp:
                if not resp.ok and resp.status != 405:
                    body = await resp.text()
                    logger.warning("Browse %s: HTTP %d — %s", username, resp.status, body[:200])
                    if resp.status not in (409, 429):  # 409/429 = already browsing, still poll
                        return []
        except aiohttp.ClientError as exc:
            logger.error("Browse start error for %s: %s", username, exc)
            return []

        # Poll until the browse completes
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            # The first browse of someone fetches their whole share list from
            # them, which takes longer than the session's search timeout: the
            # page used to show an error and only a reload (slskd had it by
            # then) worked.
            left = max(5.0, deadline - asyncio.get_running_loop().time())
            try:
                async with session.get(config.slskd.endpoint(f"/users/{username}/browse"),
                                       timeout=aiohttp.ClientTimeout(total=left)) as resp:
                    if not resp.ok:
                        await asyncio.sleep(2)
                        continue
                    data = await resp.json()
                    logger.debug("Browse %s poll: type=%s keys=%s",
                                 username, type(data).__name__,
                                 list(data.keys()) if isinstance(data, dict) else "n/a")
                    if isinstance(data, list) and data:
                        # slskd v0.x: returns a list of directory dicts directly
                        logger.info("Browse %s: got %d dirs (list)", username, len(data))
                        return self._parse_browse_dirs(data)
                    if isinstance(data, dict):
                        # slskd v1.x: {"directories": [...], "isComplete": bool, ...}
                        dirs = (data.get("directories")
                                or data.get("Directories")
                                or [])
                        is_done = (data.get("isComplete")
                                   or data.get("IsComplete")
                                   or data.get("hasFreeUploadSlot") is not None)
                        if dirs:
                            logger.info("Browse %s: got %d dirs (dict, done=%s)",
                                        username, len(dirs), is_done)
                            return self._parse_browse_dirs(dirs)
                        if is_done:
                            # Complete but no dirs — user has no shares
                            logger.info("Browse %s: complete but empty", username)
                            return []
            except asyncio.TimeoutError:
                continue
            except aiohttp.ClientError as exc:
                logger.error("Browse poll error for %s: %s", username, exc)
                break
            await asyncio.sleep(2)

        logger.warning("Browse %s timed out after %.0fs", username, timeout)
        return []

    def _parse_browse_dirs(self, dirs: list[dict]) -> list[dict]:
        """Normalise slskd browse response into [{directory, file_count, files}]."""
        result = []
        for d in dirs:
            if not isinstance(d, dict):
                continue
            dir_name: str = d.get("name") or d.get("directoryName") or ""
            raw_files: list = d.get("files") or []
            files = []
            for f in raw_files:
                if not isinstance(f, dict):
                    continue
                fname = f.get("filename") or f.get("name") or ""
                if not fname:
                    # slskd browse sometimes gives just the file basename inside a dir entry
                    continue
                # If filename is just a basename (no path separator), prepend dir
                if "/" not in fname and "\\" not in fname and dir_name:
                    fname = dir_name + "\\" + fname
                ext = _ext_from_path(fname)
                if ext not in _EXT_FORMAT:
                    continue
                parsed = _parse_file_result({**f, "filename": fname})
                quality = rate_quality(
                    parsed["format"], parsed["bitrate_kbps"],
                    parsed["sample_rate_hz"], parsed["bit_depth"],
                )
                size_bytes = f.get("size")
                files.append({
                    "filename": fname,
                    "size": size_bytes,
                    "size_mb": format_size_mb(size_bytes),
                    "format": parsed["format"],
                    "bitrate_kbps": parsed["bitrate_kbps"],
                    "sample_rate_hz": parsed["sample_rate_hz"],
                    "bit_depth": parsed["bit_depth"],
                    "duration_seconds": parsed["duration_seconds"],
                    "quality_rating": quality,
                    "quality_label": quality_label(
                        parsed["format"], parsed["bitrate_kbps"],
                        parsed["sample_rate_hz"], parsed["bit_depth"],
                    ),
                })
            if files:
                result.append({
                    "directory": dir_name,
                    "file_count": len(files),
                    "files": sorted(files, key=lambda x: x["filename"]),
                })
        return result

    @staticmethod
    def find_album_dir(
        browse_result: list[dict],
        album: str,
        artist: str = "",
    ) -> dict | None:
        """Find the best-matching directory for an album in browse results using fuzzy matching.

        People name folders in many ways: 'Artist - Album', 'Album (Year)', '[FLAC] Album', etc.
        We score each directory by how many tokens from the album/artist name appear in it.
        """
        if not browse_result:
            return None

        album_tokens = set(re.findall(r"[a-z0-9]+", album.lower())) - {"the", "a", "an", "of"}
        artist_tokens = set(re.findall(r"[a-z0-9]+", artist.lower())) - {"the", "a", "an", "of"} if artist else set()

        best: dict | None = None
        best_score = -1

        for entry in browse_result:
            if entry.get("file_count", 0) < 2:
                continue
            dir_lower = entry["directory"].lower().replace("\\", "/")
            # Score: album token matches are weighted more than artist token matches
            score = sum(2 for t in album_tokens if t in dir_lower and len(t) > 2)
            score += sum(1 for t in artist_tokens if t in dir_lower and len(t) > 2)
            if score > best_score:
                best_score = score
                best = entry

        # Require at least one album token match to avoid returning a completely unrelated folder
        if best_score < 2:
            return None
        return best

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
