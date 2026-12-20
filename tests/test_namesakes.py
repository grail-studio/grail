"""A namesake's releases on a Ukrainian artist's page (search/namesakes.py)."""
import asyncio
import unittest

from search import namesakes

ALBUMS = [{"id": 1, "title": "Квантовий суржик"}, {"id": 2, "title": "Чорнодення"}, {"id": 3, "title": "Пан ніхто"},
          {"id": 4, "title": "Экспонат"}, {"id": 5, "title": "Пустырь"}, {"id": 6, "title": "Мы"}, {"id": 7, "title": "Ты"}]
LABELS = {1: "Selyuki", 2: "Selyuki", 3: "ПОТОП", 4: "SQAZLY Music", 5: "Курган", 6: "Selyuki", 7: "Other"}
ITUNES = {10: ["Квантовий Суржик", "Чорнодення - Single", "Ты - Single"], 20: ["Пустырь - Single"]}


def check(albums=ALBUMS, itunes=ITUNES):
    async def label_of(i):
        return LABELS[i]

    async def ask(path, params):
        if path == "search":
            return [{"artistId": i, "artistName": "Курган"} for i in itunes] + [{"artistId": 99, "artistName": "Варя Курган"}]
        return [{"artistId": params["id"]}] + [{"collectionName": t} for t in itunes[params["id"]]]
    return asyncio.run(namesakes.foreign("Курган", albums, label_of, ask))


class Namesakes(unittest.TestCase):
    def test_only_the_strangers_releases_go(self):
        # "Мы" is on the artist's own label, "Ты" is among their iTunes releases.
        self.assertEqual(check(), {4, 5})

    def test_one_artist_of_that_name_keeps_everything(self):
        self.assertEqual(check(itunes={10: ITUNES[10]}), set())

    def test_unclear_who_is_who_keeps_everything(self):
        self.assertEqual(check(itunes={10: ["X"], 20: ["Пустырь"]}), set())

    def test_no_ukrainian_titles_no_check(self):
        self.assertEqual(check(albums=ALBUMS[3:]), set())


if __name__ == "__main__":
    unittest.main()
