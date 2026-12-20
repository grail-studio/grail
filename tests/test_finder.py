"""Speakers found around the house: what the finder reports, what the server
hands back, and how a network speaker (a pretend one, over real HTTP) is driven."""
from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web

import player.airplay as airplay
import player.bluetooth as bluetooth
import player.dlna as dlna
import player.found as found
from player.finder import parse_outputs
from tests import test_player_protocol as proto

_DESC = """<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>
<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>Living &amp; Room</friendlyName><manufacturer>KEF</manufacturer><modelName>LS50 Wireless II</modelName>
<UDN>uuid:abc</UDN><serviceList>
<service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType><controlURL>%s</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType><controlURL>/rc</controlURL><SCPDURL>/rc.xml</SCPDURL></service>
</serviceList></device></root>"""


class Parsing(unittest.TestCase):
    def test_description(self):
        r = dlna.parse_description("http://10.0.0.5:8080/d.xml", _DESC % "/av")
        self.assertEqual((r.name, r.model, r.uid), ("Living & Room", "KEF LS50 Wireless II", "uuid:abc"))
        self.assertEqual((r.av_url, r.rc_url), ("http://10.0.0.5:8080/av", "http://10.0.0.5:8080/rc"))

    def test_description_cannot_point_elsewhere(self):
        self.assertIsNone(dlna.parse_description("http://10.0.0.5/d.xml", _DESC % "http://10.0.0.1/admin"))
        self.assertIsNone(dlna.parse_description("http://10.0.0.5/d.xml", "not xml"))

    def test_volume_scale(self):
        xml = ("<scpd><serviceStateTable><stateVariable><name>Volume</name><allowedValueRange><minimum>0</minimum>"
               "<maximum>50</maximum></allowedValueRange></stateVariable></serviceStateTable></scpd>")
        self.assertEqual(dlna.parse_max_volume(xml), 50)
        self.assertEqual(dlna.parse_max_volume("junk"), 100)

    def test_outputs_one_per_plug(self):
        text = ("List of detected audio devices:\n  'auto' (Autoselect device)\n"
                "  'alsa/plughw:CARD=DAC,DEV=0' (USB AUDIO    DAC, USB Audio/Hardware device with all software conversions)\n"
                "  'alsa/front:CARD=DAC,DEV=0' (USB AUDIO    DAC, USB Audio/Front output / input)\n")
        out = parse_outputs(text)
        self.assertEqual([(o["device"], o["name"]) for o in out], [("alsa/plughw:CARD=DAC,DEV=0", "USB AUDIO DAC")])
        self.assertEqual(parse_outputs(text, ("DAC",)), [])


