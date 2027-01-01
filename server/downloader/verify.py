"""Is the downloaded file the song that was asked for?

AcoustID knows many songs but not all (regional and new releases least), and
when it doesn't, nothing stopped a file of the same name by someone else
from being tagged as the song ("Вячеслав Мясников - Небо Италии" came as
Один в каное's "Небо"). So the file is held against the song itself: Deezer's
30-second preview of the track asked for. Both are fingerprinted with
Chromaprint (fpcalc, already there for AcoustID) and the preview is looked
for anywhere in the file: the same recording lines up almost bit for bit,
any other song stays near chance (about half the bits differ).

Light on the Pi: fpcalc takes a fraction of a second, the comparison is a
few hundred thousand XORs of 32-bit numbers, and nothing leaves the server
but the request for the preview.
"""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

SAME = 0.75          # at or above: the same recording (measured 0.92–0.97)
DIFFERENT = 0.65     # below: another song (measured 0.53–0.56); between: can't tell
_MIN_OVERLAP = 120   # frames (~15 s) of the preview that must line up


def _raw(path: Path, length: int = 1200) -> list[int]:
    out = subprocess.run(["fpcalc", "-raw", "-json", "-length", str(length), str(path)],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or f"fpcalc {out.returncode}")
    return [v & 0xFFFFFFFF for v in json.loads(out.stdout)["fingerprint"]]


def similarity(preview: list[int], full: list[int]) -> float:
    """The best share of equal bits of the preview laid anywhere along the
    file (it may also hang over either end, by up to a third)."""
    m, n = len(preview), len(full)
    need = min(_MIN_OVERLAP, m, n)
    if not need:
        return 0.0
    best = 0.0
    for off in range(-(m - need), n - need + 1):
        lo, hi = max(0, -off), min(m, n - off)
        if hi - lo < need:
            continue
        diff = 0
        for i in range(lo, hi):
            diff += (preview[i] ^ full[i + off]).bit_count()
        s = 1.0 - diff / (32.0 * (hi - lo))
        if s > best:
            best = s
    return best


async def _preview(url: str, dest: Path) -> bool:
    import aiohttp
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(url) as r:
                if r.status != 200:
                    return False
                dest.write_bytes(await r.read())
                return dest.stat().st_size > 10_000
    except Exception:
        return False


def _same_name(a: str, b: str) -> bool:
    from search.country_block import _key
    a, b = _key(a), _key(b)
    return bool(a) and (a == b or a in b or b in a)


async def is_the_song(path: Path, artist: str, title: str, deezer=None) -> tuple[bool | None, str]:
    """(True: it is; False: it is another song; None: can't tell — no such
    track on Deezer, no preview, a fingerprint failed), and why, for the log."""
    if not artist or not title:
        return None, "nothing to compare with"
    own = deezer is None
    if own:
        from search.deezer import DeezerClient
        deezer = DeezerClient()
    try:
        track = await asyncio.wait_for(deezer.find_track(artist, title), 20)
    except Exception as exc:
        return None, f"Deezer: {exc}"
    finally:
        if own:
            await deezer.close()
    if not track or not track.get("preview_url"):
        return None, "no preview on Deezer"
    if not _same_name(track.get("artist", ""), artist):
        return None, f"Deezer's nearest is by {track.get('artist')}"
    with tempfile.TemporaryDirectory() as tmp:
        clip = Path(tmp) / "preview.mp3"
        if not await _preview(track["preview_url"], clip):
            return None, "preview not fetched"
        try:
            p, f = await asyncio.gather(asyncio.to_thread(_raw, clip, 60), asyncio.to_thread(_raw, path))
        except Exception as exc:
            return None, f"fingerprint: {exc}"
    s = await asyncio.to_thread(similarity, p, f)
    note = f"{s:.2f} against Deezer's preview of {track.get('artist')} - {track.get('name')}"
    if s >= SAME:
        return True, note
    if s < DIFFERENT:
        return False, note
    return None, note
