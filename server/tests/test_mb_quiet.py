"""While MusicBrainz is down Grail doesn't keep asking it (downloads sat at 99%)."""
import time
import unittest

import musicbrainzngs

from search import musicbrainz as mb


class QuietWhileDown(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        self.real = mb._safe_read

        def down(*a, **k):
            self.calls += 1
            raise musicbrainzngs.NetworkError(cause=ConnectionError("503"))
        mb._safe_read = down
        mb._outage_at = 0.0

    def tearDown(self):
        mb._safe_read = self.real
        mb._outage_at = 0.0

    def test_after_a_failure_no_more_questions_for_a_while(self):
        start = time.time()
        for _ in range(3):
            with self.assertRaises(musicbrainzngs.NetworkError):
                musicbrainzngs.musicbrainz._safe_read(None, None)
        self.assertEqual(self.calls, 1)
        self.assertTrue(mb.failed_since(start))
        self.assertLess(time.time() - start, 1)

    def test_the_check_still_asks(self):
        mb._outage_at = time.time()
        self.assertFalse(mb.reachable())
        self.assertEqual(self.calls, 1)


if __name__ == "__main__":
    unittest.main()
