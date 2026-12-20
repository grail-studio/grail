import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("MUSIC_MANAGER_DATA", tempfile.mkdtemp())

import inbox  # noqa: E402


class SafeRelative(unittest.TestCase):
    def test_keeps_album_folders(self):
        self.assertEqual(inbox.safe_relative("Artist/2020 - Album/01 Song.flac"),
                         Path("Artist/2020 - Album/01 Song.flac"))

    def test_refuses_parent_dirs(self):
        self.assertIsNone(inbox.safe_relative("../../etc/x.mp3"))
        self.assertIsNone(inbox.safe_relative("a/../../x.mp3"))

    def test_absolute_and_backslashes(self):
        self.assertEqual(inbox.safe_relative("/etc/x.mp3"), Path("etc/x.mp3"))
        self.assertEqual(inbox.safe_relative("C:\\Music\\A\\b.mp3"), Path("C_/Music/A/b.mp3"))

    def test_no_hidden_or_reserved(self):
        self.assertEqual(inbox.safe_relative("_Not added/x.mp3"), Path("Not added/x.mp3"))
        self.assertEqual(inbox.safe_relative(".hidden/.x.mp3"), Path("hidden/x.mp3"))

    def test_depth_capped(self):
        self.assertEqual(len(inbox.safe_relative("a/b/c/d/e/f.mp3").parts), 4)

    def test_empty(self):
        self.assertIsNone(inbox.safe_relative(""))


class InLibrary(unittest.TestCase):
    def test_same_track_other_format(self):
        with tempfile.TemporaryDirectory() as d:
            album = Path(d) / "A" / "2020 - B"
            album.mkdir(parents=True)
            (album / "01 - Song.mp3").write_bytes(b"x")
            self.assertEqual(inbox.Inbox._in_library(album / "01 - Song.flac"), album / "01 - Song.mp3")
            self.assertIsNone(inbox.Inbox._in_library(album / "02 - Other.flac"))


if __name__ == "__main__":
    unittest.main()
