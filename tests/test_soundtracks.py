""" "supernatural ost" finds the soundtracks, whatever Deezer calls them."""
import asyncio
import unittest

from search import soundtracks
from search.deezer import DeezerClient


def row(i, title, artist="Someone", kind="album"):
    return {"id": i, "title": title, "artist": {"name": artist}, "record_type": kind}


class Subject(unittest.TestCase):
    def test_asks_for_a_soundtrack(self):
        for q, of in {"supernatural ost": "supernatural", "Supernatural OST": "Supernatural",
                      "interstellar original motion picture soundtrack": "interstellar",
                      "ost witcher 3": "witcher 3", "arcane o.s.t.": "arcane",
                      "надприродне саундтрек": "надприродне", "тіні ост": "тіні",
                      "Interstellar (Original Motion Picture Soundtrack)": "Interstellar"}.items():
            self.assertEqual(soundtracks.subject(q), of, q)

    def test_anything_else_is_left_alone(self):
        for q in ("supernatural", "ost", "lost", "soundtrack", "ghost stories", "острів", "Океан Ельзи", "post malone"):
            self.assertIsNone(soundtracks.subject(q), q)


class Search(unittest.TestCase):
    def client(self, answers):
        c = DeezerClient()

        async def get(path, params=None):
            a = answers.get(params["q"], [])
            if isinstance(a, Exception):
                raise a
            return {"data": a, "total": 999}
        c._get = get
        return c

    answers = {
        "supernatural ost": [row(1, "Supernatural", "Santana")],
        "supernatural soundtrack": [
            row(5, "Supernatural Theme (Original Soundtrack)", kind="single"),
            row(2, "Supernatural Soundtrack, Vol. 2 (Music Inspired By the TV Series)", "The Winchester's"),
            row(6, "The Vampire Diaries Soundtrack")],
        "supernatural original soundtrack": [row(2, "Supernatural Soundtrack, Vol. 2 (Music Inspired By the TV Series)")],
        "supernatural original score": [row(3, "Supernatural (Original Score)")],
    }

    def test_soundtracks_first_each_once(self):
        page = asyncio.run(self.client(self.answers).search("albums", "supernatural ost"))
        self.assertEqual([a["deezer_id"] for a in page["items"]], [2, 3, 5, 6, 1])
        self.assertEqual(page["total"], 5)

    def test_pages(self):
        page = asyncio.run(self.client(self.answers).search("albums", "supernatural ost", 3, 3))
        self.assertEqual([a["deezer_id"] for a in page["items"]], [6, 1])

    def test_one_failed_question_is_no_failure(self):
        some = {**self.answers, "supernatural original score": RuntimeError("quota")}
        page = asyncio.run(self.client(some).search("albums", "supernatural ost"))
        self.assertEqual(page["items"][0]["deezer_id"], 2)

    def test_tracks_are_searched_as_typed(self):
        page = asyncio.run(self.client({"supernatural ost": [row(1, "X")]}).search("tracks", "supernatural ost"))
        self.assertEqual(len(page["items"]), 1)


class Various(unittest.TestCase):
    def test_nobodys_name(self):
        for name in ("Varios Artistas", "Various Artists", "V.A."):
            self.assertTrue(soundtracks.is_various(name), name)
        for name in ("", None, "The Winchester's", "Vampire Weekend"):
            self.assertFalse(soundtracks.is_various(name), name)


if __name__ == "__main__":
    unittest.main()
