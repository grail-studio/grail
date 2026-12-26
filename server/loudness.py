"""How loud each track is, so every player can even them out.

Files from Soulseek and YouTube are mastered at very different levels: with
the volume where it was, the next track jumped louder or quieter. In the
background, one track at a time, ffmpeg measures each track's loudness
(EBU R128, little memory: it streams the file) and stores it as ReplayGain 2
in the library's own fields (rg_track_gain against -18 LUFS, rg_track_peak
linear). Tracks that came with ReplayGain tags already have them.

The API gives players `gain_db` (what to add to reach TARGET_LUFS) and
`peak`; each player turns its level by that much, never past a clip.
"""
from __future__ import annotations

import logging
import math
import os
import re
import subprocess
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

RG_REFERENCE = -18.0      # ReplayGain 2
TARGET_LUFS = -14.0       # what players aim at: about where streaming services sit
_IDLE_S = 300
_wake = threading.Event()
_started = False


def gain_for_player(rg_gain, peak) -> tuple[float | None, float | None]:
    """(gain_db, peak) for the API: the change that brings a track to TARGET_LUFS."""
    if rg_gain is None or rg_gain == 0:
        return None, None
    try:
        g = float(rg_gain) + (TARGET_LUFS - RG_REFERENCE)
        p = float(peak) if peak else None
    except (TypeError, ValueError):
        return None, None
    return round(g, 2), (round(p, 4) if p else None)


def measure(path: str) -> tuple[float, float] | None:
    """(ReplayGain 2 gain in dB, true peak as a linear value), or None."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", path,
             "-map", "0:a:0", "-filter:a", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True, text=True, timeout=600,
        ).stderr
    except (OSError, subprocess.TimeoutExpired):
        return None
    # The summary at the end: "I: -9.3 LUFS" ... "Peak: 0.4 dBFS"
    tail = out[out.rfind("Summary:"):] if "Summary:" in out else out
    i = re.search(r"I:\s+(-?[\d.]+)\s+LUFS", tail)
    p = re.search(r"Peak:\s+(-?[\d.]+|-inf)\s+dBFS", tail)
    if not i:
        return None
    lufs = float(i.group(1))
    if lufs < -70:           # silence
        return None
    peak = 10 ** (float(p.group(1)) / 20) if p and p.group(1) != "-inf" else 1.0
    gain = round(RG_REFERENCE - lufs, 2) or 0.01      # 0 means "not measured"
    return gain, round(peak, 6)


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_run, name="loudness", daemon=True).start()


def wake() -> None:
    _wake.set()


def _run() -> None:
    from beets_library import _conn as beets_conn, _decode
    try:
        os.nice(15)
    except OSError:
        pass
    failed: set[str] = set()
    while True:
        try:
            with beets_conn() as b:
                todo = [(r["id"], _decode(r["path"])) for r in b.execute(
                    "SELECT id, path FROM items WHERE rg_track_gain IS NULL OR rg_track_gain = 0 ORDER BY id DESC")]
            todo = [(i, p) for i, p in todo if p not in failed]
            if todo:
                logger.info("Loudness: %d tracks to measure", len(todo))
            for n, (tid, path) in enumerate(todo, 1):
                got = measure(path) if Path(path).exists() else None
                if got is None:
                    failed.add(path)
                    continue
                with beets_conn() as b:
                    b.execute("UPDATE items SET rg_track_gain=?, rg_track_peak=? WHERE id=? AND path=?",
                              (got[0], got[1], tid, b.execute("SELECT path FROM items WHERE id=?", (tid,)).fetchone()[0]))
                    b.commit()
                if n % 50 == 0:
                    logger.info("Loudness: %d of %d measured", n, len(todo))
                time.sleep(0.5)          # the speaker and the downloads come first
            if todo:
                logger.info("Loudness: done")
        except Exception:
            logger.warning("Loudness: measuring failed", exc_info=True)
        _wake.wait(_IDLE_S)
        _wake.clear()
