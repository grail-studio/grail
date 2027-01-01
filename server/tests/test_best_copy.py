"""Which Soulseek copy a one-tap Get takes, and where it turns when that fails."""
import types
import unittest
from unittest import mock

from downloader import best
from search.engine import _same_song
from search.models import SearchResult, rate_quality


def copy(user, path, fmt="FLAC", kbps=None, rate=44100, depth=16, score=80, transcoded=False, others=()):
    if fmt != "FLAC":
        rate = depth = None
    r = SearchResult(source="soulseek", source_id=f"{user}/{path}", title="Lost", format=fmt, bitrate_kbps=kbps,
                     quality_rating=rate_quality(fmt, kbps, rate, depth), download_url=f"soulseek://{user}/{path}",
                     extra={"username": user, "remote_path": "Swimming Paul\\" + path, "others": list(others)})
    r.score = types.SimpleNamespace(total=score, is_transcoded=transcoded)
    return r


ENGINE = types.SimpleNamespace(enricher=types.SimpleNamespace(score=lambda r, **_: r.score))


def first(*copies, title="Lost"):
    return best.rank(ENGINE, list(copies), None, "Swimming Paul", title)[0][1].extra["username"]


class RankTest(unittest.TestCase):
    def test_lossless_beats_a_better_named_mp3(self):
        self.assertEqual(first(copy("mp3", "a\\Swimming Paul - Lost.mp3", "MP3", 320, score=95),
                               copy("flac", "a\\01 - Lost.flac", score=80)), "flac")

    def test_hires_first_then_cd(self):
        self.assertEqual(first(copy("cd", "a\\Lost.flac"), copy("hi", "a\\Lost.flac", rate=96000, depth=24)), "hi")

    def test_vinyl_rip_is_below_cd_but_above_mp3(self):
        rip = copy("rip", "Mezzanine 2LP\\Lost.flac", rate=96000, depth=24)
        self.assertEqual(first(rip, copy("cd", "a\\Lost.flac")), "cd")
        self.assertEqual(first(rip, copy("mp3", "a\\Lost.mp3", "MP3", 320, score=95)), "rip")

    def test_wrong_song_version_or_fake_never_wins_on_quality(self):
        mp3 = copy("mp3", "a\\Lost.mp3", "MP3", 320, score=90)
        self.assertEqual(first(mp3, copy("x", "Lost EP\\02 - Found.flac")), "mp3")
        self.assertEqual(first(mp3, copy("x", "Lost EP\\01 - Lost (Live).flac")), "mp3")
        self.assertEqual(first(mp3, copy("x", "a\\Lost.flac", transcoded=True)), "mp3")

    def test_fallbacks_ask_each_person_once(self):
        other = {"download_url": "soulseek://c/y.flac"}
        ranked = best.rank(ENGINE, [copy("a", "x\\Lost.flac", others=[other]),
                                    copy("a", "z\\Lost.flac", score=79), copy("b", "Lost.mp3", "MP3", 320)],
                           None, "Swimming Paul", "Lost")
        self.assertEqual([c["download_url"].split("/")[2] for c in best._fallbacks(ranked)], ["c", "b"])

    def test_song_name(self):
        for t, want in (("13 - Mabe", "Mabe"), ("1-05. Cmon", "Cmon"), ("99 Problems", "99 Problems"),
                        ("7 rings", "7 rings"), ("1979", "1979")):
            self.assertEqual(best.song_name({"title": t}), want)

    def test_reference_must_be_the_same_song(self):
        self.assertFalse(_same_song("Vhs", "VHS RAVE"))
        self.assertTrue(_same_song("Superman", "Superman (feat. Dina Rae)"))
        self.assertTrue(_same_song("HUMBLE.", "Humble"))


class ParseTest(unittest.TestCase):
    def test_slskd_fields_are_read_and_a_free_peer_goes_first(self):
        from search.soulseek import SoulseekSearcher
        f = {"filename": "m\\Swimming Paul\\01 - Lost.flac", "size": 26109640, "length": 224,
             "bitDepth": 24, "sampleRate": 96000}
        busy = {"username": "busy", "hasFreeUploadSlot": False, "queueLength": 40, "files": [f]}
        free = {"username": "free", "hasFreeUploadSlot": True, "queueLength": 0, "files": [f]}
        wrong = {"username": "w", "files": [{"filename": "Paul Quinn\\Lost.mp3", "size": 1}]}
        (r,) = SoulseekSearcher()._parse_responses([busy, free, wrong], "Swimming Paul", "Lost", "", 225)
        self.assertEqual((r.extra["username"], r.bit_depth, r.sample_rate_hz, r.duration_seconds, r.quality_rating),
                         ("free", 24, 96000, 224, 5))
        self.assertEqual([o["source_id"].split("/")[0] for o in r.extra["others"]], ["busy"])


class RetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_changed_file_is_asked_for_again_with_its_real_size(self):
        from downloader.soulseek import SoulseekDownloader
        d, sizes = SoulseekDownloader(), []

        async def locked(user, path, dest, prog, size, did):
            sizes.append(size)
            if size == 23417865:
                d.reasons[(user, path)] = ("Transfer aborted: the remote size of 15160792 "
                                           "does not match expected size 23417865")
                return None
            return "file"
        with mock.patch.object(d, "_download_locked", locked):
            self.assertEqual(await d.download("u", "p", None, file_size_bytes=23417865), "file")
        self.assertEqual(sizes, [23417865, 15160792])


    async def _tries(self, reasons):
        from downloader import soulseek
        d, calls = soulseek.SoulseekDownloader(), []

        async def locked(user, path, dest, prog, size, did):
            calls.append(1)
            if len(calls) <= len(reasons):
                d.reasons[(user, path)] = reasons[len(calls) - 1]
                return None
            return "file"
        with mock.patch.object(d, "_download_locked", locked), mock.patch.object(soulseek, "_RETRY_WAIT", 0):
            result = await d.download("u", "p", None)
        return result, len(calls)

    async def test_a_late_answer_is_asked_for_once_more(self):
        self.assertEqual(await self._tries(["The wait timed out after 15000 milliseconds"]), ("file", 2))

    async def test_only_once(self):
        self.assertEqual(await self._tries(["The wait timed out after 15000 milliseconds"] * 2), (None, 2))

    async def test_a_refusal_is_not_asked_again(self):
        self.assertEqual(await self._tries(["File not shared."]), (None, 1))


if __name__ == "__main__":
    unittest.main()
