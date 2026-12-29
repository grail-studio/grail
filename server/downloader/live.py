"""Listening to a track while it still downloads.

slskd writes a file that is still coming into /downloads/incomplete
(SLSKD_INCOMPLETE_DIR), where Grail reads it. The question is when playing
from the start can begin without the music catching up with the download.

The math. The file is S bytes and D seconds long; b bytes are here and they
keep coming at r bytes a second. Played from the start, the music needs
S/D bytes a second (taken as even through the file). Started now, at a
moment t later it has played S·t/D bytes and b + r·t have come. Both lines
are straight, so if the music catches up at all it does so last, at the
very end (t = D): it never stops while

    b + r·D ≥ S,   that is   (S − b) / r ≤ D     (the rest comes before the track ends)

A peer's speed wobbles, so r is taken low (the slower of the average since
the start and the last ten seconds, and of that only `_SURE` counted), the
track's last `_MARGIN_S` seconds don't count, and nothing is said until the
speed has been watched a while (`_WATCH_S` seconds, or `_WATCH_SHARE` of the
file already here) with at least `_HEAD_BYTES` here, so the player has a
start to read. Not ready yet, the wait is when that becomes true if the
speed holds:

    b + r·w + r·(D − m) ≥ S   →   w = (S − b − r·(D − m)) / r
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from pathlib import Path

from config import config

_SURE = 0.8            # count on this share of the measured speed
_MARGIN_S = 10.0       # the end of the track: this much to spare
_WATCH_S = 6.0         # watch the speed at least this long...
_WATCH_SHARE = 0.2     # ...or until this share of the file is here
_HEAD_BYTES = 256 * 1024
_RECENT_S = 10.0

_lock = threading.Lock()
_live: dict[int, dict] = {}


def started(download_id: int, filename: str, size: int, duration: float | None) -> None:
    """A transfer began sending: `filename` is the peer's path, `size` its bytes."""
    with _lock:
        _live[download_id] = {
            "name": filename.replace("\\", "/").rsplit("/", 1)[-1], "size": int(size or 0),
            "duration": float(duration) if duration else None, "samples": deque(maxlen=64),
            "first": None, "path": None, "done": False,
        }


def progress(download_id: int, got: int, size: int | None = None) -> None:
    with _lock:
        it = _live.get(download_id)
        if not it:
            return
        now = time.monotonic()
        if size:
            it["size"] = int(size)
        if got > 0 and it["first"] is None:
            it["first"] = (now, got)
        it["samples"].append((now, got))


def finished(download_id: int) -> None:
    """All of it is here (it may still be moving into the library)."""
    with _lock:
        if download_id in _live:
            _live[download_id]["done"] = True


def landed(download_id: int, beets_id: int) -> None:
    """The download is the library's track `beets_id` now. Kept (not only in
    memory) so a queue that still names it by the download plays the file."""
    try:
        from database import kv_set
        kv_set(f"landed:{int(download_id)}", str(int(beets_id)))
    except Exception:
        pass


def landed_id(download_id: int) -> int | None:
    """The library track a download became, if it did."""
    try:
        from database import kv_get
        v = kv_get(f"landed:{int(download_id)}")
        return int(v) if v else None
    except Exception:
        return None


def ended(download_id: int) -> None:
    """In the library, failed or cancelled: nothing to follow any more."""
    with _lock:
        _live.pop(download_id, None)


def _speed(it: dict) -> tuple[float, float]:
    """(bytes a second to count on, seconds watched)."""
    s = it["samples"]
    if not s or it["first"] is None:
        return 0.0, 0.0
    (t0, b0), (t1, b1) = it["first"], s[-1]
    watched = t1 - t0
    if watched <= 0:
        return 0.0, 0.0
    overall = (b1 - b0) / watched
    recent = [(t, b) for t, b in s if t1 - t <= _RECENT_S]
    if len(recent) >= 2 and recent[-1][0] > recent[0][0]:
        overall = min(overall, (recent[-1][1] - recent[0][1]) / (recent[-1][0] - recent[0][0]))
    return max(overall, 0.0) * _SURE, watched


def plan(size: int, got: int, rate: float, duration: float, watched: float) -> dict:
    """{"ready": bool, "wait": seconds or None}: the math above, for one moment."""
    if size <= 0 or duration <= 0:
        return {"ready": False, "wait": None}
    if got >= size:
        return {"ready": True, "wait": 0}
    if watched < _WATCH_S and got < size * _WATCH_SHARE:
        return {"ready": False, "wait": None}            # still measuring
    if rate <= 0:
        return {"ready": False, "wait": None}            # stopped: no promise
    usable = max(duration - _MARGIN_S, 1.0)
    wait = (size - got - rate * usable) / rate
    head = max(0.0, (_HEAD_BYTES - got) / rate)
    wait = max(wait, head)
    if wait <= 0:
        return {"ready": True, "wait": 0}
    return {"ready": False, "wait": round(wait)}


def _find(name: str) -> Path | None:
    root = Path(config.download_dir) / "incomplete"
    for d, _dirs, files in os.walk(root):
        if name in files:
            return Path(d) / name
    return None


def info(download_id: int) -> dict | None:
    """{"ready", "wait", "got", "size", "speed"} for a download that is
    coming now, else None."""
    with _lock:
        it = _live.get(download_id)
        if not it or not it["samples"]:
            return None
        got = it["samples"][-1][1]
        rate, watched = _speed(it)
        size, duration, done = it["size"], it["duration"], it["done"]
    if not duration and size:
        duration = None
    out = plan(size, size if done else got, rate, duration or 0, watched)
    if not duration:
        out = {"ready": done, "wait": None}
    return {**out, "got": got, "size": size, "speed": round(rate / _SURE)}


def open_file(download_id: int):
    """The file as it is now (a binary file object), or None. Kept open, it
    stays readable while slskd moves it and Grail files it away."""
    with _lock:
        it = _live.get(download_id)
        if not it:
            return None
        path = it["path"]
    if not path or not Path(path).exists():
        path = _find(it["name"])
        if path is None:
            return None
        with _lock:
            if download_id in _live:
                _live[download_id]["path"] = str(path)
    try:
        return open(path, "rb")
    except OSError:
        return None


def size_of(download_id: int) -> tuple[int, bool]:
    """(bytes the whole file has, whether all of them are here)."""
    with _lock:
        it = _live.get(download_id)
        return (it["size"], it["done"]) if it else (0, True)


# Readers that have the file open: tagging must not change it under them.
_readers: dict[int, int] = {}


def reading(download_id: int) -> bool:
    with _lock:
        return _readers.get(download_id, 0) > 0


def reader(download_id: int, delta: int) -> None:
    with _lock:
        n = _readers.get(download_id, 0) + delta
        if n > 0:
            _readers[download_id] = n
        else:
            _readers.pop(download_id, None)
