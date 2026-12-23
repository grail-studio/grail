import asyncio
import unittest
from unittest import mock

from search import deezer


class Namesakes(unittest.TestCase):
    def test_one_row_per_name_the_best_known(self):
        rows = [{"id": 1, "name": "Little Big", "nb_fan": 115000},
                {"id": 2, "name": "Little Big", "nb_fan": 187},
                {"id": 3, "name": "little big", "nb_fan": 999999},
                {"id": 4, "name": "Little Big Town", "nb_fan": 136000}]
        c = deezer.DeezerClient()
        async def fake(path, params=None):
            return {"data": rows, "total": len(rows)}
        with mock.patch.object(c, "_get", side_effect=fake, ):
            page = asyncio.run(c.search("artists", "little big"))
        names = [(i["name"], i["fans"]) for i in page["items"]]
        self.assertEqual(names, [("little big", 999999), ("Little Big Town", 136000)])


if __name__ == "__main__":
    unittest.main()
