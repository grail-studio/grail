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


class Coming(unittest.TestCase):
    """A queue (a speaker's, a jam's) names a track still downloading by
    minus its download id; once in the library it is the library's track."""

    def setUp(self):
        from player import state
        self.state = state
        self.rows = {7: {"status": "downloading", "title": None, "wanted_title": "Song",
                         "artist": "Band", "wanted_artist": None, "album": "LP",
                         "duration_seconds": 200, "format": "flac"}}
        self.kv = {}
        self.patches = [
            mock.patch("database.get_download", lambda i: self.rows.get(i)),
            mock.patch("database.kv_get", lambda k: self.kv.get(k)),
            mock.patch("database.kv_set", lambda k, v: self.kv.__setitem__(k, v)),
        ]
        for p in self.patches:
            p.start()
        self.lib = mock.Mock()
        self.lib.get_song.side_effect = lambda i: {"id": i, "title": "Song", "artist": "Band"} if i == 55 else None
        self.patches.append(mock.patch.object(state, "get_beets", lambda: self.lib))
        self.patches[-1].start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_downloading_is_a_queue_track(self):
        t = self.state.coming_song(7)
        self.assertEqual((t["id"], t["title"], t["artist"], t["duration"], t["format"]), (-7, "Song", "Band", 200, "FLAC"))
        self.assertTrue(t["coming"])

    def test_ids_below_zero_load(self):
        with mock.patch.object(self.state.PlayerState, "_banned", staticmethod(lambda t: False)):
            self.assertEqual([t["id"] for t in self.state.PlayerState._songs([-7, 55, -8])], [-7, 55])

    def test_landed_is_the_library_track(self):
        live.landed(7, 55)
        self.assertEqual(live.landed_id(7), 55)
        self.assertEqual(self.state.coming_song(7)["id"], 55)

    def test_finished_without_landing_is_nothing(self):
        self.rows[7]["status"] = "failed"
        self.assertIsNone(self.state.coming_song(7))


class SpeakerStream(unittest.TestCase):
    """A speaker asks /api/stream/-id for a track still downloading: it gets
    the bytes that are here (without loading the whole app a second time)."""

    def test_streams_the_part_here(self):
        import os, sys, tempfile
        from flask import Flask
        import player.routes as routes
        d = tempfile.mkdtemp()
        path = os.path.join(d, "a.flac")
        with open(path, "wb") as f:
            f.write(b"x" * 1000)
        app = Flask(__name__)
        app.register_blueprint(routes.player_bp)
        before = set(sys.modules)
        with mock.patch.object(live, "landed_id", lambda i: None), \
             mock.patch.object(live, "size_of", lambda i: (1000, True)), \
             mock.patch.object(live, "open_file", lambda i: open(path, "rb")):
            r = app.test_client().get("/api/stream/-9", headers={"Range": "bytes=0-99"})
            self.assertEqual(r.status_code, 206)
            self.assertEqual(r.data, b"x" * 100)
        self.assertNotIn("web.app", set(sys.modules) - before)

    def test_landed_plays_the_library_file(self):
        from flask import Flask
        import player.routes as routes
        app = Flask(__name__)
        app.register_blueprint(routes.player_bp)
        with app.test_request_context("/"), \
             mock.patch.object(live, "landed_id", lambda i: 55), \
             mock.patch.object(live, "size_of", lambda i: (0, False)):
            r = routes.listen_while_downloading(9)
            self.assertEqual((r.status_code, r.headers["Location"]), (302, "/api/stream/55"))
