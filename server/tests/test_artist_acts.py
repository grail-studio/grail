import unittest
from unittest import mock

import artist_acts
import beets_library as bl


class SplitWithActs(unittest.TestCase):
    def setUp(self):
        known = {"курган & agregat": [True, 0], "bicep & hammer": [False, 0]}
        p = mock.patch.object(artist_acts, "_known", known)
        p.start()
        self.addCleanup(p.stop)

    def test_a_band_stays_whole(self):
        self.assertEqual(bl._split_artist_names("Курган & Agregat"), ["Курган & Agregat"])
        self.assertEqual(bl._split_artist_names("Курган & Agregat feat. Даша Астафьева"),
                         ["Курган & Agregat", "Даша Астафьева"])

    def test_a_pairing_splits(self):
        self.assertEqual(bl._split_artist_names("Bicep & Hammer"), ["Bicep", "Hammer"])
        self.assertEqual(bl._split_artist_names("Sub Focus & Katy B"), ["Sub Focus", "Katy B"])

    def test_what_to_ask_about(self):
        self.assertEqual(bl._maybe_acts("Курган & Agregat feat. Даша"), ["Курган & Agregat"])
        self.assertEqual(bl._maybe_acts("Eminem feat. Nate Dogg"), [])


if __name__ == "__main__":
    unittest.main()
