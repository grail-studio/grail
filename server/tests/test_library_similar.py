import random
import unittest

import library_similar as ls


class GenreWords(unittest.TestCase):
    def test_spellings_meet(self):
        self.assertIn("hiphop", ls.genre_words("Hip-Hop"))
        self.assertIn("hiphop", ls.genre_words("Rap"))
        self.assertEqual(ls.genre_words("Drum And Bass\\␀Électronique"),
                         {"drumandbass", "electronic"})
        self.assertIn("rock", ls.genre_words("Grunge"))

    def test_trip_hop_is_not_hip_hop(self):
        self.assertEqual(ls._genre_score(ls.genre_words("Trip Hop"), ls.genre_words("Hip Hop")), 0)


class Rank(unittest.TestCase):
    def items(self):
        rows = [(1, "nirvana", "Grunge"), (2, "nirvana", "Grunge"), (3, "foo fighters", "Rock"),
                (4, "katy perry", "Teen Pop"), (5, "nirvana", "Grunge"), (6, "nirvana", "Grunge"),
                (7, "nirvana", "Grunge"), (8, "pretty reckless", "Post-Grunge"), (9, "bicep", "House")]
        return [{"id": i, "artist": a, "genres": g, "year": 1994} for i, a, g in rows]

    def test_alike_first_and_spread(self):
        items = self.items()
        ids = ls.rank(items[0], items, {"foo fighters": 0.9}, 10, random.Random(1))
        self.assertNotIn(1, ids)
        self.assertNotIn(4, ids)            # nothing in common
        self.assertNotIn(9, ids)
        self.assertEqual(sum(1 for i in ids if i in (2, 5, 6, 7)), ls.SAME_ARTIST_MAX)
        by = {it["id"]: it["artist"] for it in items}
        arts = [by[i] for i in ids]
        # Spread while there's another artist to put between.
        self.assertEqual(arts[:4], ["foo fighters", "nirvana", "pretty reckless", "nirvana"])
        self.assertEqual(arts[0], "foo fighters")


if __name__ == "__main__":
    unittest.main()


class FewNeighbours(unittest.TestCase):
    def test_an_untagged_artist_borrows_its_neighbours_genres_and_fills_up(self):
        items = [{"id": 1, "artist": "paul", "genres": "", "year": 2020}]
        items += [{"id": 10 + i, "artist": "bicep", "genres": "house", "year": 2020} for i in range(10)]
        items += [{"id": 30 + i, "artist": "other", "genres": "house", "year": 2019} for i in range(10)]
        items += [{"id": 50 + i, "artist": "metal", "genres": "metal", "year": 2020} for i in range(10)]
        out = ls.rank(items[0], items, {"bicep": 0.9}, 20, random.Random(1))
        self.assertEqual(len(out), 2 * 2 * ls.PER_ARTIST_MAX)   # two artists, each up to twice the usual
        self.assertFalse(any(50 <= t < 60 for t in out))
        self.assertTrue(any(30 <= t < 40 for t in out))


class Likeness(unittest.TestCase):
    def test_alike_scores_higher_and_no_genres_means_no_opinion(self):
        rows = [
            {"id": 1, "albumartist": "A", "artist": "A", "genres": "house", "year": 2020},
            {"id": 2, "albumartist": "B", "artist": "B", "genres": "deep house", "year": 2019},
            {"id": 3, "albumartist": "C", "artist": "C", "genres": "metal", "year": 1990},
            {"id": 4, "albumartist": "D", "artist": "D", "genres": "", "year": 2020},
        ]
        like = ls.likeness(1, rows)
        self.assertGreater(like[2], like[3])
        self.assertEqual(ls.likeness(4, rows), {})


class BySound(unittest.TestCase):
    def test_mood_beats_genre_and_the_list_flows(self):
        import numpy as np
        def v(*x):
            a = np.array(x, np.float32); return a / np.linalg.norm(a)
        # standard scores, in sound.MOODS order
        calm = np.array([-1.0, 0, 0.5, 1.5, -1, -1, -0.5, -1.5], np.float32)
        hard = np.array([1.5, 0, -0.5, -1.2, 1, 1, 0.2, 1.5], np.float32)
        items = [{"id": i, "artist": f"a{i}", "genres": "hip hop", "year": 2015} for i in range(1, 6)]
        sound = {1: (v(1, 0, 0), hard), 2: (v(0.9, 0.1, 0), hard), 3: (v(0.95, 0, 0.1), calm),
                 4: (v(0.7, 0.3, 0), hard), 5: (v(0, 1, 0), calm)}
        out = ls.rank(items[0], items, {}, 4, random.Random(1), sound=sound)
        self.assertEqual(out[:2], [2, 4])           # alike and as hard, before the calm one alike in sound
        self.assertLess(out.index(4), out.index(3))


class BlockedInLibrary(unittest.TestCase):
    def test_a_blocked_artist_or_guest_is_never_played(self):
        from unittest import mock
        from search import country_block
        from player.state import PlayerState
        with mock.patch.object(country_block, "_cached_verdict", lambda n: n == "Земфира"):
            self.assertTrue(country_block.track_blocked("Eminem feat. Земфира"))
            self.assertFalse(country_block.track_blocked("Бумбокс"))
            rows = [{"id": 1, "artist": "Земфира", "albumartist": ""},
                    {"id": 2, "artist": "Eminem", "albumartist": "Eminem"}]
            self.assertEqual(country_block.blocked_ids(rows), {1})
            self.assertTrue(PlayerState._banned({"id": 1, "artist": "Земфира"}))
