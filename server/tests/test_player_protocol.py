"""Scenario tests for the player protocol (docs/player-protocol.md).

Every test here is a bug that already happened once, or a rule a client
(web app, iOS app, cast client) relies on. The point: the rule lives on the
server and is checked here, so a new client cannot bring the bug back.

A new rule starts as an `expectedFailure` test and loses the decorator
once the server keeps it.

Runs inside the app container, without touching the real database:
    docker exec music-music-manager-1 python -m unittest discover -s tests -t . -v
"""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from flask import Flask, g, request

import player.state as state_mod
from player.state import PlayerHub, PlayerState


def _track(tid: int, duration: float = 200.0) -> dict:
    return {"id": tid, "title": f"T{tid}", "artist": f"A{tid}", "duration": duration}


class _FakeKV:
    """In-memory stand-in for database.kv_get/kv_set (player state persistence)."""

    def __init__(self):
        self.data: dict[str, str] = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value


class PlayerTestCase(unittest.TestCase):
    def setUp(self):
        self.kv = _FakeKV()
        patches = [
            mock.patch.object(state_mod, "kv_get", self.kv.get),
            mock.patch.object(state_mod, "kv_set", self.kv.set),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.rooms: list[PlayerState] = []

    def tearDown(self):
        for st in self.rooms:
            if st._save_timer:
                st._save_timer.cancel()

    def new_state(self, room: str = "u:1") -> PlayerState:
        st = PlayerState(room)
        self.rooms.append(st)
        return st

    def restart(self, st: PlayerState) -> PlayerState:
        """What a container restart does: flush to disk, build a fresh state."""
        st._save_snapshot()
        return self.new_state(st.room)

    @staticmethod
    def shift_clock(st: PlayerState, seconds: float) -> None:
        """Pretend `seconds` of playback went by without sleeping."""
        st._position_ts -= seconds


# ── State machine (player/state.py) ──────────────────────────────────────────

class RestoreAfterRestart(PlayerTestCase):
    def test_playing_comes_back_paused_at_same_place(self):
        # Nobody produces sound right after a restart, so "playing" would lie.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        self.shift_clock(st, 42)
        st.command("pause", device_id="phone")
        st.command("resume", device_id="phone")

        st2 = self.restart(st)
        snap = st2.get_state()
        self.assertEqual(snap["status"], "paused")
        self.assertEqual(snap["current_track"]["id"], 1)
        self.assertAlmostEqual(snap["position"], 42, delta=1)

    def test_active_device_survives_restart(self):
        # Bug: active_device_id was not persisted; after a restart every
        # device thought it was passive and Play did nothing anywhere.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st2 = self.restart(st)
        self.assertEqual(st2.get_active_device_id(), "phone")


class ActiveDevice(PlayerTestCase):
    def test_first_play_claims_speaker(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        self.assertEqual(st.get_active_device_id(), "phone")

    def test_play_from_another_device_does_not_hijack(self):
        # Picking a track on a passive device must not move the sound there.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("play", device_id="laptop", track=_track(2), position=0)
        self.assertEqual(st.get_active_device_id(), "phone")
        self.assertEqual(st.get_state()["current_track"]["id"], 2)

    def test_resume_and_toggle_reclaim_an_empty_speaker(self):
        # Bug: with no active device, Play flipped status but nothing played.
        for cmd in ("resume", "toggle"):
            with self.subTest(cmd=cmd):
                st = self.new_state(f"u:{cmd}")
                st.command("play", device_id="phone", track=_track(1), position=0)
                st.command("pause", device_id="phone")
                st.command("set_active", target_device_id=None)
                st.command(cmd, device_id="laptop")
                self.assertEqual(st.get_active_device_id(), "laptop")
                self.assertEqual(st.get_state()["status"], "playing")

    def test_vanished_speaker_is_released_and_clock_stops(self):
        # Bug: status stayed "playing" with nobody playing; position ran on
        # to 54 min in a 4-min track and the next device seeked past the end.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1, duration=240), position=0)
        self.shift_clock(st, 100)
        st.release_active_device("phone")
        snap = st.get_state()
        self.assertIsNone(snap["active_device_id"])
        self.assertEqual(snap["status"], "paused")
        # Last report + at most 8 s, never the whole timeout.
        self.assertLessEqual(snap["position"], 8.5)
        time.sleep(0.05)
        self.assertEqual(st.get_state()["position"], snap["position"])

    def test_release_is_compare_and_clear(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("set_active", target_device_id="laptop")
        st.release_active_device("phone")          # stale release
        self.assertEqual(st.get_active_device_id(), "laptop")


class Position(PlayerTestCase):
    def test_double_resume_keeps_clock(self):
        # Bug: page + browser both reported the start; the second resume
        # reset the clock and dropped the time already played.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        self.shift_clock(st, 30)
        st.command("resume", device_id="phone")
        self.assertGreaterEqual(st.get_state()["position"], 29.5)

    def test_position_never_past_end_of_track(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1, duration=180), position=0)
        self.shift_clock(st, 10_000)
        self.assertEqual(st.get_state()["position"], 180)

    def test_seek_seq_only_moves_for_seeks_from_elsewhere(self):
        # The speaker's own position reports must not look like a user seek.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        seq = st.get_state()["seek_seq"]
        st.command("seek", device_id="phone", position=50)
        self.assertEqual(st.get_state()["seek_seq"], seq)
        st.command("seek", device_id="laptop", position=90)
        self.assertEqual(st.get_state()["seek_seq"], seq + 1)


class Queue(PlayerTestCase):
    def test_play_track_already_queued_keeps_the_rest(self):
        # Bug: jumping to a queued track 2 slots ahead dropped the ones between.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("enqueue", tracks=[_track(2), _track(3), _track(4)])
        st.command("play", device_id="phone", track=_track(4), position=0)
        ids = [t["id"] for t in st.get_state()["queue"]]
        self.assertEqual(ids, [4, 2, 3])


class ProtocolV2(PlayerTestCase):
    """docs/player-protocol.md, "Protocol v2"."""

    def test_snapshot_carries_increasing_rev(self):
        # Without it a late GET /state can overwrite a newer SSE snapshot.
        st = self.new_state()
        r0 = st.get_state()["rev"]
        st.command("play", device_id="phone", track=_track(1), position=0)
        self.assertGreater(st.get_state()["rev"], r0)

    def test_rev_survives_restart(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        r = st.get_state()["rev"]
        self.assertGreater(self.restart(st).get_state()["rev"], r)

    def test_stale_track_ended_is_ignored(self):
        # A device that slept through a track change must not skip one more.
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("enqueue", tracks=[_track(2), _track(3)])
        st.command("track_ended", device_id="phone", track_id=1)
        st.command("track_ended", device_id="phone", track_id=1)   # duplicate
        self.assertEqual(st.get_state()["current_track"]["id"], 2)

    def test_track_ended_from_passive_device_is_ignored(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("enqueue", tracks=[_track(2)])
        st.command("track_ended", device_id="laptop", track_id=1)
        self.assertEqual(st.get_state()["current_track"]["id"], 1)

    def test_explicit_claim_and_release(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("claim", device_id="ipad", position=12.0)
        self.assertEqual(st.get_active_device_id(), "ipad")
        st.command("release", device_id="ipad", position=20.0)
        snap = st.get_state()
        self.assertIsNone(snap["active_device_id"])
        self.assertEqual(snap["status"], "paused")
        self.assertAlmostEqual(snap["position"], 20.0, delta=0.5)


    def test_next_about_an_old_track_is_ignored(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("enqueue", tracks=[_track(2), _track(3)])
        st.command("next", device_id="laptop", track_id=1)
        st.command("next", device_id="laptop", track_id=1)   # double tap, late retry
        self.assertEqual(st.get_state()["current_track"]["id"], 2)

    def test_old_clients_without_track_id_still_work(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("enqueue", tracks=[_track(2), _track(3)])
        st.command("track_ended", device_id="phone")
        st.command("next")
        self.assertEqual(st.get_state()["current_track"]["id"], 3)

    def test_retried_command_runs_once(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("enqueue", tracks=[_track(2), _track(3)])
        st.command("next", device_id="phone", cmd_id="abc")
        st.command("next", device_id="phone", cmd_id="abc")
        self.assertEqual(st.get_state()["current_track"]["id"], 2)

    def test_release_from_a_device_that_is_not_the_speaker_does_nothing(self):
        st = self.new_state()
        st.command("play", device_id="phone", track=_track(1), position=0)
        st.command("release", device_id="laptop", position=99)
        snap = st.get_state()
        self.assertEqual(snap["active_device_id"], "phone")
        self.assertEqual(snap["status"], "playing")


class ByTrackId(PlayerTestCase):
    """Commands a phone sends with library ids instead of whole tracks."""

    def setUp(self):
        super().setUp()
        lib = {i: _track(i) for i in range(1, 10)}
        fake = mock.Mock()
        fake.get_song.side_effect = lambda i: lib.get(i)
        p = mock.patch.object(state_mod, "get_beets", lambda: fake)
        p.start()
        self.addCleanup(p.stop)

    def test_starting_an_album_keeps_what_was_queued_by_hand(self):
        st = self.new_state()
        st.command("play", track=_track(1), by="ann")
        st.command("enqueue", tracks=[_track(2)], by="ann")       # by hand
        st.command("load", track_ids=[7, 8, 9], index=1, position=0, play=True, keep_queued=True)
        self.assertEqual([t["id"] for t in st.get_state()["queue"]], [7, 8, 2, 9])

    def test_a_handover_load_replaces_everything(self):
        st = self.new_state()
        st.command("play", track=_track(1), by="ann")
        st.command("enqueue", tracks=[_track(2)], by="ann")
        st.command("load", track_ids=[7, 8], index=0, position=0, play=True)
        self.assertEqual([t["id"] for t in st.get_state()["queue"]], [7, 8])

    def test_load_hands_over_a_whole_queue(self):
        st = self.new_state()
        st.command("load", device_id="phone", track_ids=[3, 99, 4, 5], index=2, position=42)
        snap = st.get_state()
        self.assertEqual([t["id"] for t in snap["queue"]], [3, 4, 5])   # 99 is not in the library
        self.assertEqual(snap["current_track"]["id"], 4)
        self.assertEqual(snap["status"], "paused")
        self.assertAlmostEqual(snap["position"], 42, delta=0.5)

    def test_jump_enqueue_and_play_next_by_id(self):
        st = self.new_state()
        st.command("load", track_ids=[1, 2, 3], index=0, play=True)
        st.command("jump", idx=2)
        self.assertEqual(st.get_state()["current_track"]["id"], 3)
        st.command("enqueue", track_ids=[7, 8])
        st.command("play_next", track_id=9)
        self.assertEqual([t["id"] for t in st.get_state()["queue"]], [1, 2, 3, 9, 7, 8])

    def test_play_next_a_whole_list(self):
        st = self.new_state()
        st.command("load", track_ids=[1, 2, 3], index=0, play=True)
        st.command("play_next", track_ids=[7, 3, 8])
        self.assertEqual([t["id"] for t in st.get_state()["queue"]], [1, 7, 3, 8, 2])


# ── Presence (player/devices.py) through the real HTTP routes ────────────────

class Presence(PlayerTestCase):
    def setUp(self):
        super().setUp()
        import player.devices as devices_mod
        import player.routes as routes_mod
        self.devices = devices_mod
        self.hub = PlayerHub()
        routes_mod.init_player_routes(self.hub)
        devices_mod.init_devices(self.hub)
        devices_mod._devices.clear()
        self.addCleanup(devices_mod._devices.clear)
        p = mock.patch.object(devices_mod.accounts, "jam_state", lambda uid: {})
        p.start()
        self.addCleanup(p.stop)

        app = Flask(__name__)
        app.register_blueprint(routes_mod.player_bp)
        app.register_blueprint(devices_mod.devices_bp)

        @app.before_request
        def _fake_login():
            uid = request.headers.get("X-Test-User")
            g.user = {"id": int(uid), "username": f"u{uid}"} if uid else None
            g.device = None

        self.client = app.test_client()
        self.room = self.hub.get("u:1")
        self.rooms.append(self.room)

    def beat(self, dev_id, base="", **extra):
        return self.client.post("/api/player/heartbeat", headers={"X-Test-User": "1"},
                                json={"device_id": dev_id, "device_base": base, **extra})

    def age(self, dev_id, seconds):
        self.devices._devices[dev_id]["last_seen"] -= seconds

    def test_reopened_app_takes_over_from_its_quiet_previous_instance(self):
        self.beat("base1-a", base="base1")
        self.room.command("play", device_id="base1-a", track=_track(1), position=0)
        self.age("base1-a", 15)
        self.beat("base1-b", base="base1")
        self.assertEqual(self.room.get_active_device_id(), "base1-b")

    def test_second_live_tab_does_not_steal(self):
        self.beat("base1-a", base="base1")
        self.room.command("play", device_id="base1-a", track=_track(1), position=0)
        self.beat("base1-b", base="base1")
        self.assertEqual(self.room.get_active_device_id(), "base1-a")

    def test_other_installation_does_not_steal(self):
        self.beat("base1-a", base="base1")
        self.room.command("play", device_id="base1-a", track=_track(1), position=0)
        self.age("base1-a", 15)
        self.beat("base2-a", base="base2")
        self.assertEqual(self.room.get_active_device_id(), "base1-a")

    def test_position_report_while_paused_is_ignored(self):
        # Bug: a freshly opened player reported 0 while paused and wiped the
        # saved place, so the next Play began from the start.
        self.beat("phone")
        self.room.command("play", device_id="phone", track=_track(1), position=0)
        self.room.command("seek", device_id="laptop", position=77)
        self.room.command("pause", device_id="phone")
        self.beat("phone", position_sec=0)
        self.assertAlmostEqual(self.room.get_state()["position"], 77, delta=0.5)

    def test_playing_phone_learns_when_someone_else_changed_the_player(self):
        self.beat("phone")
        self.room.command("play", device_id="phone", track=_track(1), position=0)
        rev = self.room.get_state()["rev"]
        a = self.beat("phone", position_sec=3, rev=rev).get_json()
        self.assertFalse(a["changed"])                     # its own seek is not news
        self.room.command("enqueue", tracks=[_track(2)], by="guest")
        b = self.beat("phone", position_sec=6, rev=a["rev"]).get_json()
        self.assertTrue(b["changed"])
        self.assertNotIn("rev", self.beat("laptop").get_json())   # only the playing device

    def test_position_report_from_passive_device_is_ignored(self):
        self.beat("phone")
        self.beat("laptop")
        self.room.command("play", device_id="phone", track=_track(1), position=0)
        self.beat("laptop", position_sec=150)
        self.assertLess(self.room.get_state()["position"], 5)

    def test_a_paused_jam_keeps_its_phone(self):
        # The host's phone sleeps once paused; the guests still see the jam.
        with mock.patch.object(self.devices.accounts, "jam_state",
                               lambda uid: {"guests": [{"id": 2, "status": "joined"}]}):
            self.beat("phone")
            self.room.command("play", device_id="phone", track=_track(1), position=0)
            self.age("phone", self.devices._DEVICE_TIMEOUT_SEC + 60)
            self.beat("laptop")
            self.assertEqual(self.room.get_state()["active_device_id"], "phone")
            self.age("phone", self.devices._JAM_HOST_TIMEOUT_SEC + 1)
            self.assertTrue(self.beat("laptop").get_json()["free"])

    def test_timed_out_speaker_is_released(self):
        self.beat("phone")
        self.room.command("play", device_id="phone", track=_track(1), position=0)
        self.age("phone", self.devices._DEVICE_TIMEOUT_SEC + 1)
        self.beat("laptop")
        snap = self.room.get_state()
        self.assertIsNone(snap["active_device_id"])
        self.assertEqual(snap["status"], "paused")


# ── Speakers: "Play here" on a speaker, linking a new one (player/speakers.py) ─

class SpeakerTestCase(PlayerTestCase):
    def setUp(self):
        super().setUp()
        import player.devices as devices_mod
        import player.routes as routes_mod
        import player.speakers as speakers_mod
        self.devices, self.speakers = devices_mod, speakers_mod
        self.hub = PlayerHub()
        routes_mod.init_player_routes(self.hub)
        devices_mod.init_devices(self.hub)
        devices_mod._devices.clear()
        speakers_mod._targets.clear()
        speakers_mod._pairs.clear()
        self.addCleanup(devices_mod._devices.clear)
        self.addCleanup(speakers_mod._targets.clear)
        self.addCleanup(speakers_mod._pairs.clear)
        acc = devices_mod.accounts
        self.created = []
        for target, name, fn in [
            (speakers_mod, "kv_get", self.kv.get),
            (speakers_mod, "kv_set", self.kv.set),
            (acc, "jam_state", lambda uid: {}),
            (acc, "jam_joined_host", lambda uid: None),
            (acc, "jam_guest_ids", lambda host: []),
            (acc, "get_user", lambda uid: {"id": uid, "username": f"u{uid}", "is_admin": False}),
            (acc, "can_use_shared_device", lambda user, sid: sid == "pi"),
            (acc, "list_users", lambda: [{"id": 1, "username": "u1"}, {"id": 2, "username": "u2"}]),
            (acc, "create_shared_device", self._fake_create),
            (acc, "set_shared_device_members", lambda dev_id, ids: None),
        ]:
            p = mock.patch.object(target, name, fn)
            p.start()
            self.addCleanup(p.stop)

        app = Flask(__name__)
        app.register_blueprint(routes_mod.player_bp)
        app.register_blueprint(devices_mod.devices_bp)

        @app.before_request
        def _fake_login():
            uid = request.headers.get("X-Test-User")
            g.user = {"id": int(uid), "username": f"u{uid}", "is_admin": uid == "1"} if uid else None
            g.device = {"id": "pi", "name": "Pi", "members": [1, 2]} if request.headers.get("X-Test-Speaker") else None

        self.client = app.test_client()

    def _fake_create(self, name):
        self.created.append(name)
        return {"id": "kitchen", "name": name, "token": "tok-123", "members": []}

    def room(self, name):
        st = self.hub.get(name)
        if st not in self.rooms:
            self.rooms.append(st)
        return st

    def beat(self, dev_id, user=None, **extra):
        headers = {"X-Test-User": str(user)} if user else {"X-Test-Speaker": "1"}
        return self.client.post("/api/player/heartbeat", headers=headers,
                                json={"device_id": dev_id, **extra})

    def play_here(self, user=1, **body):
        return self.client.post("/api/player/speakers/pi/play", headers={"X-Test-User": str(user)}, json=body)

    def speaker_cmd(self, cmd, **kw):
        return self.client.post("/api/player/command", headers={"X-Test-Speaker": "1"},
                                json={"cmd": cmd, "device_id": "cast-1", **kw})


class Speakers(SpeakerTestCase):
    def test_speaker_plays_its_own_room_by_default(self):
        self.beat("cast-1")
        self.assertEqual(self.room("d:pi").get_active_device_id(), "cast-1")

    def test_play_here_moves_my_music_to_the_speaker(self):
        self.beat("cast-1")
        self.beat("phone", user=1)
        mine = self.room("u:1")
        mine.command("play", device_id="phone", track=_track(1), position=0)
        mine.command("enqueue", tracks=[_track(2)])
        mine.command("pause", device_id="phone")
        r = self.play_here()
        self.assertEqual(r.status_code, 200)
        snap = mine.get_state()
        self.assertEqual(snap["active_device_id"], "cast-1")
        self.assertEqual(snap["status"], "playing")          # "Play here" plays
        # The speaker's own commands now land in my room.
        self.speaker_cmd("track_ended", track_id=1)
        self.assertEqual(mine.get_state()["current_track"]["id"], 2)
        # And it shows up among my devices, as the one playing.
        devs = self.client.get("/api/player/devices", headers={"X-Test-User": "1"}).get_json()
        self.assertIn(("cast-1", True), [(d["device_id"], d["is_active"]) for d in devs])

    def test_speaker_goes_home_when_the_music_moves_back(self):
        self.beat("cast-1")
        mine = self.room("u:1")
        mine.command("play", device_id="phone", track=_track(1), position=0)
        self.play_here()
        mine.command("set_active", target_device_id="phone")   # "Play here" on the phone
        self.beat("cast-1")
        self.assertEqual(self.speakers.get_target("pi"), "d:pi")
        self.assertEqual(self.room("d:pi").get_active_device_id(), "cast-1")
        self.assertEqual(mine.get_active_device_id(), "phone")

    def test_volume_belongs_to_the_speaker(self):
        # Bug: the speaker played at the level of whichever player it joined,
        # so picking it (or getting it back) made the music jump louder/quieter.
        self.beat("cast-1")
        home, mine = self.room("d:pi"), self.room("u:1")
        home.command("volume", level=0.3)
        mine.command("volume", level=0.8)
        mine.command("play", device_id="phone", track=_track(1), position=0)
        self.play_here()
        self.assertAlmostEqual(mine.get_state()["volume"], 0.3)
        mine.command("volume", level=0.5)                      # turned up from the phone
        mine.command("set_active", target_device_id="phone")   # music back to the phone
        self.beat("cast-1")
        self.assertAlmostEqual(home.get_state()["volume"], 0.5)

    def test_last_person_to_pick_the_speaker_gets_it(self):
        self.beat("cast-1")
        r1, r2 = self.room("u:1"), self.room("u:2")
        r1.command("play", device_id="phone1", track=_track(1), position=0)
        r2.command("play", device_id="phone2", track=_track(5), position=0)
        self.play_here(user=1)
        self.shift_clock(r1, 30)
        self.play_here(user=2, take=True)
        s1 = r1.get_state()
        self.assertIsNone(s1["active_device_id"])
        self.assertEqual(s1["status"], "paused")
        self.assertAlmostEqual(s1["position"], 30, delta=1)   # paused where it was
        self.assertEqual(r2.get_active_device_id(), "cast-1")

    def test_offline_speaker_cannot_be_picked(self):
        self.room("u:1").command("play", device_id="phone", track=_track(1), position=0)
        self.assertEqual(self.play_here().status_code, 409)

    def test_target_survives_restart(self):
        self.beat("cast-1")
        self.room("u:1").command("play", device_id="phone", track=_track(1), position=0)
        self.play_here()
        self.speakers._targets.clear()   # what a restart forgets
        self.assertEqual(self.speakers.get_target("pi"), "u:1")

    def test_speaker_feed_follows_its_target(self):
        import json as _json
        self.room("u:1").command("play", device_id="phone", track=_track(7), position=0)
        resp = self.client.get("/api/player/stream", headers={"X-Test-Speaker": "1"}, buffered=False)
        chunks = iter(resp.response)

        def next_snapshot():
            for _ in range(10):
                chunk = next(chunks)
                chunk = chunk.decode() if isinstance(chunk, bytes) else chunk
                if chunk.startswith("data:"):
                    return _json.loads(chunk[5:])
            self.fail("no snapshot")

        self.assertEqual(next_snapshot()["room"], "d:pi")
        self.speakers.set_target("pi", "u:1")
        snap = next_snapshot()
        self.assertEqual((snap["room"], snap["current_track"]["id"]), ("u:1", 7))
        resp.close()

    def test_new_speaker_is_linked_with_one_tap(self):
        r = self.client.post("/api/speakers/pair", json={"name": "Kitchen"})
        self.assertEqual(r.status_code, 201)
        pair = r.get_json()
        poll = lambda: self.client.get(f"/api/speakers/pair/{pair['pair_id']}").get_json()
        self.assertEqual(poll()["status"], "pending")
        pend = self.client.get("/api/speakers/pending", headers={"X-Test-User": "1"}).get_json()
        self.assertEqual([(p["code"], p["name"]) for p in pend], [(pair["code"], "Kitchen")])
        # Only an admin can add it.
        self.assertEqual(self.client.post(f"/api/speakers/pending/{pair['code']}",
                                          headers={"X-Test-User": "2"}, json={}).status_code, 403)
        ok = self.client.post(f"/api/speakers/pending/{pair['code']}", headers={"X-Test-User": "1"}, json={})
        self.assertEqual(ok.status_code, 200)
        got = poll()
        self.assertEqual((got["status"], got["token"]), ("approved", "tok-123"))
        self.assertEqual(poll()["status"], "expired")   # the token is handed out once
        self.assertEqual(self.created, ["Kitchen"])

    def test_dismissed_request_is_told_so(self):
        pair = self.client.post("/api/speakers/pair", json={"name": "X"}).get_json()
        self.client.post(f"/api/speakers/pending/{pair['code']}", headers={"X-Test-User": "1"},
                         json={"approve": False})
        self.assertEqual(self.client.get(f"/api/speakers/pair/{pair['pair_id']}").get_json()["status"],
                         "rejected")


class SeveralPeople(PlayerTestCase):
    """Two people editing one queue at the same moment."""

    def queue(self, st):
        return [t["id"] for t in st.get_state()["queue"]]

    def filled(self):
        st = self.new_state()
        st.command("play", track=_track(1), by="ann")
        st.command("enqueue", tracks=[_track(2), _track(3), _track(4)], by="bob")
        return st

    def test_both_removing_take_out_their_own_track(self):
        st = self.filled()
        st.command("remove", idx=1, track_id=2)
        st.command("remove", idx=2, track_id=3)     # the place as it was before
        self.assertEqual(self.queue(st), [1, 4])

    def test_both_removing_the_same_track_removes_one(self):
        st = self.filled()
        st.command("remove", idx=1, track_id=2)
        st.command("remove", idx=1, track_id=2)
        self.assertEqual(self.queue(st), [1, 3, 4])

    def test_jump_goes_to_the_track_tapped(self):
        st = self.filled()
        st.command("remove", idx=1, track_id=2)
        st.command("jump", idx=2, track_id=3)
        self.assertEqual(st.get_state()["current_track"]["id"], 3)

    def test_place_alone_still_works(self):
        st = self.filled()
        st.command("remove", idx=1)
        self.assertEqual(self.queue(st), [1, 3, 4])

    def test_dragging_moves_the_track(self):
        st = self.filled()
        st.command("reorder", from_idx=3, to_idx=1, track_id=4)
        self.assertEqual(self.queue(st), [1, 4, 2, 3])

    def test_dragging_after_someone_removed_moves_the_right_track(self):
        st = self.filled()
        st.command("remove", idx=1, track_id=2)
        st.command("reorder", from_idx=2, to_idx=1, track_id=3)   # 3 was at 2 before; now at 1
        self.assertEqual(self.queue(st), [1, 3, 4])

    def test_who_added_it(self):
        st = self.filled()
        st.command("play_next", track={**_track(9), "_added_by": "someone else"}, by="cid")
        st.command("play", track=_track(3), by="ann")     # bob's track, started by ann
        by = {t["id"]: t.get("_added_by") for t in st.get_state()["queue"]}
        self.assertEqual((by[9], by[4], by[3]), ("cid", "bob", "bob"))


class JamTestCase(SpeakerTestCase):
    """u1 hosts, u2 is the guest. "pi" belongs to whoever `access` says."""

    def setUp(self):
        super().setUp()
        self.access = {1}
        self.guests = {2}
        acc = self.devices.accounts
        pi = {"id": "pi", "name": "Pi", "members": []}

        def leave(host, uid):
            self.guests.discard(uid)
        for name, fn in [
            ("can_use_shared_device", lambda user, sid: sid == "pi" and user["id"] in self.access),
            ("shared_devices_for", lambda user: [pi] if user["id"] in self.access else []),
            ("list_shared_devices", lambda with_token=False: [pi]),
            ("get_user", lambda uid: {"id": uid, "username": f"u{uid}", "is_admin": False}),
            ("jam_is_guest", lambda uid, host: host == 1 and uid in self.guests),
            ("jam_guest_ids", lambda host: list(self.guests) if host == 1 else []),
            ("jam_remove", leave),
            ("jam_joined_host", lambda uid: 1 if uid in self.guests else None),
            ("kv_get", self.kv.get), ("kv_set", self.kv.set),
        ]:
            p = mock.patch.object(acc, name, fn)
            p.start()
            self.addCleanup(p.stop)

    def start(self):
        self.beat("cast-1")
        st = self.room("u:1")
        st.command("play", track=_track(1), device_id="browser")
        return st

    def shared(self, user, room="me"):
        r = self.client.get(f"/api/player/shared?room={room}", headers={"X-Test-User": str(user)})
        return r.get_json()


class JamSpeakers(JamTestCase):
    def test_guest_plays_the_jam_on_the_hosts_speaker(self):
        st = self.start()
        self.assertEqual([s["id"] for s in self.shared(2, "u:1")], ["pi"])
        self.assertEqual(self.play_here(user=2, room="u:1").status_code, 200)
        self.assertEqual(st.get_active_device_id(), "cast-1")
        self.assertTrue(self.shared(2, "u:1")[0]["here"])

    def test_hosts_speaker_is_not_open_for_the_guests_own_music(self):
        self.start()
        self.assertEqual(self.shared(2), [])
        self.assertEqual(self.play_here(user=2).status_code, 403)

    def test_access_ends_with_the_jam(self):
        self.start()
        self.guests.clear()
        self.assertEqual(self.play_here(user=2, room="u:1").status_code, 403)

    def test_host_can_turn_it_off(self):
        self.start()
        r = self.client.post("/api/jam/settings", headers={"X-Test-User": "1"}, json={"guests_can_pick": False})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.play_here(user=2, room="u:1").status_code, 403)
        self.assertEqual(self.play_here(user=1).status_code, 200)

    def test_guest_cannot_move_the_sound_around_the_rule(self):
        st = self.start()
        r = self.client.post("/api/player/command", headers={"X-Test-User": "2"},
                             json={"cmd": "set_active", "room": "u:1", "target_device_id": "x"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(st.get_active_device_id(), "browser")

    def test_guests_own_speaker_goes_home_when_they_leave(self):
        self.access = {2}
        st = self.start()
        self.assertEqual(self.play_here(user=2, room="u:1").status_code, 200)
        self.assertEqual([s["id"] for s in self.shared(1)], ["pi"])     # the host sees it meanwhile
        self.client.post("/api/jam/leave", headers={"X-Test-User": "2"}, json={"host_id": 1})
        self.assertEqual(self.speakers.get_target("pi"), "d:pi")
        self.assertEqual(st.get_state()["status"], "paused")
        self.assertEqual(self.shared(1), [])

    def occupied(self):
        """The speaker is open to both; u1 is listening on it; u2 is no guest."""
        self.access, self.guests = {1, 2}, set()
        st = self.start()
        self.play_here(user=1)
        return st

    def test_taking_a_speaker_someone_listens_on_asks_first(self):
        st = self.occupied()
        self.assertEqual(self.shared(2)[0]["busy_with"], "u1")
        self.assertIsNone(self.shared(1)[0]["busy_with"])
        r = self.play_here(user=2)
        self.assertEqual((r.status_code, r.get_json()["busy_with"]), (423, "u1"))
        self.assertEqual(st.get_state()["status"], "playing")
        self.assertEqual(self.play_here(user=2, take=True).status_code, 200)
        self.assertEqual(st.get_state()["status"], "paused")

    def test_paused_speaker_is_free_to_take(self):
        self.occupied().command("pause")
        self.assertIsNone(self.shared(2)[0]["busy_with"])
        self.assertEqual(self.play_here(user=2).status_code, 200)

    def test_paused_jam_still_holds_the_speaker(self):
        self.occupied().command("pause")
        self.guests = {3}
        self.assertEqual(self.shared(2)[0]["busy_with"], "u1")
        self.assertEqual(self.play_here(user=2).status_code, 423)

    def test_playing_your_own_on_a_speaker_leaves_the_jam(self):
        st = self.occupied()
        self.guests = {2}
        self.assertEqual(self.play_here(user=2).status_code, 423)
        self.assertEqual(self.guests, {2})
        self.assertEqual(self.play_here(user=2, take=True).status_code, 200)
        self.assertEqual(self.guests, set())
        self.assertEqual(st.get_state()["status"], "paused")
        self.assertEqual(self.speakers.get_target("pi"), "u:2")

    def test_going_into_a_jam_pauses_your_own_player(self):
        st = self.occupied()
        mine = self.room("u:2")
        mine.command("play", track=_track(7), device_id="phone2")
        with mock.patch.object(self.devices.accounts, "jam_respond", lambda uid, host, ok: True):
            r = self.client.post("/api/jam/respond", headers={"X-Test-User": "2"}, json={"host_id": 1, "accept": True})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(mine.get_state()["status"], "paused")
        self.assertEqual(st.get_state()["status"], "playing")

    def test_joining_from_the_speaker(self):
        st = self.occupied()
        joined = []
        with mock.patch.object(self.devices.accounts, "jam_join", lambda uid, host: joined.append((uid, host))), \
                mock.patch.object(self.devices.accounts, "jam_joined_host", lambda uid: None):
            post = lambda: self.client.post("/api/jam/join", headers={"X-Test-User": "2"}, json={"speaker_id": "pi"})
            self.assertEqual(post().status_code, 200)
            self.assertEqual(joined, [(2, 1)])
            self.assertEqual(st.get_state()["status"], "playing")
            st.command("pause")
            self.assertEqual(post().status_code, 409)
            self.access = {1}
            self.assertEqual(post().status_code, 403)
        self.assertEqual(joined, [(2, 1)])

    def test_hosts_speaker_keeps_playing_when_the_guest_leaves(self):
        st = self.start()
        self.play_here(user=2, room="u:1")
        self.client.post("/api/jam/leave", headers={"X-Test-User": "2"}, json={"host_id": 1})
        self.assertEqual(st.get_state()["status"], "playing")
        self.assertEqual(self.speakers.get_target("pi"), "u:1")


class HandOver(JamTestCase):
    """The host leaves, the music stays on the speaker with a guest."""

    def setUp(self):
        super().setUp()
        self.access = {1, 2}
        self.handed = []
        p = mock.patch.object(self.devices.accounts, "jam_hand_over", lambda h, to: self.handed.append((h, to)))
        p.start()
        self.addCleanup(p.stop)

    def leave(self, **body):
        return self.client.post("/api/jam/hand_over", headers={"X-Test-User": "1"}, json=body)

    def test_music_goes_on_with_the_guest(self):
        st = self.start()
        st.command("enqueue", tracks=[_track(2)])
        self.play_here(user=1)
        st.command("seek", position=42, device_id="cast-1")
        self.room("u:2").command("play", track=_track(9), device_id="phone2")
        self.assertEqual(self.leave().status_code, 200)
        self.assertEqual(self.handed, [(1, 2)])
        self.assertEqual(self.speakers.get_target("pi"), "u:2")
        new = self.room("u:2").get_state()
        self.assertEqual((new["status"], new["active_device_id"]), ("playing", "cast-1"))
        self.assertEqual([t["id"] for t in new["queue"]], [1, 2])
        self.assertAlmostEqual(new["position"], 42, delta=1)
        old = st.get_state()
        self.assertEqual((old["status"], old["active_device_id"]), ("paused", None))
        # The speaker's next heartbeat finds it in the new room.
        self.beat("cast-1")
        self.assertEqual(self.speakers.get_target("pi"), "u:2")
        self.assertEqual(self.room("u:2").get_state()["status"], "playing")

    def test_queues_are_separate_afterwards(self):
        st = self.start()
        self.play_here(user=1)
        self.leave()
        self.room("u:2").command("enqueue", tracks=[_track(5)])
        self.assertEqual([t["id"] for t in st.get_state()["queue"]], [1])

    def test_not_from_the_hosts_own_browser(self):
        st = self.start()
        self.assertEqual(self.leave().status_code, 409)
        self.assertEqual((st.get_state()["status"], self.handed), ("playing", []))

    def test_guest_without_access_to_the_speaker(self):
        self.access = {1}
        st = self.start()
        self.play_here(user=1)
        self.assertEqual(self.leave().status_code, 403)
        self.assertEqual((st.get_state()["status"], self.handed), ("playing", []))

    def test_whom(self):
        self.start()
        self.play_here(user=1)
        self.guests = {2, 3}
        self.assertEqual(self.leave().status_code, 400)
        self.assertEqual(self.leave(user_id=7).status_code, 409)
        self.assertEqual(self.leave(user_id=2).status_code, 200)
        self.guests = set()
        self.assertEqual(self.leave().status_code, 409)

    def test_speaker_never_hears_the_old_room_stop(self):
        self.start()
        self.play_here(user=1)
        r = self.client.get("/api/player/stream", headers={"X-Test-Speaker": "1"})
        feed = (c.decode() if isinstance(c, bytes) else c for c in r.response)
        snaps = (json.loads(c[5:]) for c in feed if c.startswith("data:"))
        self.assertEqual(next(snaps)["room"], "u:1")
        self.leave()
        got = next(snaps)
        self.assertEqual((got["room"], got["status"], got["active_device_id"]), ("u:2", "playing", "cast-1"))
        r.close()


class OneJamEach(unittest.TestCase):
    """accounts.jam_* on a real (temporary) database: nobody is in two jams."""

    def setUp(self):
        import sqlite3
        from contextlib import contextmanager
        import accounts
        import database
        self.acc = accounts
        conn = sqlite3.connect(":memory:")
        conn.row_factory = database._row_factory
        conn.executescript("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT);"
                           "INSERT INTO users VALUES (1,'ann'),(2,'bob'),(3,'cid');"
                           "CREATE TABLE jam_members (host_id INTEGER, user_id INTEGER, status TEXT DEFAULT 'invited',"
                           " created_at TEXT DEFAULT '', PRIMARY KEY (host_id, user_id));")
        conn.commit()
        self.addCleanup(conn.close)

        @contextmanager
        def get_conn():
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        for name, fn in [("get_conn", get_conn), ("get_user", lambda uid: {"id": uid} if uid in (1, 2, 3) else None)]:
            p = mock.patch.object(accounts, name, fn)
            p.start()
            self.addCleanup(p.stop)
        self.rows = lambda: sorted(tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in
                                   conn.execute("SELECT host_id, user_id, status FROM jam_members"))

    def test_two_people_cannot_be_each_others_guests(self):
        self.acc.jam_invite(2, 1)             # bob invites ann...
        self.acc.jam_join(2, 1)               # ...then joins her from the speaker
        self.assertEqual(self.rows(), [(1, 2, "joined")])
        self.assertFalse(self.acc.jam_respond(1, 2, True))   # his invitation is gone
        with self.assertRaises(self.acc.AccountError):
            self.acc.jam_invite(2, 1)         # a guest doesn't start a second jam
        self.acc.jam_join(1, 2)               # she goes over to him: her jam ends
        self.assertEqual(self.rows(), [(2, 1, "joined")])

    def test_host_who_is_a_guest_elsewhere_cannot_be_joined(self):
        self.acc.jam_join(2, 3)
        self.acc.jam_invite(1, 3)
        with self.assertRaises(self.acc.AccountError):
            self.acc.jam_join(1, 2)
        self.assertEqual(self.rows(), [(1, 3, "invited"), (3, 2, "joined")])   # nothing lost

    def test_hand_over_keeps_the_others_in(self):
        self.acc.jam_join(2, 1)
        self.acc.jam_join(3, 1)
        self.acc.jam_hand_over(1, 2)
        self.assertEqual(self.rows(), [(2, 3, "joined")])
        with self.assertRaises(self.acc.AccountError):
            self.acc.jam_hand_over(1, 3)

    def test_hand_over_only_to_someone_who_joined(self):
        self.acc.jam_invite(1, 2)
        with self.assertRaises(self.acc.AccountError):
            self.acc.jam_hand_over(1, 2)
        self.assertEqual(self.rows(), [(1, 2, "invited")])

    def test_accepting_moves_you_over(self):
        self.acc.jam_join(2, 1)
        self.acc.jam_invite(3, 2)
        self.assertTrue(self.acc.jam_respond(2, 3, True))
        self.assertEqual(self.rows(), [(3, 2, "joined")])


if __name__ == "__main__":
    unittest.main()
