#!/usr/bin/env python3
"""Finds speakers and plays through the ones added in the app, so nothing has
to be installed or typed anywhere:

  network  speakers that fetch music themselves (UPnP/DLNA: player/dlna.py)
  wired    sound outputs of this very machine (USB DAC, jack, HDMI), through mpv
  bluetooth  speakers in pairing mode, through this machine's Bluetooth (player/bluetooth.py)

    python -m player.finder --server http://localhost:8080 --key-file /finder/key

Must run on the machine's own network (Docker: network_mode: host). With a
firewall, let the home network in to UDP 8771 (speakers answer the search
there) and TCP 8770 (speakers fetch the music there).
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiohttp import web

from player import bluetooth
from player.cast_client import CastClient, TokenRejected
from player.dlna import DlnaClient, Renderer, SoapError, SpeakerGone, parse_description, read_text

logger = logging.getLogger("finder")

_GROUP, _SSDP = "239.255.255.250", 1900
_SYNC_S = 4
_SCAN_S = 60
_ANSWER_S = 4
_FORGET_S = 300          # an address that hasn't answered for this long is dropped
_KEEP_LINKS = 4
_EXT = {"audio/flac": ".flac", "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/wav": ".wav"}


def parse_outputs(text: str, skip: tuple[str, ...] = ()) -> list[dict]:
    """`mpv --audio-device=help` → this machine's real outputs, one per plug."""
    out = []
    for dev, label in re.findall(r"'(alsa/plughw:[^']+)' \((.*)\)\s*$", text, re.M):
        card = re.search(r"CARD=([^,]+)", dev)
        if card and card[1] in skip:
            continue
        name = re.sub(r"\s+", " ", label.split("/Hardware device")[0]).strip()
        out.append({"uid": "wired:" + dev.split(":", 1)[1], "kind": "wired", "device": dev,
                    "name": name.split(",")[0].strip() or "Sound output", "detail": name})
    return out


class _Ssdp(asyncio.DatagramProtocol):
    def __init__(self, heard):
        self.heard = heard

    def datagram_received(self, data, addr):
        if data.startswith(b"M-SEARCH") or b"ssdp:byebye" in data:
            return
        m = re.search(rb"(?im)^location:\s*(\S+)", data)
        loc = m[1].decode("ascii", "ignore") if m else ""
        # A device may only speak for itself.
        if loc.startswith("http://") and urlparse(loc).hostname == addr[0]:
            self.heard(loc)


class Links:
    """Serves the music to network speakers. They can't sign in, so each track
    gets a random address that works for as long as it is recent."""

    def __init__(self, server: str, http: aiohttp.ClientSession, port: int):
        self.server, self.http, self.port = server, http, port
        self._links: dict[str, tuple[CastClient, int]] = {}

    async def publish(self, client: DlnaClient, track_id: int) -> tuple[str, str]:
        async with self.http.head(f"{self.server}/api/stream/{int(track_id)}",
                                  headers={"X-Device-Token": client.token},
                                  timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                raise SoapError(f"no file for track {track_id} ({resp.status})")
            mime = resp.headers.get("Content-Type", "audio/mpeg").split(";")[0].strip()
        mine = [k for k, v in self._links.items() if v[0] is client]
        for k in mine[:max(0, len(mine) - _KEEP_LINKS + 1)]:
            del self._links[k]
        key = secrets.token_urlsafe(16)
        self._links[key] = (client, int(track_id))
        ext = _EXT.get(mime) or mimetypes.guess_extension(mime) or ""
        return f"http://{_own_address(client.renderer.address)}:{self.port}/t/{key}/{int(track_id)}{ext}", mime

    def drop(self, client: CastClient) -> None:
        for k in [k for k, v in self._links.items() if v[0] is client]:
            del self._links[k]

    async def serve(self, request: web.Request) -> web.StreamResponse:
        hit = self._links.get(request.match_info["key"])
        if not hit:
            raise web.HTTPNotFound()
        client, track_id = hit
        headers = {"X-Device-Token": client.token, "Accept-Encoding": "identity"}
        if "Range" in request.headers:
            headers["Range"] = request.headers["Range"]
        async with self.http.request(request.method, f"{self.server}/api/stream/{track_id}", headers=headers,
                                     timeout=aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=60)) as up:
            out = web.StreamResponse(status=up.status)
            for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
                if h in up.headers:
                    out.headers[h] = up.headers[h]
            out.headers["transferMode.dlna.org"] = "Streaming"
            try:
                await out.prepare(request)
                if request.method != "HEAD":
                    async for chunk in up.content.iter_chunked(64 * 1024):
                        await out.write(chunk)
            except (ConnectionResetError, aiohttp.ClientConnectionError):
                pass            # skipped, or the speaker asks again from elsewhere
            return out