class Server(proto.SpeakerTestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.devs = {}
        for target, name, value in [(found, "_DIR", Path(tmp.name)), (found, "kv_get", self.kv.get),
                                    (found, "kv_set", self.kv.set),
                                    (found.accounts, "get_shared_device", lambda i, with_token=False: self.devs.get(i))]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        found._found.clear()
        found.ensure_key()
        self.key = (Path(tmp.name) / "key").read_text()

    def _fake_create(self, name):
        self.devs["kitchen"] = super()._fake_create(name)
        return self.devs["kitchen"]

    def sync(self, *items, key=None):
        return self.client.post("/api/finder/sync", headers={"X-Finder-Key": key or self.key}, json={"found": list(items)})

    KEF = {"uid": "uuid:abc", "kind": "network", "name": "KEF", "detail": "LS50"}

    def test_needs_the_key(self):
        self.assertEqual(self.sync(key="wrong").status_code, 401)
        self.assertEqual(self.client.post("/api/finder/sync", json={}).status_code, 401)

    def test_only_admins_see_and_add(self):
        for method, path in (("get", ""), ("post", "/scan"), ("post", "/add")):
            r = getattr(self.client, method)("/api/speakers/found" + path, headers={"X-Test-User": "2"})
            self.assertEqual(r.status_code, 403)

    def test_found_then_added_then_deleted(self):
        me = {"X-Test-User": "1"}
        self.assertEqual(self.sync(self.KEF).get_json()["run"], [])
        seen = self.client.get("/api/speakers/found", headers=me).get_json()
        self.assertEqual((seen["finder"], seen["speakers"][0]["added"]), (True, False))
        for _ in range(2):      # a second tap doesn't make a second speaker
            r = self.client.post("/api/speakers/found/add", headers=me, json={"uid": "uuid:abc", "name": "Living room"})
            self.assertEqual(r.get_json()["speaker"]["name"], "Living room")
        self.assertEqual(self.created, ["Living room"])
        self.assertEqual(self.sync(self.KEF).get_json()["run"],
                         [{"uid": "uuid:abc", "name": "Living room", "token": "tok-123"}])
        self.devs.clear()
        found.forget("kitchen")
        self.assertEqual(self.sync(self.KEF).get_json()["run"], [])

    def test_search_reaches_the_finder(self):
        before = self.sync().get_json()["scan"]
        self.client.post("/api/speakers/found/scan", headers={"X-Test-User": "1"})
        self.assertEqual(self.sync().get_json()["scan"], before + 1)


class FakeSpeaker:
    """Answers like a UPnP renderer and remembers what it was told."""

    def __init__(self):
        self.state, self.uri, self.pos, self.vol, self.log, self.refuse = "STOPPED", "", 0, 30, [], False

    async def handle(self, request):
        action = request.headers["SOAPACTION"].strip('"').split("#")[1]
        body = await request.text()
        arg = lambda k: (re.search(f"<{k}>([^<]*)", body) or ["", ""])[1]
        self.log.append(action)
        out = ""
        if action == "SetAVTransportURI":
            if self.refuse:
                return web.Response(status=500, text="<errorDescription>Illegal MIME</errorDescription>")
            self.uri, self.pos = arg("CurrentURI"), 0
        elif action == "Play":
            self.state = "PLAYING"
        elif action == "Pause":
            self.state = "PAUSED_PLAYBACK"
        elif action == "Stop":
            self.state = "STOPPED"
        elif action == "Seek":
            h, m, s = arg("Target").split(":")
            self.pos = int(h) * 3600 + int(m) * 60 + int(s)
        elif action == "SetVolume":
            self.vol = int(arg("DesiredVolume"))
        elif action == "GetTransportInfo":
            out = f"<CurrentTransportState>{self.state}</CurrentTransportState>"
        elif action == "GetPositionInfo":
            out = f"<RelTime>0:{self.pos // 60:02d}:{self.pos % 60:02d}</RelTime><TrackURI>{self.uri}</TrackURI>"
        elif action == "GetVolume":
            out = f"<CurrentVolume>{self.vol}</CurrentVolume>"
        elif action == "GetMute":
            out = "<CurrentMute>0</CurrentMute>"
        resp = web.StreamResponse(headers={"Content-Type": "text/xml"})     # in pieces, as real ones do
        await resp.prepare(request)
        for part in ("<Envelope><Body><R>", out, "</R></Body></Envelope>"):
            await resp.write(part.encode())
            await asyncio.sleep(0.01)
        return resp


class NetworkSpeaker(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sp = FakeSpeaker()
        app = web.Application()
        app.router.add_post("/{x}", self.sp.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.addAsyncCleanup(runner.cleanup)
        port = site._server.sockets[0].getsockname()[1]
        r = dlna.parse_description(f"http://127.0.0.1:{port}/d.xml", _DESC % "/av")

        async def publish(client, track_id):
            return f"http://x/{track_id}.flac", "audio/flac"
        self.c = dlna.DlnaClient("http://server", "KEF", "cast-1", "tok", r, publish)
        self.http = dlna.aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)
        self.c._up = dlna.Upnp(r, self.http)
        self.sent = []

        async def send(cmd, **kw):
            self.sent.append((cmd, kw))
        self.c._send_command = send

    def snap(self, **kw):
        return {"room": "u:1", "active_device_id": "cast-1", "status": "playing", "position": 0.0, "seek_seq": 1,
                "volume": 1.0, "muted": False, "current_track": {"id": 1, "title": "A & B", "duration": 200}, **kw}

    async def test_plays_from_where_the_music_was(self):
        await self.c._apply(self.snap(position=50.0))
        self.assertEqual((self.sp.state, self.sp.uri), ("PLAYING", "http://x/1.flac"))
        await self.c._watch()
        self.assertEqual(self.sp.pos, 50)

    async def test_taking_over_never_blasts(self):
        await self.c._apply(self.snap(volume=1.0))
        self.assertEqual(self.sent[0], ("volume", {"level": 0.3}))
        await self.c._apply(self.snap(volume=1.0))      # sent before the server heard us
        self.assertEqual(self.sp.vol, 30)
        await self.c._apply(self.snap(volume=0.3))
        await self.c._apply(self.snap(volume=0.4))
        self.assertEqual(self.sp.vol, 40)

    async def test_pause_seek_resume(self):
        await self.c._apply(self.snap())
        await self.c._watch()
        await self.c._apply(self.snap(status="paused"))
        self.assertEqual(self.sp.state, "PAUSED_PLAYBACK")
        await self.c._apply(self.snap(status="playing", seek_seq=2, position=90.0))
        self.assertEqual((self.sp.state, self.sp.pos), ("PLAYING", 90))
        self.assertEqual(self.sp.log.count("SetAVTransportURI"), 1)

    async def test_track_end_moves_on_but_a_stop_button_pauses(self):
        await self.c._apply(self.snap())
        self.sp.pos = 198
        await self.c._watch()
        self.sp.state = "STOPPED"
        await self.c._watch()
        self.assertEqual(self.sent[-1], ("track_ended", {"track_id": 1}))
        await self.c._apply(self.snap(current_track={"id": 2, "duration": 200}))
        self.sp.pos = 60
        await self.c._watch()
        self.sp.state = "STOPPED"
        await self.c._watch()
        self.assertEqual(self.sent[-1][0], "pause")

    async def test_another_app_takes_the_speaker(self):
        await self.c._apply(self.snap())
        await self.c._watch()
        self.sp.uri = "spotify:track"
        await self.c._watch()
        self.assertEqual(self.sent[-1][0], "release")
        stops = self.sp.log.count("Stop")
        await self.c._apply(self.snap(active_device_id=None))
        self.assertEqual(self.sp.log.count("Stop"), stops)      # theirs keeps playing

    async def test_refused_track_pauses_instead_of_playing_silence(self):
        self.sp.refuse = True
        task = asyncio.create_task(self.c._tick_loop())
        await self.c._on_snapshot(self.snap())
        await asyncio.sleep(0.3)
        task.cancel()
        self.assertIn(("pause", {"via": "speaker"}), self.sent)


class Bluetooth(unittest.TestCase):
    def test_what_is_a_speaker(self):
        self.assertTrue(bluetooth.is_speaker({"UUIDs": ["0000110B-0000-1000-8000-00805F9B34FB"]}))
        self.assertTrue(bluetooth.is_speaker({"Class": 0x240414}))
        self.assertFalse(bluetooth.is_speaker({"Class": 0x5A020C, "UUIDs": []}))     # a phone
        self.assertFalse(bluetooth.is_speaker({}))                                  # a sensor


class AirPlay(unittest.IsolatedAsyncioTestCase):
    async def test_take_turns(self):
        grail, log = {"on": True}, []

        async def playing():
            return grail["on"]

        async def pause():
            grail["on"] = False
            log.append("pause")

        async def end():
            log.append("end")
        t = airplay.Turns(playing, pause, end)
        await t.step(False)
        self.assertEqual(log, [])
        for _ in range(3):
            await t.step(True)                  # AirPlay began: Grail pauses, once
        self.assertEqual(log, ["pause"])
        grail["on"] = True
        await t.step(True)                      # someone pressed play in Grail
        for _ in range(5):                      # it looks active a few seconds longer
            await t.step(True)
        self.assertEqual(log, ["pause", "end"])
        await t.step(False)
        await t.step(True)                      # AirPlay again
        self.assertEqual(log, ["pause", "end", "pause"])

    def test_config(self):
        self.assertIn('name = "Living room";', airplay.config('Living" room\\', "default"))
        self.assertEqual(airplay.default_interface("Iface Destination\neth1 0011\neth0 00000000 0101"), "eth0")


if __name__ == "__main__":
    unittest.main()
