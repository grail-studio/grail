import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

import song_keys  # noqa: E402


class SongOf(unittest.TestCase):
    def test_the_same_song_whatever_the_edition(self):
        a = song_keys.song_of("Steve Miller Band", "Fly Like An Eagle")
        self.assertEqual(song_keys.song_of("Steve Miller Band", "Fly Like An Eagle (Remastered 2017)"), a)
        self.assertEqual(song_keys.song_of("Steve Miller Band", "Fly Like An Eagle - 2017 Remaster"), a)
        self.assertEqual(song_keys.song_of("Steve Miller Band feat. X", "Fly Like An Eagle (feat. Y)"), a)
        self.assertNotEqual(song_keys.song_of("Steve Miller Band", "Fly Like An Eagle (Live)"), a)
        self.assertEqual(song_keys.song_of("Один в каное", "Човен"), "один в каное|човен")


class Carry(unittest.TestCase):
    def setUp(self):
        self.db = Path(tempfile.mkdtemp()) / "lib.db"
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, path BLOB, title TEXT, artist TEXT, "
                  "albumartist TEXT, length REAL, mb_trackid TEXT)")
        c.execute("CREATE TABLE item_attributes (id INTEGER PRIMARY KEY, entity_id INTEGER, key TEXT, value TEXT)")
        c.execute("INSERT INTO items VALUES (10, ?, 'Song', 'Artist', 'Artist', 200, '')", (b"/m/a.mp3",))
        c.commit()
        self.c = c
        with database.get_conn() as m:
            m.execute("CREATE TABLE IF NOT EXISTS synced_plays (id INTEGER PRIMARY KEY, user_id INTEGER, "
                      "beets_id INTEGER, played_at REAL, seconds REAL)")
            m.execute("INSERT INTO playlists (id, name, user_id) VALUES (5, 'Mine', 1)")
            m.execute("INSERT INTO playlist_tracks (playlist_id, beets_id, position) VALUES (5, 99, 0)")
            m.execute("INSERT INTO playlist_tracks (playlist_id, beets_id, position) VALUES (5, 10, 1)")
            m.execute("INSERT INTO user_likes (user_id, beets_id) VALUES (1, 10)")
            m.execute("INSERT INTO synced_plays (user_id, beets_id, played_at, seconds) VALUES (1, 10, 1, 100)")

    def tearDown(self):
        with database.get_conn() as m:
            for t in ("playlists", "playlist_tracks", "user_likes", "synced_plays", "gone_tracks"):
                m.execute(f"DELETE FROM {t}")

    def test_deleted_then_got_again_in_a_better_copy(self):
        import beets_library as bl
        bl.note_ids(self.db)
        song_keys.forget(10, self.db)
        self.c.execute("DELETE FROM items WHERE id = 10")
        with database.get_conn() as m:                   # what the delete does
            m.execute("DELETE FROM playlist_tracks WHERE beets_id = 10")
            m.execute("DELETE FROM user_likes WHERE beets_id = 10")
        self.c.execute("INSERT INTO items VALUES (11, ?, 'Song (Remastered)', 'Artist', 'Artist', 201, '')",
                       (b"/m/a.flac",))
        self.c.commit()
        bl.fresh_ids([11], self.db)
        with database.get_conn() as m:
            self.assertEqual(m.execute("SELECT beets_id FROM user_likes").fetchone()["beets_id"], 11)
            self.assertEqual([(r["beets_id"], r["position"]) for r in m.execute(
                "SELECT beets_id, position FROM playlist_tracks ORDER BY position")], [(99, 0), (11, 1)])
            self.assertEqual(m.execute("SELECT beets_id FROM synced_plays").fetchone()["beets_id"], 11)

    def test_another_song_gets_nothing(self):
        song_keys.forget(10, self.db)
        self.c.execute("INSERT INTO items VALUES (12, ?, 'Song', 'Artist', 'Artist', 320, '')", (b"/m/live.mp3",))
        self.c.commit()
        self.assertEqual(song_keys.carry([12], self.db), {})


if __name__ == "__main__":
    unittest.main()