def _own_address(towards: str) -> str:
    """This machine's address as the speaker sees it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((towards, 9))
        return s.getsockname()[0]


class Finder:
    def __init__(self, server: str, key_file: Path, port: int, answer_port: int, skip: tuple[str, ...]):
        self.server = server.rstrip("/")
        self.key_file, self.port, self.answer_port, self.skip = key_file, port, answer_port, skip
        self.locations: dict[str, float] = {}        # description address → last answered
        self.renderers: dict[str, Renderer] = {}
        self.outputs: dict[str, dict] = {}
        self.running: dict[str, tuple[asyncio.Task, str]] = {}   # uid → (task, token)
        self.bt: bluetooth.Bluetooth | None = None
        self._bt_search: asyncio.Task | None = None
        self._missed: dict[str, int] = {}    # uid → searches in a row it didn't answer
        self._scan_now = asyncio.Event()
        self._scan_seen: int | None = None
        self._search: asyncio.DatagramTransport | None = None

    async def run(self) -> None:
        async with aiohttp.ClientSession() as http:
            self.http = http
            self.links = Links(self.server, http, self.port)
            app = web.Application()
            app.router.add_get("/t/{key}/{name}", self.links.serve)     # HEAD included
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            await web.TCPSite(runner, "0.0.0.0", self.port).start()
            await self._listen()
            bt = bluetooth.Bluetooth()
            if await bt.start():
                self.bt = bt
            try:
                await asyncio.gather(self._scan_loop(), self._sync_loop())
            finally:
                if self.bt:
                    self.bt.stop()
                for task, _ in self.running.values():
                    task.cancel()
                await asyncio.gather(*(t for t, _ in self.running.values()), return_exceptions=True)
                await runner.cleanup()

    # ── Looking around ───────────────────────────────────────────────────

    async def _listen(self) -> None:
        loop = asyncio.get_running_loop()
        heard = lambda loc: self.locations.setdefault(loc, time.monotonic()) if len(self.locations) < 200 else None
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.bind(("", self.answer_port))
        s.setblocking(False)
        self._search, _ = await loop.create_datagram_endpoint(lambda: _Ssdp(heard), sock=s)
        # Speakers also announce themselves now and then.
        n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            n.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            n.bind(("", _SSDP))
            n.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                         socket.inet_aton(_GROUP) + socket.inet_aton("0.0.0.0"))
            n.setblocking(False)
            await loop.create_datagram_endpoint(lambda: _Ssdp(heard), sock=n)
        except OSError as exc:
            n.close()
            logger.info("Can't listen for announcements (%s); searching still works", exc)

    async def _scan_loop(self) -> None:
        while True:
            self._scan_now.clear()
            try:
                await self._scan()
            except Exception:
                logger.exception("Search failed")
            try:
                await asyncio.wait_for(self._scan_now.wait(), _SCAN_S)
            except asyncio.TimeoutError:
                pass

    async def _scan(self) -> None:
        self.outputs = {o["uid"]: o for o in await self._outputs()}
        for _ in range(2):
            for st in ("urn:schemas-upnp-org:device:MediaRenderer:1", "urn:schemas-upnp-org:service:AVTransport:1"):
                self._search.sendto((f"M-SEARCH * HTTP/1.1\r\nHOST: {_GROUP}:{_SSDP}\r\n"
                                     f'MAN: "ssdp:discover"\r\nMX: 2\r\nST: {st}\r\n\r\n').encode(), (_GROUP, _SSDP))
            await asyncio.sleep(_ANSWER_S / 2)
        found = await asyncio.gather(*(self._describe(loc) for loc in list(self.locations)))
        now = {r.uid: r for r in found if r}
        if now.keys() != self.renderers.keys():
            logger.info("Network speakers: %s", ", ".join(f"{r.name} ({r.address})" for r in now.values()) or "none")
        self.renderers = now
        self._missed = {uid: 0 if uid in now else self._missed.get(uid, 0) + 1
                        for uid in self.running if not uid.startswith(("wired:", bluetooth.PREFIX))}

    async def _describe(self, loc: str) -> Renderer | None:
        try:
            async with self.http.get(loc, timeout=aiohttp.ClientTimeout(total=5), allow_redirects=False) as resp:
                text = await read_text(resp)
                self.locations[loc] = time.monotonic()
                return parse_description(loc, text) if resp.status == 200 else None
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            if time.monotonic() - self.locations.get(loc, 0) > _FORGET_S:
                self.locations.pop(loc, None)
            return None

    async def _outputs(self) -> list[dict]:
        if not shutil.which("mpv"):
            return []
        proc = await asyncio.create_subprocess_exec(
            "mpv", "--audio-device=help", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 10)
        except asyncio.TimeoutError:
            proc.kill()
            return []
        return parse_outputs(out.decode("utf-8", "replace"), self.skip)

    # ── Telling the server, running what was added ───────────────────────

    def _report(self) -> list[dict]:
        return ([{"uid": r.uid, "kind": "network", "name": r.name, "detail": f"{r.model} · {r.address}".strip(" ·")}
                 for r in self.renderers.values()]
                + [{k: o[k] for k in ("uid", "kind", "name", "detail")}
                   for o in [*self.outputs.values(), *(self.bt.report() if self.bt else [])]])

    async def _sync_loop(self) -> None:
        told = None
        while True:
            try:
                key = self.key_file.read_text().strip()
                async with self.http.post(f"{self.server}/api/finder/sync", json={"found": self._report()},
                                          headers={"X-Finder-Key": key},
                                          timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        raise RuntimeError(f"the server answered {resp.status}")
                    ans = await resp.json()
                if self._scan_seen is not None and ans["scan"] != self._scan_seen:
                    self._scan_now.set()
                    if self.bt and (self._bt_search is None or self._bt_search.done()):
                        self._bt_search = asyncio.create_task(self.bt.search())
                self._scan_seen = ans["scan"]
                await self._run_added(ans["run"])
                if told != "ok":
                    told = "ok"
                    logger.info("Connected to %s", self.server)
            except Exception as exc:
                if told != str(exc):
                    told = str(exc)
                    logger.warning("Can't reach Grail (%s), trying again", exc or type(exc).__name__)
            await asyncio.sleep(_SYNC_S)

    async def _run_added(self, want: list[dict]) -> None:
        wanted = {w["uid"]: w for w in want}
        blue = self.bt.connected if self.bt else {}
        if self.bt:
            await self.bt.keep({uid for uid in wanted if uid.startswith(bluetooth.PREFIX)})
        for uid, (task, token) in list(self.running.items()):
            # Switched off: stop saying it is online.
            off = self._missed.get(uid, 0) >= 3 or (uid.startswith(bluetooth.PREFIX) and uid not in blue)
            if off or task.done() or uid not in wanted or wanted[uid]["token"] != token:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                del self.running[uid]
                self._missed.pop(uid, None)
        for uid, w in wanted.items():
            if uid not in self.running and (uid in self.renderers or uid in self.outputs or uid in blue):
                self.running[uid] = (asyncio.create_task(self._play(uid, w)), w["token"])

    async def _play(self, uid: str, w: dict) -> None:
        tag = hashlib.sha256(uid.encode()).hexdigest()[:12]
        if uid in self.renderers:
            client = DlnaClient(self.server, w["name"], f"cast-{tag}", w["token"],
                                self.renderers[uid], self.links.publish)
        else:
            client = CastClient(self.server, w["name"], f"cast-{tag}", w["token"],
                                audio_device=(self.outputs.get(uid) or self.bt.connected[uid])["device"], sock=f"/tmp/grail-mpv-{tag}.sock")
        logger.info("%s is ready", w["name"])
        try:
            await client.run()
        except SpeakerGone:
            logger.info("%s went away; it comes back by itself", w["name"])
            self.renderers.pop(uid, None)        # until a search sees it again
        except TokenRejected:
            logger.info("%s was removed in the app", w["name"])
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s stopped", w["name"])
        finally:
            self.links.drop(client)


def main() -> None:
    ap = argparse.ArgumentParser(description="Finds speakers for Grail and plays through them")
    ap.add_argument("--server", default=os.environ.get("GRAIL_SERVER", "http://localhost:8080"))
    ap.add_argument("--key-file", default="/finder/key", help="The key the server leaves in the shared folder")
    ap.add_argument("--port", type=int, default=8770, help="TCP: speakers fetch the music here")
    ap.add_argument("--answer-port", type=int, default=8771, help="UDP: speakers answer the search here")
    ap.add_argument("--skip-cards", default=os.environ.get("GRAIL_SKIP_CARDS", ""),
                    help="ALSA cards something else already plays through, e.g. DAC")
    a = ap.parse_args()
    skip = tuple(c.strip() for c in a.skip_cards.split(",") if c.strip())
    try:
        asyncio.run(Finder(a.server, Path(a.key_file), a.port, a.answer_port, skip).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
