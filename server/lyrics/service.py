"""Find, choose, store and serve lyrics for library tracks.

Source order (also the tie-break between equally good fits):
    1. local      — .lrc next to the file, or lyrics embedded in its tags
    2. soulseek   — sibling .lrc from the peer we downloaded from, or a search
    3. lrclib     — lrclib.net

A candidate is only as good as its fit to OUR file (lyrics/sync.py): an exact
LRCLIB match beats an unverifiable Soulseek file. The Soulseek search is slow
(~10 s) and shares slskd's single search slot with the user's own searches, so
it only runs when local + LRCLIB have not already produced an exact fit.
"""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import aiohttp

from database import get_conn
from lyrics.lrc import parse
from lyrics.sources import SOURCE_ORDER, Candidate, lrclib_candidates, local_candidates
from lyrics.sync import Fit, apply, fit

logger = logging.getLogger(__name__)

_RETRY_DAYS = {"none": 14, "plain": 30, "approx": 30, "instrumental": 90}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _file_duration(path: str, fallback: float | None) -> float | None:
    try:
        from mutagen import File as MFile
        f = MFile(path)
        if f is not None and f.info and f.info.length:
            return float(f.info.length)
    except Exception:
        pass
    return float(fallback) if fallback else None


_INSTRUMENTAL_TEXT = {"instrumental", "instrumentalno", "инструментал", "інструментал", ""}


def _is_instrumental(c: Candidate) -> bool:
    if c.instrumental:
        return True
    words = re.sub(r"[^\w]+", " ", c.lyrics.plain.lower()).strip()
    return len(words) < 40 and words.replace(" ", "") in _INSTRUMENTAL_TEXT


def choose(cands: list[Candidate], local_duration: float | None) -> tuple[Candidate | None, Fit]:
    best: tuple[Candidate | None, Fit] = (None, Fit("none"))
    best_key = (0, -99)
    for c in cands:
        if _is_instrumental(c):
            continue
        f = fit(c.lyrics, c.ref_duration, local_duration)
        key = (f.rank, -SOURCE_ORDER.get(c.source, 9))
        if key > best_key:
            best, best_key = (c, f), key
    return best


# ── DB ───────────────────────────────────────────────────────────────────────

def get_row(beets_id: int) -> dict | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM lyrics WHERE beets_id=?", (beets_id,)).fetchone()


