import json
import os
import tempfile
import unittest

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

import lyrics_sense  # noqa: E402


class LyricsSense(unittest.TestCase):
    def test_words_without_times(self):
        self.assertEqual(lyrics_sense.clean("[00:12.34] Hello\n\n[01:02.00] world\n"), "Hello world")

    def test_a_theme_is_what_a_song_is_more_about_than_most(self):
        with database.get_conn() as c:
            c.execute(lyrics_sense._SCHEMA)
            c.execute("DELETE FROM track_lyrics")
            base = {k: 0.80 for k in lyrics_sense.THEMES}
            for i in range(1, 21):
                t = dict(base, love=0.80 + (0.001 * i))
                c.execute("INSERT INTO track_lyrics VALUES (?, 'h', NULL, ?, 0)", (i, json.dumps(t)))
            c.execute("INSERT INTO track_lyrics VALUES (99, 'h', NULL, ?, 0)",
                      (json.dumps(dict(base, war=0.95, love=0.79)),))
        themes = lyrics_sense.track_themes()
        self.assertEqual(themes[99][0], "war")
        self.assertIn("love", themes[20])
        self.assertNotIn(1, themes)


if __name__ == "__main__":
    unittest.main()


class WordsInSimilar(unittest.TestCase):
    def test_a_song_about_the_same_ranks_higher(self):
        import numpy as np
        import library_similar as ls
        seed = {"id": 1, "artist": "a", "genres": "rock", "year": 2000}
        items = [seed] + [{"id": i, "artist": f"b{i}", "genres": "rock", "year": 2000} for i in (2, 3)]
        v = lambda *x: (np.array(x, np.float32), np.zeros(16, np.float32))
        words = {1: v(1, 0), 2: v(0, 1), 3: v(1, 0)}
        import random
        for s in range(5):
            self.assertEqual(ls.rank(seed, items, {}, 2, rng=random.Random(s), words=words)[0], 3)
