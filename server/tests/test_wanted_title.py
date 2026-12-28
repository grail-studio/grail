import asyncio
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import database  # noqa: E402

database.init_db()


class SearchAgainByWhatWasAsked(unittest.TestCase):
    def test_elsewhere_searches_the_wanted_title(self):
        from downloader import best
        item = {"id": 7, "title": "01 - Song (Live at Wembley) [peer rip]", "artist": "Peer Tags",
                "wanted_title": "Song", "wanted_artist": "Real Artist",
                "download_url": "soulseek://bob/x.flac", "candidates_json": None}
        asked = {}

        class Engine:
            async def search(self, artist, track, album, filters):
                asked.update(artist=artist, track=track)
                return [], None

        async def not_refused(*a):
            return False
        with mock.patch.object(best, "_refused", not_refused), \
             mock.patch.object(best, "_set"):
            asyncio.run(best.elsewhere("j", Engine(), None, item))
        self.assertEqual(asked, {"artist": "Real Artist", "track": "Song"})

    def test_queue_keeps_what_was_asked(self):
        i = database.enqueue_download(source="soulseek", title="01 - Song (Live)", artist="Peer",
                                      download_url="soulseek://bob/x", wanted_title="Song",
                                      wanted_artist="Real")
        row = database.get_download(i)
        self.assertEqual((row["wanted_title"], row["wanted_artist"]), ("Song", "Real"))

    def test_progress_does_not_undo_a_cancel(self):
        i = database.enqueue_download(source="soulseek", title="02 - Song", artist="A",
                                      download_url="soulseek://leah/x")
        database.cancel_download(i)
        database.update_download_status(i, database.DownloadStatus.DOWNLOADING, progress_pct=40.0)
        self.assertEqual(database.get_download(i)["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
