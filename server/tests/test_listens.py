import os
import tempfile
import time
import unittest

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

import listens  # noqa: E402


class Listens(unittest.TestCase):
    def setUp(self):
        # Other tests may have set the data folder first: start clean here.
        with database.get_conn() as c:
            listens._ensure(c)
            c.execute("DELETE FROM listens WHERE user_id IN (7, 9)")

    def test_a_short_play_is_a_skip_and_a_resend_counts_once(self):
        self.assertTrue(listens.record(9, 1, time.time(), 12, track_seconds=200, listen_id="a"))
        self.assertFalse(listens.record(9, 1, time.time(), 12, track_seconds=200, listen_id="a"))
        self.assertTrue(listens.record(9, 2, time.time(), 90, track_seconds=180, listen_id="b"))
        with database.get_conn() as c:
            rows = {r["id"]: r["skipped"] for r in c.execute("SELECT id, skipped FROM listens WHERE user_id=9")}
        self.assertEqual(rows, {"a": 1, "b": 0})

    def test_heard_to_the_end(self):
        self.assertTrue(listens.finished(190, 200))
        self.assertFalse(listens.finished(150, 200))
        self.assertTrue(listens.finished(590, 600))     # a long fade: 15 s at most
        self.assertFalse(listens.finished(100, None))

    def test_how_it_came_to_play(self):
        from player.state import PlayerState
        st = PlayerState("u:5")
        kept = []
        st._keep_listen = lambda: kept.append(st._heard and st._heard["src"])
        st._queue = [{"id": 1, "_qsrc": "context"}, {"id": 2, "_qsrc": "context"},
                     {"id": 3, "_qsrc": "user"}, {"id": 4, "_qsrc": "radio"}]
        st._picked_id = 1
        heard = []
        for i in range(4):
            st._current_idx = i
            st._mark_current_played()
            heard.append(st._heard["src"])
        self.assertEqual(heard, ["picked", "auto", "queued", "radio"])

    def test_half_of_a_short_track_counts(self):
        self.assertTrue(listens.heard(20, 35))
        self.assertFalse(listens.heard(10, 35))

    def test_stats_count_what_was_heard(self):
        now = time.time()
        with database.get_conn() as c:
            listens._ensure(c)
            c.execute("INSERT OR REPLACE INTO track_facts (track_id, title, artist, lead_artist, year, genres,"
                      " styles, country) VALUES (50, 'Song', 'Artist', 'Artist', 1997, ?, ?, 'US')",
                      ('["Hip Hop"]', '["Hip Hop---Boom Bap"]'))
        for i in range(3):
            listens.record(7, 50, now - i, 120, track_seconds=200)
        listens.record(7, 50, now, 5, track_seconds=200)
        listens.refresh_facts = lambda force=False: 0     # no library here
        s = listens.stats(7, "week")
        self.assertEqual((s["plays"], s["skips"], s["finished"]), (3, 1, 0))
        self.assertEqual(s["artists"][0]["artist"], "Artist")
        self.assertEqual(s["genres"][0]["genre"], "Hip Hop")
        self.assertEqual(s["decades"][0]["decade"], 1990)
        self.assertEqual(s["countries"][0]["country"], "US")
        self.assertEqual(s["artists"][0]["track_id"], 50)
        self.assertEqual(sum(s["clock"]), 3)
        self.assertEqual(len(s["timeline"]), 7)
        self.assertEqual(s["timeline"][-1]["minutes"], 6)          # 3 × 2 minutes, today
        self.assertEqual(len(listens.stats(7, "year")["timeline"]), 12)


if __name__ == "__main__":
    unittest.main()
