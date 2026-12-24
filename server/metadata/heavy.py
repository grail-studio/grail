"""Heavy audio jobs take turns.

Each new track is decoded twice: once for the quality check right after
the download, once to hear its mood. Each job takes 100-300 MB for a
moment. Several downloads finishing together used to run them side by
side and took the Pi out of memory. Holding HEAVY makes them take turns;
how many may run at once follows Settings → Server (performance.py).
"""
import ctypes
import threading

import performance

try:
    _trim = ctypes.CDLL("libc.so.6").malloc_trim
except OSError:          # not glibc
    _trim = None


class _Turns:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._busy = 0

    def __enter__(self):
        with self._cond:
            # Asked again every few seconds: a change in Settings counts.
            while not self._cond.wait_for(lambda: self._busy < performance.heavy_at_once(), timeout=5):
                pass
            self._busy += 1
        return self

    def __exit__(self, *exc):
        with self._cond:
            self._busy -= 1
            idle = self._busy == 0
            self._cond.notify_all()
        # What the job freed goes back to the system: Python keeps it
        # otherwise (~70 MB after hearing a track).
        if idle and _trim:
            _trim(0)


HEAVY = _Turns()
