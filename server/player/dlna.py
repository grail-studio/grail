"""Speakers that play from the network by themselves: anything that is a UPnP
(DLNA) media renderer — KEF LS50 Wireless II and LS60, many network amplifiers
and streamers. Nothing is installed on them: this side tells the speaker which
address to play, and the speaker fetches the music.

To the Grail server such a speaker is a cast client like any other
(player/cast_client.py); only the "make sound" part differs. player/finder.py
finds them and runs one DlnaClient for each.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html import escape
from urllib.parse import urljoin, urlparse

import aiohttp

from player.cast_client import CastClient

logger = logging.getLogger("dlna")

_AVT = "urn:schemas-upnp-org:service:AVTransport:"
_RC = "urn:schemas-upnp-org:service:RenderingControl:"
_STOPPED = ("STOPPED", "NO_MEDIA_PRESENT")
_START_TIMEOUT_S = 20      # a speaker that isn't playing by then won't
_END_SLACK_S = 8           # stopped this close to the end = the track ended
_LOST_AFTER = 6            # polls in a row without an answer


class SpeakerGone(Exception):
    """Switched off or off the network."""


class SoapError(Exception):
    """The speaker refused a command."""


@dataclass
class Renderer:
    uid: str
    name: str
    model: str
    address: str
    av_url: str
    av_type: str
    rc_url: str | None
    rc_type: str | None
    rc_scpd: str | None = None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_description(location: str, xml: str) -> Renderer | None:
    """A device description; None when it can't be told what to play."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    base = next((e.text.strip() for e in root if _local(e.tag) == "URLBase" and (e.text or "").strip()), location)
    host = urlparse(location).hostname or ""
    for dev in root.iter():
        if _local(dev.tag) != "device":
            continue
        own = {_local(c.tag): (c.text or "").strip() for c in dev}
        services: dict[str, tuple[str, str]] = {}
        scpd: dict[str, str] = {}
        for lst in (c for c in dev if _local(c.tag) == "serviceList"):
            for svc in lst:
                f = {_local(c.tag): (c.text or "").strip() for c in svc}
                url = urljoin(base, f.get("controlURL", ""))
                # A description may only send us back to the speaker it is from.
                if urlparse(url).hostname == host:
                    services[f.get("serviceType", "")] = (url, f.get("serviceType", ""))
                about = urljoin(base, f.get("SCPDURL", ""))
                if f.get("SCPDURL") and urlparse(about).hostname == host:
                    scpd[f.get("serviceType", "")] = about
        av = next((v for k, v in services.items() if k.startswith(_AVT)), None)
        if not av:
            continue
        rc = next((v for k, v in services.items() if k.startswith(_RC)), (None, None))
        model = " ".join(dict.fromkeys(x for x in (own.get("manufacturer"), own.get("modelName")) if x))
        return Renderer(uid=own.get("UDN") or location, name=own.get("friendlyName") or model or host,
                        model=model, address=host, av_url=av[0], av_type=av[1], rc_url=rc[0], rc_type=rc[1],
                        rc_scpd=scpd.get(rc[1] or ""))
    return None


async def read_text(resp: aiohttp.ClientResponse, limit: int = 300_000) -> str:
    """The whole answer (it comes in pieces), but never an endless one."""
    data = b""
    async for chunk in resp.content.iter_any():
        data += chunk
        if len(data) > limit:
            break
    return data[:limit].decode("utf-8", "replace")


def _clock(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def _seconds(text: str | None) -> float | None:
    m = re.fullmatch(r"(\d+):(\d\d):(\d\d)(?:\.\d+)?", (text or "").strip())
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) if m else None


def didl(track: dict, url: str, mime: str) -> str:
    """What the speaker shows on its screen or in its own app."""
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
            '<item id="1" parentID="0" restricted="1">'
            f'<dc:title>{escape(str(track.get("title") or ""))}</dc:title>'
            f'<dc:creator>{escape(str(track.get("artist") or ""))}</dc:creator>'
            f'<upnp:artist>{escape(str(track.get("artist") or ""))}</upnp:artist>'
            f'<upnp:album>{escape(str(track.get("album") or ""))}</upnp:album>'
            '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            f'<res protocolInfo="http-get:*:{mime}:*">{escape(url)}</res></item></DIDL-Lite>')


