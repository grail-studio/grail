import unittest

import numpy as np

import hum


def song(rng, n=1200):
    """A made-up tune: notes held 0.3-0.8 s, steps of a few semitones, rests."""
    out = []
    note = 60.0
    while len(out) < n:
        note = float(np.clip(note + rng.choice([-5, -3, -2, -1, 1, 2, 3, 4]), 48, 76))
        out += [note] * int(rng.integers(3, 9))
        if rng.random() < 0.15:
            out += [np.nan] * int(rng.integers(3, 12))
    return np.array(out[:n], np.float32)


class Matching(unittest.TestCase):
    def test_a_hummed_piece_finds_its_song_in_another_key_and_tempo(self):
        rng = np.random.default_rng(3)
        tunes = {i: song(rng) for i in range(60)}
        ix = hum.Index(tunes)
        hits = 0
        for i in range(0, 60, 6):
            part = tunes[i][400:520]
            slow = np.repeat(part, 2)[::2][:len(part)]          # a little off in time
            q = np.interp(np.linspace(0, len(slow) - 1, int(len(slow) * 1.1)), np.arange(len(slow)), slow)
            q = q + 4.0 + rng.normal(0, 0.3, len(q))            # another key, a shaky voice
            found = ix.search(q.astype(np.float32), 3)
            hits += found[0][0] == i
        self.assertGreaterEqual(hits, 8)

    def test_pieces_are_key_free(self):
        rng = np.random.default_rng(4)
        t = song(rng, 300)
        a = hum.pieces(t, 60, 5)
        b = hum.pieces(t + 7, 60, 5)
        self.assertTrue(len(a))
        np.testing.assert_allclose(a, b, atol=1e-4)

    def test_nothing_sung_finds_nothing(self):
        ix = hum.Index({1: song(np.random.default_rng(5))})
        self.assertEqual(ix.search(np.full(100, np.nan, np.float32)), [])


if __name__ == "__main__":
    unittest.main()
