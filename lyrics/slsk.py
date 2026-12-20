"""Lyrics from Soulseek.

Lots of peers keep an `.lrc` next to each audio file (taggers like
MusicBee/foobar/lrcget write them). Two ways in:

  sibling  — right after we download a track, look in the same peer folder for
             `<same name>.lrc`. Same release as our file, so the timing fits.
  search   — search "<title> lrc", keep `.lrc` hits whose path names our artist
             and title, then list each hit's folder: the audio file next to it
             carries its exact length, which tells us whether that LRC was
             timed against a release as long as ours before downloading it.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import unicodedata
from pathlib import Path

import aiohttp

from config import config
from lyrics.lrc import parse
from lyrics.sources import Candidate, _read_text, clean_title, names_match, norm, primary_artist, skel, translit
from lyrics.sync import EXACT_TOLERANCE_S, APPROX_TOLERANCE_S
from search.soulseek import (
    _EXT_FORMAT, SoulseekSearcher, _artist_keywords, _search_done, _search_sem,
)

logger = logging.getLogger(__name__)

_DIR_CACHE_TTL = 600
_TRANSFER_TIMEOUT_S = 45          # an .lrc is ~2 KB; if a peer queues us, move on
_SKIP_WORDS = ("remix", "live", "acoustic", "instrumental", "karaoke", "demo", "cover", "edit", "mix)")


def _split(remote: str) -> tuple[str, str]:
    remote = remote.replace("/", "\\")
    if "\\" in remote:
        d, name = remote.rsplit("\\", 1)
        return d, name
    return "", remote


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


def _title_matches(stem_n: str, title_n: str, artist_n: str, album_n: str) -> bool:
    """The file name, minus artist, album and track numbers, must be the title
    itself (a couple of stray words allowed). "REZZ - Synesthesia - 03 - Taste
    of You" must not pass for the track "Synesthesia" just because the album
    shares its name. Compared as Latin skeletons, so a Cyrillic title matches
    a transliterated file name."""
    title_n, stem_n, artist_n, album_n = skel(title_n), skel(stem_n), skel(artist_n), skel(album_n)
    title = title_n.split()
    rest = stem_n.split()
    if not title or not set(title) <= set(rest):
        return False
    strip = set(artist_n.split())
    if album_n and album_n != title_n:
        strip |= set(album_n.split())
    extra = [w for w in rest if w not in title and w not in strip and not w.isdigit()]
    # one-letter leftovers come from "01a", "a1" and similar side/track markers
    extra = [w for w in extra if len(w) > 1]
    return len(extra) <= 2


class SoulseekLyrics:
    def __init__(self) -> None:
        self._searcher = SoulseekSearcher()
        self._dir_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}

    def _session(self) -> aiohttp.ClientSession:
        return self._searcher._get_session()

    # ── Peer folder listing ──────────────────────────────────────────────────

    async def _list_dir(self, username: str, directory: str) -> list[dict] | None:
        key = (username, directory)
        hit = self._dir_cache.get(key)
        if hit and time.monotonic() - hit[0] < _DIR_CACHE_TTL:
            return hit[1]
        try:
            async with self._session().post(
                config.slskd.endpoint(f"/users/{username}/directory"),
                json={"directory": directory},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                if not r.ok:
                    return None
                data = await r.json()
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.debug("list dir %s:%s failed: %s", username, directory, exc)
            return None
        files: list[dict] = []
        for d in data if isinstance(data, list) else [data]:
            if isinstance(d, dict):
                files.extend(d.get("files") or [])
        self._dir_cache[key] = (time.monotonic(), files)
        return files

    @staticmethod
    def _audio_length(files: list[dict], stem: str) -> float | None:
        s = stem.lower()
        for f in files:
            name = f.get("filename", "")
            ext = name.rsplit(".", 1)[-1].lower()
            if ext in _EXT_FORMAT and _stem(name).lower() == s:
                length = f.get("length")
                if length is None:
                    for a in f.get("attributes") or []:
                        if a.get("type") in ("Length", 1):
                            length = a.get("value")
                return float(length) if length else None
        return None

    # ── Download one small file ──────────────────────────────────────────────

    async def _download_text(self, username: str, remote: str, size: int | None) -> str | None:
        s = self._session()
        ep = config.slskd.endpoint(f"/transfers/downloads/{username}")
        try:
            async with s.post(ep, json=[{"filename": remote, **({"size": size} if size else {})}],
                              timeout=aiohttp.ClientTimeout(total=20)) as r:
                if not r.ok:
                    logger.debug("lrc enqueue %s failed: HTTP %s", remote, r.status)
                    return None
        except (aiohttp.ClientError, TimeoutError):
            return None

        tid, ok = None, False
        deadline = time.monotonic() + _TRANSFER_TIMEOUT_S
        while time.monotonic() < deadline:
            await asyncio.sleep(1.5)
            try:
                async with s.get(ep, timeout=aiohttp.ClientTimeout(total=10)) as r:
                    dirs = await r.json() if r.ok else []
            except (aiohttp.ClientError, TimeoutError):
                continue
            t = None
            for d in dirs.get("directories", []) if isinstance(dirs, dict) else dirs or []:
                for f in (d.get("files") or []) if isinstance(d, dict) else []:
                    if f.get("filename") == remote:
                        t = f
            if not t:
                continue
            tid = t.get("id")
            st = (t.get("state") or "").lower()
            if "succeeded" in st:
                ok = True
                break
            if any(x in st for x in ("aborted", "cancelled", "timedout", "errored", "rejected")):
                break

        if tid:
            try:
                await s.delete(config.slskd.endpoint(f"/transfers/downloads/{username}/{tid}"),
                               params={"remove": "true"})
            except aiohttp.ClientError:
                pass
        if not ok:
            return None

        path = self._find_local(remote)
        if not path:
            logger.info("lrc %s downloaded but not found on disk", remote)
            return None
        try:
            return _read_text(path)
        finally:
            try:
                path.unlink()
                if path.parent != config.download_dir and not any(path.parent.iterdir()):
                    path.parent.rmdir()
            except OSError:
                pass

    @staticmethod
    def _find_local(remote: str) -> Path | None:
        """slskd saves to <downloads>/<peer's last folder name>/<file>."""
        d, name = _split(remote)
        folder = d.rsplit("\\", 1)[-1] if d else ""
        base = config.download_dir
        variants = {name, unicodedata.normalize("NFC", name), unicodedata.normalize("NFD", name)}
        for v in variants:
            p = base / folder / v
            if p.is_file():
                return p
        best: Path | None = None
        try:
            for dirpath, _dirs, files in os.walk(base):
                for f in files:
                    if f in variants:
                        p = Path(dirpath) / f
                        if best is None or p.stat().st_mtime > best.stat().st_mtime:
                            best = p
        except OSError:
            pass
        return best

    # ── Sibling of a file we just downloaded ─────────────────────────────────

    async def sibling(self, username: str, remote_audio: str) -> Candidate | None:
        d, name = _split(remote_audio)
        stem = _stem(name).lower()
        files = await self._list_dir(username, d)
        if not files:
            return None
        lrc = next((f for f in files if f.get("filename", "").lower() == stem + ".lrc"), None)
        if not lrc:
            return None
        ref = self._audio_length(files, stem)
        remote = f"{d}\\{lrc['filename']}" if d else lrc["filename"]
        txt = await self._download_text(username, remote, lrc.get("size"))
        if not txt:
            return None
        lyr = parse(txt)
        if not lyr.has_text:
            return None
        logger.info("Lyrics: sibling .lrc from %s for %s", username, name)
        return Candidate("soulseek_sibling", lyr, txt, ref, f"{username}:{remote}")

    # ── Search ───────────────────────────────────────────────────────────────

    async def _search_lrc_files(self, query: str) -> list[tuple[str, dict]]:
        s = self._session()
        sid = None
        async with _search_sem:
            try:
                sid = await self._searcher._submit_search(s, query, file_limit=500, timeout_ms=8000)
                if not sid:
                    return []
                deadline = time.monotonic() + config.search.soulseek_search_timeout_seconds
                while time.monotonic() < deadline:
                    await asyncio.sleep(1)
                    async with s.get(config.slskd.endpoint(f"/searches/{sid}")) as r:
                        if r.ok and _search_done((await r.json()).get("state")):
                            break
                async with s.get(config.slskd.endpoint(f"/searches/{sid}/responses")) as r:
                    responses = await r.json() if r.ok else []
            except (aiohttp.ClientError, TimeoutError) as exc:
                logger.info("Lyrics search '%s' failed: %s", query, exc)
                return []
            finally:
                if sid:
                    try:
                        await s.delete(config.slskd.endpoint(f"/searches/{sid}"))
                    except aiohttp.ClientError:
                        pass
        return [(p.get("username", ""), f) for p in responses or [] for f in p.get("files") or []
                if f.get("filename", "").lower().endswith(".lrc")]

    @staticmethod
    def _filter(hits: list[tuple[str, dict]], artist: str, title: str,
                album: str) -> list[tuple[float, str, str, dict]]:
        """.lrc hits whose path names our artist and whose file name is our title."""
        ct, pa = clean_title(title, artist), primary_artist(artist)
        want_title, want_album = norm(ct), norm(album)
        artist_kws = _artist_keywords(pa) if pa else []
        artist_n, artist_sk = norm(pa), skel(pa).replace(" ", "")
        title_has_skip = any(w in title.lower() for w in _SKIP_WORDS)

        scored: list[tuple[float, str, str, dict]] = []
        seen_dirs: set[tuple[str, str]] = set()
        for user, f in hits:
            remote = f["filename"]
            d, name = _split(remote)
            stem_n = norm(_stem(name))
            path_l = remote.lower()
            if not _title_matches(stem_n, want_title, artist_n, want_album):
                continue
            if not title_has_skip and any(w in name.lower() for w in _SKIP_WORDS):
                continue
            artist_ok = (any(k in path_l for k in artist_kws) if artist_kws
                         else (not artist_n or artist_n in norm(remote)))
            if not artist_ok and artist_sk and artist_sk not in skel(remote).replace(" ", ""):
                continue
            if (user, d) in seen_dirs:
                continue
            seen_dirs.add((user, d))
            score = 0.0
            if want_album and names_match(want_album, d):
                score += 3
            # fewer extra words in the file name = less likely a variant
            score -= max(0, len(stem_n) - len(want_title) - 12) / 20
            scored.append((score, user, remote, f))
        return scored

    async def search(self, artist: str, title: str, album: str, duration: float | None,
                     max_downloads: int = 3) -> list[Candidate]:
        ct, pa = clean_title(title, artist), primary_artist(artist)
        if not ct:
            return []
        hits = await self._search_lrc_files(f"{ct} lrc")
        # Cyrillic title: peers mostly store Latin file names, so if the
        # original spelling found nothing usable, search the transliteration.
        tl = translit(ct)
        if tl != ct.lower() and not self._filter(hits, artist, title, album):
            hits = await self._search_lrc_files(f"{tl} lrc")
        if not hits:
            return []

        scored = self._filter(hits, artist, title, album)
        scored.sort(key=lambda x: -x[0])
        scored = scored[:8]
        if not scored:
            return []

        # Reference lengths from the peers' folders, in parallel.
        sem = asyncio.Semaphore(4)

        async def _ref(user: str, remote: str) -> float | None:
            async with sem:
                d, name = _split(remote)
                files = await self._list_dir(user, d)
                return self._audio_length(files or [], _stem(name))

        refs = await asyncio.gather(*(_ref(u, r) for _s, u, r, _f in scored))

        def _bucket(ref: float | None) -> int:
            if ref is None or not duration:
                return 1
            dlt = abs(duration - ref)
            if dlt <= EXACT_TOLERANCE_S:
                return 0
            if dlt <= APPROX_TOLERANCE_S:
                return 1
            return 2

        order = sorted(range(len(scored)), key=lambda i: (_bucket(refs[i]), -scored[i][0]))
        out: list[Candidate] = []
        for i in order:
            if len(out) >= max_downloads or _bucket(refs[i]) == 2:
                break
            _s, user, remote, f = scored[i]
            txt = await self._download_text(user, remote, f.get("size"))
            if not txt:
                continue
            lyr = parse(txt)
            if not lyr.has_text:
                continue
            out.append(Candidate("soulseek", lyr, txt, refs[i], f"{user}:{remote}"))
            if _bucket(refs[i]) == 0 and lyr.synced:
                break    # exact and synced — nothing better to find
        logger.info("Lyrics: soulseek search '%s - %s' → %d candidates from %d hits",
                    pa, ct, len(out), len(hits))
        return out

    async def close(self) -> None:
        await self._searcher.close()
