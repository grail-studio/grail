import asyncio
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

from search import deezer  # noqa: E402


class KeptPages(unittest.TestCase):
    def test_a_kept_page_shows_at_once_and_is_refreshed_when_old(self):
        async def go():
            c = deezer.DeezerClient()
            calls = []

            async def fetch(key, path, params):
                calls.append(path)
                data = {"id": 1, "n": len(calls)}
                deezer._disk_set(key, data)
                return data
            with mock.patch.object(c, "_fetch", side_effect=fetch):
                first = await c._get("/artist/1")          # nothing kept: asked
                c._cache.clear()
                # An hour and more later: the kept one at once, asked again behind.
                raw = database.mb_cache_get("dz:/artist/1?")
                with mock.patch.object(deezer.time, "time", return_value=time.time() + 2 * 3600):
                    second = await c._get("/artist/1")
                await asyncio.sleep(0.05)
            return first, second, calls, raw
        first, second, calls, raw = asyncio.run(go())
        self.assertIsNotNone(raw)
        self.assertEqual(second, first)
        self.assertEqual(calls, ["/artist/1", "/artist/1"])

    def test_searches_for_tracks_are_not_kept(self):
        self.assertFalse(deezer._kept("/search/track"))
        self.assertTrue(deezer._kept("/album/5"))


if __name__ == "__main__":
    unittest.main()