def delete_row(beets_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM lyrics WHERE beets_id=?", (beets_id,))


def set_user_offset(beets_id: int, offset_ms: int) -> bool:
    offset_ms = max(-30000, min(30000, int(offset_ms)))
    with get_conn() as conn:
        return conn.execute("UPDATE lyrics SET user_offset_ms=? WHERE beets_id=?",
                            (offset_ms, beets_id)).rowcount > 0


def _save(beets_id: int, path: str, local_duration: float | None, tried: list[str],
          cand: Candidate | None, f: Fit, instrumental: Candidate | None = None) -> dict:
    if cand is None:
        status = "instrumental" if instrumental else "none"
        source = instrumental.source if instrumental else "none"
        row = dict(source=source, source_ref=instrumental.ref if instrumental else None, raw=None,
                   sync_status=status, ref_duration=None, scale=1.0, offset_ms=0)
    else:
        status = f.status
        row = dict(source=cand.source, source_ref=cand.ref, raw=cand.raw, sync_status=status,
                   ref_duration=cand.ref_duration, scale=f.scale, offset_ms=f.offset_ms)
    days = _RETRY_DAYS.get(status)
    retry = _iso(_now() + timedelta(days=days)) if days else None
    with get_conn() as conn:
        prev = conn.execute("SELECT source_ref, user_offset_ms FROM lyrics WHERE beets_id=?",
                            (beets_id,)).fetchone()
        # A listener's nudge belongs to the exact lyrics it was made against.
        user_off = prev["user_offset_ms"] if prev and prev["source_ref"] == row["source_ref"] else 0
        conn.execute(
            """INSERT OR REPLACE INTO lyrics
               (beets_id, path, source, source_ref, raw, sync_status, ref_duration, local_duration,
                scale, offset_ms, user_offset_ms, tried, fetched_at, retry_after)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (beets_id, path, row["source"], row["source_ref"], row["raw"], row["sync_status"],
             row["ref_duration"], local_duration, row["scale"], row["offset_ms"], user_off,
             ",".join(tried), _iso(_now()), retry),
        )
    return get_row(beets_id)


def payload(row: dict | None) -> dict:
    """What the player gets: lines with timestamps already corrected for our
    file. user_offset_ms is sent separately so the UI can nudge it live."""
    if not row:
        return {"status": "none"}
    base = {
        "status": "ready" if row["raw"] else row["sync_status"],
        "source": row["source"],
        "sync_status": row["sync_status"],
        "user_offset_ms": row["user_offset_ms"],
        "ref_duration": row["ref_duration"],
        "local_duration": row["local_duration"],
    }
    if not row["raw"]:
        return {**base, "synced": False, "lines": []}
    lyr = parse(row["raw"])
    synced = lyr.synced and row["sync_status"] in ("exact", "adjusted", "approx")
    if synced:
        lines = apply(lyr.lines, Fit(row["sync_status"], row["offset_ms"], row["scale"]))
    else:
        lines = [{"text": t} for t in lyr.plain.split("\n")]
    return {**base, "synced": synced, "lines": lines}


# ── Service ──────────────────────────────────────────────────────────────────

class LyricsService:
    def __init__(self, beets_getter) -> None:
        self._beets = beets_getter
        self._http: aiohttp.ClientSession | None = None
        self._slsk = None
        self._inflight: dict[int, asyncio.Task] = {}
        self._slsk_sem = asyncio.Semaphore(1)
        self.backfill_state: dict = {"running": False}

    def _session(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession()
        return self._http

    def _soulseek(self):
        if self._slsk is None:
            from lyrics.slsk import SoulseekLyrics
            self._slsk = SoulseekLyrics()
        return self._slsk

    def is_searching(self, beets_id: int) -> bool:
        t = self._inflight.get(beets_id)
        return bool(t and not t.done())

    def needs_lookup(self, row: dict | None) -> bool:
        if row is None:
            return True
        # Filled without Soulseek (backfill, after a download) and not exact:
        # the first time someone opens the lyrics, try Soulseek too.
        if row["sync_status"] not in ("exact", "instrumental") and \
                "soulseek" not in (row.get("tried") or "").split(","):
            return True
        ra = row.get("retry_after")
        return bool(ra and ra <= _iso(_now()))

    def start_lookup(self, beets_id: int, *, soulseek: bool = True, force: bool = False,
                     extra: list[Candidate] | None = None) -> asyncio.Task:
        """Must be called on the event loop. Joins a lookup already running."""
        t = self._inflight.get(beets_id)
        if t and not t.done():
            return t
        t = asyncio.ensure_future(self._lookup(beets_id, soulseek=soulseek, force=force, extra=extra))
        self._inflight[beets_id] = t
        t.add_done_callback(lambda _t: self._inflight.pop(beets_id, None)
                            if self._inflight.get(beets_id) is _t else None)
        return t

    async def _lookup(self, beets_id: int, *, soulseek: bool, force: bool,
                      extra: list[Candidate] | None) -> dict | None:
        try:
            return await self._lookup_inner(beets_id, soulseek=soulseek, force=force, extra=extra)
        except Exception:
            logger.exception("Lyrics lookup failed for %s", beets_id)
            return None

    async def _lookup_inner(self, beets_id: int, *, soulseek: bool, force: bool,
                            extra: list[Candidate] | None) -> dict | None:
        song = self._beets().get_song(beets_id)
        if not song or not song.get("path"):
            return None
        path = song["path"]
        if not force:
            row = get_row(beets_id)
            if row and not self.needs_lookup(row):
                return row
        local_dur = await asyncio.to_thread(_file_duration, path, song.get("duration"))
        artist, title, album = song.get("artist", ""), song.get("title", ""), song.get("album", "")

        tried = ["local"]
        cands: list[Candidate] = list(extra or [])
        if extra:
            tried.append("soulseek_sibling")
        cands += await asyncio.to_thread(local_candidates, path, local_dur)
        best, f = choose(cands, local_dur)

        lrclib: list[Candidate] = []
        if f.rank < 4 and title:
            tried.append("lrclib")
            lrclib = await lrclib_candidates(self._session(), artist, title, album, local_dur)
            cands += lrclib
            best, f = choose(cands, local_dur)

        if soulseek and f.rank < 4 and title:
            tried.append("soulseek")
            try:
                async with self._slsk_sem:
                    cands += await self._soulseek().search(artist, title, album, local_dur)
            except Exception:
                logger.exception("Lyrics soulseek search failed for %s", beets_id)
            best, f = choose(cands, local_dur)

        instrumental = None
        if best is None:
            instrumental = next((c for c in cands if _is_instrumental(c) and (
                not c.ref_duration or not local_dur or abs(c.ref_duration - local_dur) <= 5)), None)
        row = _save(beets_id, path, local_dur, tried, best, f, instrumental)
        logger.info("Lyrics %s '%s - %s': %s via %s (Δ=%s)", beets_id, artist, title,
                    row["sync_status"], row["source"],
                    f"{f.delta_s:+.1f}s" if f.delta_s is not None else "—")
        return row

    async def after_download(self, beets_id: int, download_url: str) -> None:
        """Right after a download lands in the library: try the peer's sibling
        .lrc, then local/LRCLIB. No Soulseek search here — an album download
        would otherwise queue a dozen searches ahead of the user's own."""
        extra: list[Candidate] = []
        if download_url.startswith("soulseek://"):
            user, _, remote = download_url[len("soulseek://"):].partition("/")
            if user and remote:
                try:
                    c = await self._soulseek().sibling(user, remote)
                    if c:
                        extra.append(c)
                except Exception:
                    logger.exception("Sibling lyrics fetch failed for %s", beets_id)
        await self.start_lookup(beets_id, soulseek=False, force=True, extra=extra)

    async def backfill(self, ids: list[int], *, soulseek: bool) -> None:
        st = self.backfill_state = {"running": True, "total": len(ids), "done": 0,
                                    "synced": 0, "plain": 0, "none": 0, "soulseek": soulseek}
        try:
            for bid in ids:
                row = await self.start_lookup(bid, soulseek=soulseek)
                s = (row or {}).get("sync_status", "none")
                key = "synced" if s in ("exact", "adjusted", "approx") else ("plain" if s == "plain" else "none")
                st[key] += 1
                st["done"] += 1
                await asyncio.sleep(1.0)   # be gentle with LRCLIB
        finally:
            st["running"] = False

    def ids_needing_lookup(self) -> list[int]:
        from beets_library import _conn
        with _conn() as bconn:
            all_ids = [r["id"] for r in bconn.execute("SELECT id FROM items ORDER BY id")]
        now = _iso(_now())
        with get_conn() as conn:
            done = {r["beets_id"] for r in conn.execute(
                "SELECT beets_id FROM lyrics WHERE retry_after IS NULL OR retry_after > ?", (now,))}
        return [i for i in all_ids if i not in done]

    async def close(self) -> None:
        if self._http and not self._http.closed:
            await self._http.close()
        if self._slsk:
            await self._slsk.close()
