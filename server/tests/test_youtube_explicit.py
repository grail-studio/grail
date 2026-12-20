"""YouTube: the original words win over the censored cut of the same song."""
import unittest

from search.models import SearchResult
from search.youtube import _is_censored, _prefer_explicit, _rank


def song(vid, title, explicit, rank=100, artist="Eminem", kind="song"):
    return SearchResult(source="youtube", source_id=vid, title=title, artist=artist,
                        extra={"rank": rank, "kind": kind, "explicit": explicit})


class ExplicitTest(unittest.TestCase):
    def best(self, *results, query="Eminem Superman"):
        results = list(results)
        _prefer_explicit(results, query)
        return max(results, key=lambda r: r.extra["rank"])

    def test_original_beats_its_clean_twin(self):
        for badge in (False, None):
            clean = song("clean", "Superman", badge, rank=115)
            got = self.best(clean, song("orig", "Superman (feat. Dina Rae)", True))
            self.assertEqual(got.source_id, "orig")
            self.assertEqual(clean.extra["censored"], badge is False)

    def test_song_without_explicit_twin_is_left_alone(self):
        a = song("a", "Mockingbird", False)
        self.assertEqual(self.best(a, song("b", "FACK", True, rank=90)).source_id, "a")
        self.assertNotIn("censored", a.extra)

    def test_asked_for_song_beats_the_artists_other_songs(self):
        def rank(title, found_artist):
            return _rank(kind="song", title=title, uploader="", artist="Eminem", query="Eminem Superman",
                         duration=None, expected_s=None, found_artist=found_artist, wanted_track="Superman")
        # The details of the right one failed to load, the other one's didn't.
        self.assertGreater(rank("Superman (feat. Dina Rae)", ""), rank("Without Me", "Eminem"))

    def test_titles(self):
        for t in ("X (Clean)", "X [Clean Version]", "X (Radio Edit)", "X (Censored)"):
            self.assertTrue(_is_censored(t), t)
        for t in ("Clean", "Clean Bandit - Rather Be", "X (Uncensored)", "X (Explicit)"):
            self.assertFalse(_is_censored(t), t)


if __name__ == "__main__":
    unittest.main()
