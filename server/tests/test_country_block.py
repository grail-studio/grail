import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

from search import country_block  # noqa: E402


class WhenMusicBrainzIsAway(unittest.IsolatedAsyncioTestCase):
    async def _blocked(self, names, wikidata):
        async def mb_down(_names):
            raise OSError("HTTP Error 503: Service Temporarily Unavailable")

        async def no_languages(_names):
            return None

        with mock.patch.object(country_block, "_lookup", mb_down), \
             mock.patch.object(country_block, "_wikidata_countries", wikidata), \
             mock.patch.object(country_block, "_languages", no_languages), \
             mock.patch.object(country_block, "_deezer_language", lambda n: ""):
            return await country_block.blocked(names, wait=3)

    async def test_wikidata_decides_instead(self):
        blocked, unchecked = await self._blocked(
            ["Little Big WD", "Kalush WD"],
            lambda names: {"little big wd": "RU", "kalush wd": "UA"})
        self.assertEqual((blocked, unchecked), ({"Little Big WD"}, set()))

    async def test_both_away_hides_unchecked_cyrillic(self):
        def wikidata_down(_names):
            raise OSError("timed out")
        hidden_before = country_block.hidden_names
        with mock.patch.object(country_block, "_lookup", side_effect=OSError("503")), \
             mock.patch.object(country_block, "_wikidata_countries", wikidata_down), \
             mock.patch.object(country_block, "_deezer_language", lambda n: ""):
            hidden = await hidden_before(["Певец Безымянный", "Some Band"], wait=2)
        self.assertEqual(hidden, {"Певец Безымянный"})


if __name__ == "__main__":
    unittest.main()
