import unittest
from unittest import mock

import numpy as np

import moods
from sound import MOODS


def _profiles():
    """Two kinds of calm music and some energetic tracks, by distinct artists."""
    rng = np.random.default_rng(0)
    out, items = {}, {}
    at = {m: i for i, m in enumerate(MOODS)}
    kinds = [("calm", 0), ("calm", 1), ("energy", 2)]
    tid = 0
    for mood, axis in kinds:
        for n in range(30):
            tid += 1
            v = rng.normal(0, 0.05, 16).astype(np.float32)
            v[axis] += 1.0
            v /= np.linalg.norm(v)
            m = np.zeros(len(MOODS), np.float32)
            if mood == "calm":
                m[at["relaxed"]], m[at["arousal"]], m[at["aggressive"]] = 1.5, -1.5, -1.0
            else:
                m[at["arousal"]], m[at["relaxed"]], m[at["danceable"]] = 1.8, -1.0, 0.5
            out[tid] = (v, m)
            items[tid] = {"id": tid, "title": f"Song {tid}", "artist": f"Artist {axis}-{n % 10}",
                          "albumartist": "", "album": "", "length": 200}
    return out, items


class MoodLists(unittest.TestCase):
    def setUp(self):
        moods._cache = None
        self.profiles, self.items = _profiles()
        for p in (mock.patch("sound.profiles", return_value=self.profiles),
                  mock.patch("sound.stamp", return_value=(len(self.profiles), 1.0)),
                  mock.patch("moods._spoken", return_value=set())):
            p.start()
            self.addCleanup(p.stop)

    def test_one_kind_of_music_a_list_and_no_track_twice(self):
        out = moods._moods(self.items)
        self.assertEqual([p["title"] for p in out].count("Calm"), 2)
        seen = []
        for p in out:
            axes = {self.items[r["id"]]["artist"].split()[1][0] for r in p["items"]}
            self.assertEqual(len(axes), 1, p["subtitle"])
            seen += [r["id"] for r in p["items"]]
        self.assertEqual(len(seen), len(set(seen)))

    def test_interludes_and_short_pieces_are_left_out(self):
        self.items[1]["title"] = "Hackney (interlude)"
        self.items[2]["length"] = 40
        ids = {r["id"] for p in moods._moods(self.items) for r in p["items"]}
        self.assertNotIn(1, ids)
        self.assertNotIn(2, ids)

    def test_the_lead_artist_counts_once(self):
        self.assertEqual(moods._lead({"artist": "Fred again.. & Brian Eno"}), "Fred again..")
        self.assertEqual(moods._lead({"artist": "Maroon 5 feat. Christina Aguilera"}), "Maroon 5")


if __name__ == "__main__":
    unittest.main()