def parse_max_volume(xml: str) -> int:
    """The top of the speaker's own volume scale; nearly always 100."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return 100
    for var in (e for e in root.iter() if _local(e.tag) == "stateVariable"):
        if any(_local(c.tag) == "name" and (c.text or "").strip() == "Volume" for c in var):
            for e in var.iter():
                if _local(e.tag) == "maximum" and (e.text or "").strip().isdigit():
                    return int(e.text) or 100
    return 100


class Upnp:
    """The few UPnP calls a speaker needs to understand."""

    def __init__(self, renderer: Renderer, http: aiohttp.ClientSession):
        self.r = renderer
        self.http = http
        self.max_volume = 100

    async def _call(self, url: str, service: str, action: str, **args) -> dict[str, str]:
        body = ('<?xml version="1.0" encoding="utf-8"?>'
                '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{service}"><InstanceID>0</InstanceID>'
                + "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in args.items())
                + f"</u:{action}></s:Body></s:Envelope>")
        async with self.http.post(url, data=body.encode(), timeout=aiohttp.ClientTimeout(total=6), headers={
                "Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{service}#{action}"'}) as resp:
            text = await read_text(resp)
            if resp.status != 200:
                code = re.search(r"<errorDescription>([^<]*)", text)
                raise SoapError(f"{action}: {code[1] if code else resp.status}")
        try:
            return {_local(e.tag): (e.text or "") for e in ET.fromstring(text).iter()}
        except ET.ParseError as exc:
            raise SoapError(f"{action}: unreadable answer") from exc

    async def learn(self) -> None:
        if not self.r.rc_scpd:
            return
        try:
            async with self.http.get(self.r.rc_scpd, timeout=aiohttp.ClientTimeout(total=6)) as resp:
                self.max_volume = parse_max_volume(await read_text(resp))
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            pass

    async def av(self, action: str, **args) -> dict[str, str]:
        return await self._call(self.r.av_url, self.r.av_type, action, **args)

    async def load(self, url: str, metadata: str) -> None:
        await self.av("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=metadata)

    async def play(self) -> None:
        await self.av("Play", Speed=1)

    async def state(self) -> str:
        return (await self.av("GetTransportInfo")).get("CurrentTransportState", "")

    async def position(self) -> tuple[float | None, str]:
        a = await self.av("GetPositionInfo")
        return _seconds(a.get("RelTime")), a.get("TrackURI", "")

    async def seek(self, seconds: float) -> None:
        await self.av("Seek", Unit="REL_TIME", Target=_clock(seconds))

    async def volume(self) -> tuple[float, bool] | None:
        if not self.r.rc_url:
            return None
        v = await self._call(self.r.rc_url, self.r.rc_type, "GetVolume", Channel="Master")
        try:
            level = int(v["CurrentVolume"]) / self.max_volume
        except (KeyError, ValueError):
            return None
        try:
            m = await self._call(self.r.rc_url, self.r.rc_type, "GetMute", Channel="Master")
            muted = m.get("CurrentMute", "").strip().lower() in ("1", "true", "yes")
        except SoapError:
            muted = False
        return round(min(1.0, level), 2), muted

    async def set_volume(self, level: float) -> None:
        if self.r.rc_url:
            await self._call(self.r.rc_url, self.r.rc_type, "SetVolume", Channel="Master",
                             DesiredVolume=round(max(0.0, min(1.0, level)) * self.max_volume))

    async def set_mute(self, muted: bool) -> None:
        if self.r.rc_url:
            await self._call(self.r.rc_url, self.r.rc_type, "SetMute", Channel="Master", DesiredMute=int(muted))


class DlnaClient(CastClient):
    """One network speaker. Snapshots only say what should be; a worker brings
    the speaker there, one command at a time, always from the latest one."""

    def __init__(self, server: str, name: str, device_id: str, token: str, renderer: Renderer, publish):
        super().__init__(server, name, device_id, token)
        self._available = True          # no mpv involved
        self.renderer = renderer
        # async (client, track id) → (address for the speaker, its MIME type)
        self._publish = publish
        self._up: Upnp | None = None
        self._want: dict | None = None
        self._changed = asyncio.Event()
        self._lock = asyncio.Lock()
        self._uri = ""                  # what we told it to play
        self._duration = 0.0
        self._pos = 0.0
        self._pos_at = 0.0
        self._seen_playing = False
        self._started_at = 0.0
        self._resume_at: float | None = None
        self._odd = 0                   # polls in a row in a state nobody here asked for
        self._misses = 0
        self._vol_seen: tuple[float, bool] | None = None
        # (volume, muted, until): the last device's level, still in snapshots
        # already on their way when we reported the speaker's own.
        self._old_level: tuple[float, bool, float] | None = None

    async def run(self) -> None:
        # Never with the server's token. A new connection for every call: many
        # speakers hang up after each answer, and a reused one fails at random.
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True)) as http:
            self._up = Upnp(self.renderer, http)
            await self._up.learn()
            await super().run()

    async def _on_snapshot(self, snap: dict) -> None:
        self._want = snap
        self._changed.set()

    def _playhead(self) -> float | None:
        if not self._seen_playing or self._resume_at is not None:
            return None
        return self._pos + (time.monotonic() - self._pos_at)

    async def _silence(self) -> None:
        if self._uri:
            self._forget()
            try:
                await self._up.av("Stop")
            except Exception:
                pass

    def _forget(self) -> None:
        self._uri = ""
        self._current_track_id = None
        self._is_mpv_playing = False
        self._seen_playing = False
        self._resume_at = None
        self._odd = 0

    # ── Bringing the speaker to what the server says ─────────────────────

    async def _tick_loop(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self._changed.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            try:
                async with self._lock:
                    if self._changed.is_set():
                        self._changed.clear()
                        await self._apply(self._want or {})
                    elif self._is_active and self._uri:
                        await self._watch()
                self._misses = 0
            except SoapError as exc:
                logger.warning("%s: %s", self.name, exc)
                if self._is_active and not self._seen_playing and (self._want or {}).get("status") == "playing":
                    # It won't take this track: say so instead of a running clock in silence.
                    self._forget()
                    await self._send_command("pause", via="speaker")
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                self._misses += 1
                self._changed.set()     # what wasn't done still has to be
                logger.warning("%s doesn't answer (%s)", self.name, exc or type(exc).__name__)
                if self._misses >= _LOST_AFTER:
                    raise SpeakerGone(self.name) from exc
                await asyncio.sleep(2)

    async def _apply(self, snap: dict) -> None:
        moved = snap.get("room") != self._room
        if moved:
            self._room = snap.get("room")
            self._last_seek_seq = None
        was_active = self._is_active
        self._is_active = snap.get("active_device_id") == self.device_id
        if not self._is_active:
            await self._silence()
            return
        seek_seq, seeked = snap.get("seek_seq"), False
        if isinstance(seek_seq, int):
            seeked = self._last_seek_seq is not None and seek_seq != self._last_seek_seq
            self._last_seek_seq = seek_seq

        await self._apply_volume(snap, fresh=moved or not was_active)

        track = snap.get("current_track") or {}
        playing = snap.get("status") == "playing"
        position = float(snap.get("position") or 0.0)
        if track.get("id") is None:
            await self._silence()
        elif track["id"] != self._current_track_id:
            # A paused track isn't sent: the speaker would switch itself on.
            if playing:
                await self._start(track, position)
            else:
                await self._silence()
        else:
            if playing and not self._is_mpv_playing:
                if await self._up.state() != "PAUSED_PLAYBACK":     # it gave up waiting
                    await self._start(track, position)
                    return
                await self._up.play()
                self._is_mpv_playing = True
                self._pos, self._pos_at, self._odd = position, time.monotonic(), 0
            elif not playing and self._is_mpv_playing:
                self._is_mpv_playing = False
                self._odd = 0
                try:
                    await self._up.av("Pause")
                except SoapError:           # some can only stop
                    await self._silence()
                    return
            if seeked:
                await self._seek(position)

    async def _start(self, track: dict, position: float) -> None:
        url, mime = await self._publish(self, track["id"])
        logger.info("%s plays %s — %s", self.name, track.get("artist"), track.get("title"))
        self._forget()
        try:
            await self._up.av("Stop")       # several refuse a new address while playing
        except SoapError:
            pass
        await self._up.load(url, didl(track, url, mime))
        self._uri = url
        self._current_track_id = track["id"]
        self._duration = float(track.get("duration") or 0)
        self._started_at = time.monotonic()
        self._pos, self._pos_at = 0.0, time.monotonic()
        # Most can't seek before they play.
        self._resume_at = position if position > 2 else None
        await self._up.play()
        self._is_mpv_playing = True

    async def _seek(self, position: float) -> None:
        if not self._seen_playing:
            self._resume_at = position
            return
        try:
            await self._up.seek(position)
            self._pos, self._pos_at = position, time.monotonic()
        except SoapError as exc:
            logger.info("%s can't seek: %s", self.name, exc)

    async def _apply_volume(self, snap: dict, fresh: bool) -> None:
        """Like the Pi's mixer (CastClient._sync_mixer_from_snapshot): taking
        over, the speaker's own level is the truth — never full blast because
        the last device was at 100% — and later only a moved slider counts."""
        vol, muted = float(snap.get("volume", 1.0)), bool(snap.get("muted", False))
        if fresh:
            self._vol_seen = self._snap_volume = self._snap_muted = None
            self._old_level = (vol, muted, time.monotonic() + 4)
            await self._report_volume()
            return
        if self._old_level:
            if time.monotonic() < self._old_level[2] and (vol, muted) == self._old_level[:2]:
                return
            self._old_level = None
        if self._snap_volume is not None:
            if vol != self._snap_volume:
                await self._up.set_volume(vol)
                self._vol_seen = (round(vol, 2), self._vol_seen[1] if self._vol_seen else muted)
            if muted != self._snap_muted:
                await self._up.set_mute(muted)
                self._vol_seen = (self._vol_seen[0] if self._vol_seen else round(vol, 2), muted)
        self._snap_volume, self._snap_muted = vol, muted

    async def _report_volume(self) -> None:
        """Turned on the speaker itself or with its remote: show it in the app."""
        try:
            now = await self._up.volume()
        except SoapError as exc:
            logger.info("%s won't tell its volume: %s", self.name, exc)
            return
        if now is None or (self._vol_seen and abs(now[0] - self._vol_seen[0]) < 0.015 and now[1] == self._vol_seen[1]):
            return
        self._vol_seen = now
        self._snap_volume, self._snap_muted = now
        await self._send_command("volume", level=now[0])
        await self._send_command("mute", muted=now[1])

    async def _mixer_loop(self) -> None:
        while True:
            await asyncio.sleep(3)
            if self._is_active and self._uri and not self._changed.is_set():
                try:
                    async with self._lock:
                        await self._report_volume()
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                    pass                    # _tick_loop counts those

    # ── What the speaker does by itself ──────────────────────────────────

    async def _watch(self) -> None:
        state = await self._up.state()
        pos, uri = await self._up.position()
        if uri and uri != self._uri and state in ("PLAYING", "TRANSITIONING"):
            # Spotify, AirPlay, another app: theirs now. Our music waits, paused.
            logger.info("%s was taken over by something else", self.name)
            at = self._playhead()
            self._forget()
            await self._send_command("release", **({} if at is None else {"position": at}))
            return

        if state == "PLAYING":
            self._seen_playing = True
            if pos is not None:
                self._pos, self._pos_at = pos, time.monotonic()
            if self._resume_at is not None:
                at, self._resume_at = self._resume_at, None
                await self._seek(at)
            if not self._is_mpv_playing:
                self._odd += 1
                if self._odd >= 3:          # its own play button
                    self._is_mpv_playing, self._odd = True, 0
                    await self._send_command("resume", via="speaker")
                return
            self._odd = 0
            return

        if not self._is_mpv_playing:
            return
        if state == "PAUSED_PLAYBACK" and self._seen_playing:
            self._odd += 1
            if self._odd >= 3:
                self._is_mpv_playing, self._odd = False, 0
                await self._send_command("pause", via="speaker")
        elif state in _STOPPED and self._seen_playing:
            ended, at = self._current_track_id, self._playhead() or self._pos
            near_end = not self._duration or at >= self._duration - _END_SLACK_S
            self._forget()
            if near_end:
                await self._send_command("track_ended", track_id=ended)
            else:
                await self._send_command("pause", via="speaker")
        elif time.monotonic() - self._started_at > _START_TIMEOUT_S and not self._seen_playing:
            logger.warning("%s didn't start playing (%s)", self.name, state or "no state")
            await self._silence()
            await self._send_command("pause", via="speaker")
