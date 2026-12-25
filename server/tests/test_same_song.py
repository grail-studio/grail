import os, shutil, subprocess, tempfile, unittest
from pathlib import Path

from downloader.manager import _one_per_song
from metadata.postprocess import PostProcessor


def _tone(path: Path, seconds: float, title: str, codec=("-c:a", "flac")) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=d={seconds}",
                    *codec, "-metadata", f"title={title}", str(path)], check=True)


class OnePerSong(unittest.TestCase):
    def test_copy_mark_is_dropped(self):
        files = [{"filename": "A\\Contact\\Sub Focus - Fade (1).flac", "quality_rating": 5},
                 {"filename": "A\\Contact\\Sub Focus - Fade.flac", "quality_rating": 5},
                 {"filename": "A\\Contact\\Sub Focus - Elevate.flac", "quality_rating": 5}]
        kept = [f["filename"].rsplit("\\", 1)[1] for f in _one_per_song(files)]
        self.assertEqual(kept, ["Sub Focus - Fade.flac", "Sub Focus - Elevate.flac"])

    def test_better_copy_wins(self):
        files = [{"filename": "x/Fade.mp3", "quality_rating": 2}, {"filename": "x/Fade (1).flac", "quality_rating": 5}]
        self.assertEqual([f["filename"] for f in _one_per_song(files)], ["x/Fade (1).flac"])

    def test_different_songs_stay(self):
        files = [{"filename": "x/01 - Intro.flac"}, {"filename": "x/02 - Outro.flac"}]
        self.assertEqual(len(_one_per_song(files)), 2)


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class SameSong(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_same_title_and_length(self):
        a, b = self.d / "a.flac", self.d / "b.flac"
        _tone(a, 5, "Fade"); _tone(b, 6, "Fade")
        self.assertTrue(PostProcessor._same_song(a, b, {"title": "Fade"}))

    def test_other_title_or_length_is_not(self):
        a, b, c = self.d / "a.flac", self.d / "b.flac", self.d / "c.flac"
        _tone(a, 5, "R U Mine?"); _tone(b, 5, "Snap Out of It"); _tone(c, 20, "R U Mine?")
        self.assertFalse(PostProcessor._same_song(a, b, {"title": "Snap Out of It"}))
        self.assertFalse(PostProcessor._same_song(a, c, {"title": "R U Mine?"}))

    def test_lossless_ranks_higher(self):
        a, b = self.d / "a.flac", self.d / "b.mp3"
        _tone(a, 2, "x"); _tone(b, 2, "x", ("-c:a", "libmp3lame", "-b:a", "320k"))
        self.assertGreater(PostProcessor._sound_rank(a), PostProcessor._sound_rank(b))


class AlbumArtistInLibrary(unittest.TestCase):
    def setUp(self):
        import sqlite3
        from config import config
        self.d = Path(tempfile.mkdtemp())
        self.old, config.beets.db_path = config.beets.db_path, self.d / "lib.db"
        c = sqlite3.connect(config.beets.db_path)
        c.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, album TEXT, albumartist TEXT, artist TEXT)")
        rows = [("9 months & 50 hours", "Fred again..", "LATIN MAFIA & Fred again..")] * 3 + [
                ("9 months & 50 hours", "Fred again.", "Fred again.. & LATIN MAFIA"),
                ("Greatest Hits", "Queen", "Queen")]
        c.executemany("INSERT INTO items (album, albumartist, artist) VALUES (?,?,?)", rows)
        c.commit(); c.close()

    def tearDown(self):
        from config import config
        config.beets.db_path = self.old
        shutil.rmtree(self.d)

    def test_spelling_and_feature_join_the_album(self):
        from beets_library import album_artist_in_library as home
        self.assertEqual(home("9 months & 50 hours", "Fred again."), "Fred again..")
        self.assertEqual(home("9 months & 50 hours", "LATIN MAFIA", "LATIN MAFIA & Fred again.."), "Fred again..")

    def test_other_artist_or_album_is_left_alone(self):
        from beets_library import album_artist_in_library as home
        self.assertEqual(home("Greatest Hits", "ABBA"), "")
        self.assertEqual(home("Secret Life", "Fred again.."), "")


if __name__ == "__main__":
    unittest.main()
