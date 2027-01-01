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
        self.assertEqual([p["id"] for p in listens.heard_of(7, "genre", "Hip Hop", "week")["plays"]], [50])
        self.assertEqual(listens.heard_of(7, "genre", "Hip", "week")["plays"], [])
        self.assertEqual(listens.heard_of(7, "decade", "1990", "week")["plays"][0]["plays"], 3)
        self.assertEqual(listens.heard_of(7, "country", "US", "week")["minutes"], 6)
        self.assertEqual(listens.heard_of(7, "genre", "Hip Hop", "week")["at"], "Hip Hop")   # the apps need it

    def test_one_day_one_month(self):
        import datetime as dt
        day = dt.datetime(2026, 12, 28, 10, 0, tzinfo=dt.timezone(dt.timedelta(hours=2)))
        t = day.timestamp()
        listens.record(9, 60, t, 180, track_seconds=200)
        listens.record(9, 61, t + 600, 120, track_seconds=200)
        listens.record(9, 60, t + 1200, 180, track_seconds=200)
        listens.record(9, 62, t + 1800, 4, track_seconds=200)          # a skip: left out
        listens.record(9, 60, t + 86400, 180, track_seconds=200)       # the next day
        d = listens.span(9, "2026-12-28", tz_minutes=120)
        self.assertEqual([p["id"] for p in d["plays"]], [60, 61, 60])  # as they came
        self.assertEqual(d["minutes"], 8)
        m = listens.span(9, "2026-12", tz_minutes=120)
        self.assertEqual([(p["id"], p["plays"]) for p in m["plays"]], [(60, 3), (61, 1)])
        self.assertEqual(listens.span(9, "2026", tz_minutes=120)["minutes"], 11)
        self.assertEqual(listens.span(9, "nonsense")["plays"], [])


if __name__ == "__main__":
    unittest.main()


class JamListens(unittest.TestCase):
    def test_a_guest_hears_the_hosts_music(self):
        with database.get_conn() as c:
            c.execute("INSERT OR IGNORE INTO jam_members (host_id, user_id, status) VALUES (41, 42, 'joined')")
            c.execute("INSERT OR IGNORE INTO jam_members (host_id, user_id, status) VALUES (41, 43, 'invited')")
        self.assertTrue(listens.record_with_jam(41, 70, time.time(), 120, track_seconds=200, listen_id="p1"))
        self.assertFalse(listens.record_with_jam(41, 70, time.time(), 120, track_seconds=200, listen_id="p1"))
        with database.get_conn() as c:
            got = {r["user_id"]: r["n"] for r in c.execute(
                "SELECT user_id, COUNT(*) AS n FROM listens WHERE track_id = 70 GROUP BY user_id")}
        self.assertEqual(got, {41: 1, 42: 1})
