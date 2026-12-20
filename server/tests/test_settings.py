"""settings.py: where a value comes from, how it is saved, what is refused."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import settings


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.file = Path(self.dir.name) / "settings.yml"
        self.p = mock.patch.object(settings, "path", lambda: self.file)
        self.p.start()
        settings._cache = None
        settings._cache_mtime = None

    def tearDown(self):
        self.p.stop()
        self.dir.cleanup()

    def test_default_then_file_then_environment(self):
        self.assertEqual(settings.get("theaudiodb_api_key"), "123")
        settings.update({"theaudiodb_api_key": "mine"})
        self.assertEqual(settings.get("theaudiodb_api_key"), "mine")
        with mock.patch.dict(os.environ, {"THEAUDIODB_API_KEY": "env"}):
            self.assertEqual(settings.get("theaudiodb_api_key"), "env")
            self.assertTrue(settings.from_env("theaudiodb_api_key"))
            # A value pinned by the environment is not overwritten from the UI.
            settings.update({"theaudiodb_api_key": "ui"})
        self.assertEqual(settings.get("theaudiodb_api_key"), "mine")

    def test_empty_removes_and_file_is_private(self):
        settings.update({"musicbrainz_contact": "someone", "acoustid_api_key": "secret"})
        self.assertEqual(oct(self.file.stat().st_mode & 0o777), "0o600")
        settings.update({"musicbrainz_contact": ""})
        self.assertEqual(settings.get("musicbrainz_contact"), "")
        self.assertEqual(settings.get("acoustid_api_key"), "secret")

    def test_bool_written_as_yaml_bool(self):
        settings.update({"youtube_enabled": "false"})
        self.assertIn("youtube_enabled: false", self.file.read_text())
        self.assertFalse(settings.get_bool("youtube_enabled"))

    def test_unknown_keys_refused(self):
        with self.assertRaises(ValueError):
            settings.update({"nope": "1"})
        with self.assertRaises(ValueError):
            settings.set_raw_text("nope: 1\n")
        with self.assertRaises(Exception):
            settings.set_raw_text("- a list\n- not a mapping\n")

    def test_hand_edit_is_picked_up(self):
        settings.update({"musicbrainz_contact": "a"})
        self.assertEqual(settings.get("musicbrainz_contact"), "a")
        self.file.write_text("musicbrainz_contact: b\n")
        os.utime(self.file, (1, 1))        # a different mtime, as an editor would leave
        self.assertEqual(settings.get("musicbrainz_contact"), "b")

    def test_secrets_not_in_public_view(self):
        settings.update({"acoustid_api_key": "secret"})
        row = next(r for r in settings.public_view() if r["key"] == "acoustid_api_key")
        self.assertEqual(row["value"], "")
        self.assertTrue(row["is_set"])

    def test_blocked_countries_parsed(self):
        self.assertEqual(settings.blocked_countries(), set())
        settings.update({"blocked_countries": "xx; yy , zz"})
        self.assertEqual(settings.blocked_countries(), {"XX", "YY", "ZZ"})

    def test_russia_always_blocked(self):
        from search import country_block
        self.assertEqual(country_block.blocked_set(), {"RU"})
        settings.update({"blocked_countries": "xx"})
        self.assertEqual(country_block.blocked_set(), {"RU", "XX"})


if __name__ == "__main__":
    unittest.main()


class CountryBlockDownloadTests(unittest.TestCase):
    def test_split_artists(self):
        from search.country_block import split_artists
        self.assertEqual(split_artists("A feat. B"), ["A feat. B", "A", "B"])
        self.assertEqual(split_artists("Song (feat. X)"), ["Song (feat. X)", "Song", "X"])
        self.assertEqual(split_artists("Earth, Wind & Fire"), ["Earth, Wind & Fire"])
        self.assertEqual(split_artists("Solo"), ["Solo"])

    def test_russian_letters_block_without_lookup(self):
        import asyncio
        from search import country_block
        # Unknown to MusicBrainz (empty answer): Russian-only letters decide.
        with mock.patch.object(country_block, "mb_cache_get", return_value=""):
            hit = asyncio.run(country_block.any_blocked("Сектор Газы", wait=0))
        self.assertEqual(hit, "Сектор Газы")

    def test_musicbrainz_country_wins_over_letters(self):
        import asyncio
        from search import country_block
        with mock.patch.object(country_block, "mb_cache_get", return_value="UA"):
            hit = asyncio.run(country_block.any_blocked("Валентин Стрыкало", wait=0))
        self.assertIsNone(hit)
