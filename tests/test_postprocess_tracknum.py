import unittest
from pathlib import Path

from metadata.postprocess import _leading_disc_track, _leading_track_number


class LeadingNumber(unittest.TestCase):
    def test_positions(self):
        cases = {
            "01 - Title": (None, 1),
            "7 Title": (None, 7),
            "0101. REZZ - Relax": (1, 1),
            "0212 - Song": (2, 12),
            "101 - Song": (1, 1),
            "203 Song": (2, 3),
            "1999 - Song": (None, None),
            "2017 - Song": (None, None),
            "Song": (None, None),
        }
        for stem, want in cases.items():
            self.assertEqual(_leading_disc_track(Path(stem + ".flac")), want, stem)
        self.assertEqual(_leading_track_number(Path("0101. REZZ - Relax.flac")), 1)


if __name__ == "__main__":
    unittest.main()
