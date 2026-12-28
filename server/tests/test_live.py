"""Listening while it downloads: when playing from the start never catches up."""
import time
import unittest
from unittest import mock

from downloader import live

MB = 1_000_000


class Plan(unittest.TestCase):
    def test_fast_enough_now(self):
        # 32 MB still to come at 200 kB/s: 160 s, the track has 230 s left to use.
        self.assertEqual(live.plan(40 * MB, 8 * MB, 200_000, 240, 10), {"ready": True, "wait": 0})

    def test_too_slow_says_how_long(self):
        # 100 kB/s: 32 MB needs 320 s; listening may start once 23 MB fewer remain
        # than the track uses... (32e6 − 1e5 · 230) / 1e5 = 90 s.
        self.assertEqual(live.plan(40 * MB, 8 * MB, 100_000, 240, 10), {"ready": False, "wait": 90})

    def test_nothing_promised_while_measuring(self):
        self.assertEqual(live.plan(40 * MB, 1 * MB, 900_000, 240, 2)["wait"], None)
        self.assertFalse(live.plan(40 * MB, 1 * MB, 900_000, 240, 2)["ready"])

    def test_a_stopped_peer_promises_nothing(self):
        self.assertEqual(live.plan(40 * MB, 20 * MB, 0, 240, 30), {"ready": False, "wait": None})

    def test_all_here(self):
        self.assertTrue(live.plan(40 * MB, 40 * MB, 0, 240, 0)["ready"])


class Following(unittest.TestCase):
    def tearDown(self):
        live.ended(1)

    def test_speed_is_counted_low(self):
        live.started(1, "@@x\\Music\\a.flac", 40 * MB, 240)
        clock = [100.0]
        with mock.patch.object(live.time, "monotonic", lambda: clock[0]):
            for i in range(11):
                live.progress(1, 1 * MB + i * 300_000)
                clock[0] += 1
        info = live.info(1)
        self.assertEqual(info["speed"], 300_000)
        # 300 kB/s counted as 240 kB/s: 36 MB left / 240k = 150 s ≤ 230 s.
        self.assertTrue(info["ready"])

    def test_without_a_length_waits_for_the_whole_file(self):
        live.started(1, "a.flac", 40 * MB, None)
        live.progress(1, 30 * MB)
        self.assertFalse(live.info(1)["ready"])
        live.finished(1)
        self.assertTrue(live.info(1)["ready"])


if __name__ == "__main__":
    unittest.main()
