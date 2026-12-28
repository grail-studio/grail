"""How hard Grail works (Settings → Server → "How hard Grail works").

The container's memory limit (GRAIL_MEMORY in .env) is the hard ceiling
Docker keeps. This setting is what Grail does within it, and Grail keeps
to it itself:

    light   one download at a time; new tracks' mood is heard at night
    normal  up to three downloads at once
    fast    up to five, and two heavy audio jobs at once; only with
            3 GB or more allowed, otherwise it works as normal
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import settings

_DOWNLOADS = {"light": 1, "normal": 3, "fast": 5}
_HEAVY = {"light": 1, "normal": 1, "fast": 2}
_FAST_NEEDS = 3 * 1024 ** 3
_NIGHT = range(1, 7)        # light: mood is heard between 1 and 7 at night


def memory_limit() -> int | None:
    """The container's memory limit in bytes, None when there is none."""
    for f in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(f).read_text().strip()
        except OSError:
            continue
        # cgroup v2 says "max", v1 a huge number, when there is no limit
        return int(raw) if raw.isdigit() and int(raw) < 1 << 50 else None
    return None


def memory_used() -> int | None:
    for f in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try:
            return int(Path(f).read_text().strip())
        except (OSError, ValueError):
            continue
    return None


SHARE = 0.8        # background jobs may fill memory up to 80 %; the rest is the system's


def _meminfo() -> dict[str, int]:
    out = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            out[k] = int(v.split()[0]) * 1024
    except (OSError, ValueError):
        pass
    return out


def memory_room(job_bytes: int) -> bool:
    """Whether a background job needing about `job_bytes` may start now:
    the container stays under 80 % of its limit, and the machine keeps 20 %
    of its memory free for everything else."""
    used, limit = memory_used(), memory_limit()
    if used is not None and limit and used + job_bytes > SHARE * limit:
        return False
    info = _meminfo()
    total, free = info.get("MemTotal"), info.get("MemAvailable")
    if total and free is not None and free - job_bytes < (1 - SHARE) * total:
        return False
    return True


def fast_allowed() -> bool:
    limit = memory_limit()
    return limit is None or limit >= _FAST_NEEDS


def mode() -> str:
    m = settings.get("performance") or "normal"
    if m not in _DOWNLOADS:
        return "normal"
    if m == "fast" and not fast_allowed():
        return "normal"
    return m


def downloads_at_once() -> int:
    return _DOWNLOADS[mode()]


def heavy_at_once() -> int:
    return _HEAVY[mode()]


def hear_now() -> bool:
    """Whether the mood of new tracks may be heard now."""
    return mode() != "light" or time.localtime().tm_hour in _NIGHT


def _size(n: int) -> str:
    text, num = ("{0} GB", f"{n / 1024 ** 3:.1f}") if n >= 1024 ** 3 else ("{0} MB", str(n // 1024 ** 2))
    try:
        import i18n
        return i18n.tr(text, num)     # in the language of the request
    except Exception:
        return text.format(num)


def memory_line() -> tuple[str, list[str]] | None:
    """("Memory: {0} of {1}", [used, limit]) for the Settings page."""
    used, limit = memory_used(), memory_limit()
    if used is None:
        return None
    if limit is None:
        return "Memory: {0}, no limit set", [_size(used)]
    return "Memory: {0} of {1}", [_size(used), _size(limit)]


_library_seen: tuple[float, int, int] | None = None    # (when, bytes, files)


def library_size(music_dir: str) -> tuple[int, int]:
    """(bytes, files) of the music folder, counted at most every 10 minutes."""
    global _library_seen
    if _library_seen and time.time() - _library_seen[0] < 600:
        return _library_seen[1], _library_seen[2]
    total = files = 0
    for root, _dirs, names in os.walk(music_dir):
        for n in names:
            try:
                total += os.stat(os.path.join(root, n)).st_size
                files += 1
            except OSError:
                pass
    _library_seen = (time.time(), total, files)
    return total, files


def storage_lines(music_dir: str, tracks: int | None) -> list[tuple[str, list[str]]]:
    """The library's size and the disk it is on, for the Settings page."""
    out = []
    size, _files = library_size(music_dir)
    if tracks is not None:
        out.append(("Library: {0} ({1} tracks)", [_size(size), str(tracks)]))
    else:
        out.append(("Library: {0}", [_size(size)]))
    try:
        du = shutil.disk_usage(music_dir)
        out.append(("Disk: {0} free of {1}", [_size(du.free), _size(du.total)]))
    except OSError:
        pass
    return out
