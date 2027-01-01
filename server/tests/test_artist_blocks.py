import os
import tempfile
import unittest

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

import artist_blocks  # noqa: E402


class ArtistBlocks(unittest.TestCase):
    def setUp(self):
        artist_blocks._memo.clear()
        for k in ("blocked_artists", "hidden_artists:u:5", "hidden_artists:u:6"):
            database.kv_set(k, "[]")

    def test_hidden_is_for_that_person_only(self):
        artist_blocks.hide(5, "Some Band")
        self.assertEqual(artist_blocks.hidden(5), ["Some Band"])
        self.assertEqual(artist_blocks.hidden(6), [])
        artist_blocks.hide(5, "some band", on=False)
        self.assertEqual(artist_blocks.hidden(5), [])

    def test_left_out_of_an_answer(self):
        artist_blocks.hide(5, "Some Band")
        folded = artist_blocks.hidden_set(5)
        data = {"tracks": [{"id": 1, "artist": "Some Band"}, {"id": 2, "artist": "Other"},
                           {"id": 3, "artist": "Other feat. Some Band"}],
                "artists": [{"name": "SOME BAND"}, {"name": "Other"}],
                "title": "Some Band"}
        out = artist_blocks.strip(data, folded)
        self.assertEqual([t["id"] for t in out["tracks"]], [2])
        self.assertEqual([a["name"] for a in out["artists"]], ["Other"])
        self.assertEqual(out["title"], "Some Band")
        rows = [{"id": 1, "artist": "x", "albumartist": "Some Band"}, {"id": 2, "artist": "y"}]
        self.assertEqual(artist_blocks.hidden_ids(5, rows), {1})

    def test_blocked_counts_as_a_blocked_country(self):
        from search import country_block
        self.assertFalse(country_block.track_blocked("Some Latin Band"))
        artist_blocks.block("Some Latin Band")
        self.assertTrue(country_block.track_blocked("Some Latin Band"))
        self.assertTrue(country_block.track_blocked("Someone feat. Some Latin Band"))
        artist_blocks.block("Some Latin Band", on=False)
        self.assertFalse(country_block.track_blocked("Some Latin Band"))


if __name__ == "__main__":
    unittest.main()
