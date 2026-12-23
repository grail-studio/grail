import asyncio
import unittest

from lyrics import sources


class FakeResp:
    def __init__(self, data): self.data, self.status = data, 200
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    def raise_for_status(self): pass
    async def json(self): return self.data


class FakeSession:
    def __init__(self, recs): self.recs = recs
    def get(self, url, params=None, headers=None, timeout=None):
        return FakeResp(None if url.endswith("/get") else self.recs)


def rec(artist, title="Nintendo 64", dur=155.0):
    return {"id": hash(artist), "artistName": artist, "trackName": title, "duration": dur,
            "syncedLyrics": "[00:01.00] words", "plainLyrics": "words"}


class OtherArtistSameLength(unittest.TestCase):
    def run_with(self, ours, theirs):
        return asyncio.run(sources.lrclib_candidates(FakeSession([rec(theirs)]), ours, "nintendo 64", "", 155.3))

    def test_two_latin_names_are_two_artists(self):
        self.assertEqual(self.run_with("wes mills", "Alex G"), [])

    def test_same_artist_in_another_alphabet_is_kept(self):
        self.assertEqual(len(self.run_with("Сметана band", "Smetana band")), 1)


if __name__ == "__main__":
    unittest.main()
