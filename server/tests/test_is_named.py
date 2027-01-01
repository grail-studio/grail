import unittest
from types import SimpleNamespace

from downloader.best import is_named


def _copy(path):
    return SimpleNamespace(extra={"remote_path": path}, title=path)


class IsNamedTest(unittest.TestCase):
    def test_a_longer_other_song_is_not_it(self):
        self.assertFalse(is_named(_copy(r"x\Linda Hayes - Atomic Baby\25 - Take The Hand Of A Fool (Bonus Track).mp3"), "FOOL", "Hayes & Y"))
        self.assertFalse(is_named(_copy(r"x\Bob Hayes - Fool Number Three.mp3"), "FOOL", "Hayes & Y"))
        self.assertFalse(is_named(_copy(r"x\Frank Ocean\Lost In Translation.mp3"), "Lost", "Frank Ocean"))

    def test_the_song_itself_is(self):
        for path, title, artist in [
            (r"x\Hayes & Y - FOOL.mp3", "FOOL", "Hayes & Y"),
            (r"x\FOOL\01 FOOL.flac", "FOOL", "Hayes & Y"),
            (r"m\Three Days Grace - Human - 03 - Fallen Angel.flac", "Fallen Angel", "Three Days Grace"),
            (r"r\The Director, Boston Bun, Boreal - Atomic Sunset (Original Mix).mp3", "Atomic Sunset", "Boston Bun"),
            (r"x\09. Three Little Birds.flac", "Three Little Birds", "Bob Marley"),
            (r"x\Misha Biork - Hurricane (feat. Someone).mp3", "Hurricane", "Misha Biork"),
            (r"x\01 - Swimming Paul - VHS.flac", "Vhs", "Swimming Paul"),
        ]:
            self.assertTrue(is_named(_copy(path), title, artist), path)


class ByArtistTest(unittest.TestCase):
    def test_someone_elses_song_of_that_name_is_not_it(self):
        from downloader.best import by_artist
        other = _copy(r"L2jLiga/music\Вячеслав Мясников\Родина моя (2021) [FLAC Lossless]"
                      r"\Вячеслав Мясников - Родина моя - 07 - Небо Италии.flac")
        self.assertFalse(by_artist(other, "Один в каное"))
        self.assertFalse(by_artist(_copy(r"CD\VA - 1995\05. Ю. Гуляев - Обнимая небо.flac"), "Один в каное"))

    def test_the_artist_in_any_script_is(self):
        from downloader.best import by_artist
        for path, artist in [
            (r"m\Один в каное\2016 - Один в каное\01 - Небо.flac", "Один в каное"),
            (r"m\Odyn v Kanoe - Odyn v Kanoe (2016)\01 Nebo.flac", "Один в каное"),
            (r"m\Massive Attack\Mezzanine\01 Angel.flac", "Massive Attack"),
            (r"m\Kendrick\GNX\man at the garden.flac", "Kendrick Lamar"),
            (r"m\U2\Boy\01 I Will Follow.flac", "U2"),
        ]:
            self.assertTrue(by_artist(_copy(path), artist), path)
        self.assertTrue(by_artist(_copy(r"x\01 Song.flac"), ""))


if __name__ == "__main__":
    unittest.main()
