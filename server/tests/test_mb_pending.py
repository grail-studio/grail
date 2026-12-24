import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()

import musicbrainzngs  # noqa: E402

from metadata import mb_pending  # noqa: E402
from metadata.postprocess import PostProcessor  # noqa: E402
from search import musicbrainz  # noqa: E402


class Outage(unittest.TestCase):
    def test_503_counts_a_404_does_not(self):
        t = time.time()
        musicbrainz.note_failure(musicbrainzngs.ResponseError(cause=mock.Mock(code=404)))
        self.assertFalse(musicbrainz.failed_since(t))
        musicbrainz.note_failure(musicbrainzngs.ResponseError(cause=mock.Mock(code=503)))
        self.assertTrue(musicbrainz.failed_since(t))


class TaggedWhileMusicBrainzIsDown(unittest.IsolatedAsyncioTestCase):
    async def _tag(self, mb_down: bool, found: bool = False):
        pp = PostProcessor()
        fields = {"title": "Song", "artist": "Band", "albumartist": "Band", "album": "",
                  "year": None, "track": None, "disc": 1}
        dest = Path(tempfile.mkdtemp()) / f"song-{mb_down}.flac"
        seen = {}

        async def resolve(item, path):
            if mb_down:
                musicbrainz.note_failure(musicbrainzngs.NetworkError())
            return dict(fields), ("rel-1" if found else ""), ""

        async def apply(path, f, rm, rgm):
            seen.update(f)
            return dest, None

        class Deezer:
            async def track_tags(self, artist, title):
                return {"album": "Record", "year": 2020, "track": 3, "disc": 1, "cover_url": "http://x/c.jpg"}

        pp._deezer = Deezer()
        with mock.patch.object(pp, "resolve_fields", resolve), \
             mock.patch.object(pp, "apply_fields", apply), \
             mock.patch.object(pp, "_embed_cover_from_url", mock.AsyncMock(return_value=True)) as cover:
            await pp.tag_and_move(dest, {})
        return seen, dest, cover

    async def test_down_takes_deezer_tags_and_queues(self):
        seen, dest, cover = await self._tag(mb_down=True)
        self.assertEqual((seen["album"], seen["year"], seen["track"]), ("Record", 2020, 3))
        cover.assert_awaited_once()
        self.assertIn(str(dest), mb_pending.pending())

    async def test_found_leaves_tags_alone(self):
        musicbrainz._outage_at = 0.0
        seen, dest, cover = await self._tag(mb_down=False, found=True)
        self.assertEqual((seen["album"], seen["year"]), ("", None))
        cover.assert_not_awaited()
        self.assertNotIn(str(dest), mb_pending.pending())

    async def test_unknown_to_musicbrainz_takes_deezer_without_queueing(self):
        musicbrainz._outage_at = 0.0
        seen, dest, cover = await self._tag(mb_down=False)
        self.assertEqual((seen["album"], seen["year"], seen["track"]), ("Record", 2020, 3))
        cover.assert_awaited_once()
        self.assertNotIn(str(dest), mb_pending.pending())

    async def test_gone_file_leaves_the_list(self):
        mb_pending.mark("/nowhere/gone.flac")
        with mock.patch("beets_library.get_locked_paths", return_value=set()):
            await mb_pending.finish(["/nowhere/gone.flac"])
        self.assertNotIn("/nowhere/gone.flac", mb_pending.pending())


if __name__ == "__main__":
    unittest.main()
