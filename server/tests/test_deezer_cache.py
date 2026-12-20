"""Deezer's signed preview links die after 15 minutes: never hand out older ones."""
import asyncio
import unittest
from unittest import mock

from search import deezer


class _Answer:
    ok, status = True, 200

    def __init__(self, n):
        self.n = n

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def raise_for_status(self):
        pass

    async def json(self, **kw):
        return {"data": [{"id": self.n}]}


class PreviewLinks(unittest.TestCase):
    def ask(self, path, later):
        client, calls, now = deezer.DeezerClient(), [], [1000.0]

        def get(*a, **kw):
            calls.append(a)
            return _Answer(len(calls))
        client._get_session = lambda: mock.Mock(get=get)

        async def go():
            await client._get(path, {"q": "x"})
            now[0] += later
            await client._get(path, {"q": "x"})
        with mock.patch.object(deezer.time, "time", lambda: now[0]):
            asyncio.run(go())
        return len(calls)

    def test_track_answers_are_asked_again_before_the_links_die(self):
        self.assertEqual(self.ask("/search/track", 300), 1)
        self.assertEqual(self.ask("/search/track", 14 * 60), 2)

    def test_the_rest_is_kept_for_longer(self):
        self.assertEqual(self.ask("/artist/1/albums", 14 * 60), 1)


if __name__ == "__main__":
    unittest.main()
