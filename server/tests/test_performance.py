import os
import tempfile
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import performance  # noqa: E402
from metadata import heavy  # noqa: E402


def _mode(value, limit):
    return mock.patch.multiple(performance, memory_limit=lambda: limit) , \
        mock.patch.object(performance.settings, "get", lambda k: value)


class Modes(unittest.TestCase):
    def _with(self, value, limit):
        a, b = _mode(value, limit)
        with a, b:
            return performance.mode(), performance.downloads_at_once(), performance.heavy_at_once()

    def test_fast_only_with_room(self):
        self.assertEqual(self._with("fast", 4 * 1024 ** 3), ("fast", 5, 2))
        self.assertEqual(self._with("fast", 1536 * 1024 ** 2), ("normal", 3, 1))
        self.assertEqual(self._with("fast", None), ("fast", 5, 2))

    def test_gentle_and_unknown(self):
        self.assertEqual(self._with("light", None), ("light", 1, 1))
        self.assertEqual(self._with("nonsense", None), ("normal", 3, 1))

    def test_gentle_hears_at_night_only(self):
        a, b = _mode("light", None)
        with a, b, mock.patch.object(performance.time, "localtime", lambda: time.struct_time((2026, 1, 1, 3, 0, 0, 0, 1, 0))):
            self.assertTrue(performance.hear_now())
        with a, b, mock.patch.object(performance.time, "localtime", lambda: time.struct_time((2026, 1, 1, 15, 0, 0, 0, 1, 0))):
            self.assertFalse(performance.hear_now())


class HeavyTurns(unittest.TestCase):
    def _peak(self, slots):
        busy, peak, lock = [0], [0], threading.Lock()

        def job():
            with heavy.HEAVY:
                with lock:
                    busy[0] += 1
                    peak[0] = max(peak[0], busy[0])
                time.sleep(0.05)
                with lock:
                    busy[0] -= 1

        with mock.patch.object(performance, "heavy_at_once", lambda: slots):
            ts = [threading.Thread(target=job) for _ in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        return peak[0]

    def test_one_at_a_time(self):
        self.assertEqual(self._peak(1), 1)

    def test_two_when_allowed(self):
        self.assertEqual(self._peak(2), 2)


if __name__ == "__main__":
    unittest.main()
