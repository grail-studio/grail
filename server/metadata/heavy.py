"""Heavy audio jobs take turns.

Each new track is decoded twice: once for the quality check right after
the download, once to hear its mood. Each job takes 100-300 MB for a
moment. Several downloads finishing together used to run them side by
side and took the Pi out of memory. Holding HEAVY makes them take turns.
With more memory allowed (GRAIL_MEMORY in .env, the container's limit)
two may run at once.
"""
import threading
from pathlib import Path


def memory_limit() -> int | None:
    """The container's memory limit in bytes, None when there is none."""
    for f in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(f).read_text().strip()
        except OSError:
            continue
        if raw.isdigit() and int(raw) < 1 << 50:     # cgroup v1 says "no limit" with a huge number
            return int(raw)
        return None
    return None


def memory_used() -> int | None:
    for f in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try:
            return int(Path(f).read_text().strip())
        except (OSError, ValueError):
            continue
    return None


def _slots() -> int:
    limit = memory_limit()
    return 2 if limit and limit >= 3 * 1024 ** 3 else 1


HEAVY = threading.BoundedSemaphore(_slots())
