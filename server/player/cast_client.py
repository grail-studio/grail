#!/usr/bin/env python3
"""Standalone cast-receiver client — run this on any machine with speakers
and network access to a Grail server to make that machine an output device
("speaker") the server can play music through. Not tied to the Flask process
in any way: talks to the server exclusively over the same HTTP/SSE surface a
browser tab uses (player/routes.py, player/devices.py), and asks `mpv` to
fetch audio directly from the server's /api/stream/<id> endpoint *as a URL*
— so audio genuinely flows over the network the same way a browser's
<audio> element gets it. There's no separate local audio pipeline for that
to fall out of sync with, and this file has no dependency on the beets DB,
the music library filesystem, or anything else server-internal — only
network access to the server's HTTP/SSE endpoints.

Run:
    python -m player.cast_client --server http://192.168.1.5:8080 --name "Living Room"

The first time, it shows a 4-digit code and waits: open the app's device list,
"New speaker wants to connect" → Add. The speaker gets its token and keeps it
(--token-file), so nothing has to be copied. A token can still be passed with
--token / GRAIL_DEVICE_TOKEN (speakers set up that way keep working).

In the app the speaker is just another device: "Play here" sends your queue
to it (player/speakers.py).

Requires `mpv` on PATH and a real audio output device (ALSA on Linux). This
repo's existing Dockerfile already installs mpv/alsa-utils, so the same
already-built image can run this — just override the command. Example
compose service (see docker-compose.cast-client.example.yml at the repo
root for the full version):

    cast-client:
      image: <same music-manager image>
      command: ["python", "-m", "player.cast_client",
                "--server", "http://<server-host>:8080", "--name", "Living Room"]
      devices: ["/dev/snd:/dev/snd"]
      group_add: ["audio"]
      environment:
        PULSE_SERVER: ""
      volumes:
        - ./cast-client-data:/app   # persists the generated device id across restarts
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import aiohttp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("cast_client")

_MPV_SOCK = "/tmp/groove-cast-mpv.sock"
_HEARTBEAT_INTERVAL = 8.0  # seconds — matches the browser's heartbeat cadence exactly,
                           # so this is the one and only position-correction path in the app
_TICK_INTERVAL = 1.0       # seconds — local mpv health/eof polling between snapshots
_STALL_EPSILON_S = 0.2     # time-pos jitters slightly even while healthy
_STALL_TICKS_BEFORE_RECOVERY = 4   # consecutive frozen ticks before restarting the stream


def _load_or_create_device_id(path: Path) -> str:
    if path.exists():
        existing = path.read_text().strip()
        if existing:
            return existing
    new_id = f"cast-{uuid.uuid4().hex[:12]}"
    try:
        path.write_text(new_id)
    except OSError:
        logger.warning("Could not persist device id to %s — a restart will register as a new device", path)
    return new_id



def _level_db(track: dict) -> float:
    """How much to turn this track up or down so tracks sound equally loud,
    never so far up that its peak clips. 0 when the server hasn't measured it."""
    import math
    try:
        g = float(track.get("gain_db") or 0)
        peak = float(track.get("peak") or 0)
    except (TypeError, ValueError):
        return 0.0
    if peak > 0:
        g = min(g, -20 * math.log10(peak))
    return max(-20.0, min(g, 12.0))

class AlsaMixer:
    """The machine's own volume (an ALSA simple mixer control, via `amixer`).

    The speaker's volume is the *device's* volume: the slider in the app turns
    the hardware/system level up and down, mpv itself stays at 100%, and a
    change made on the machine (alsamixer, a knob that drives the mixer) shows
    up in the app. `-M` uses the mapped (perceptual) scale, so 50% sounds like
    half rather than the bottom of a dB range.
    """
    _CANDIDATES = ("Master", "PCM", "Speaker", "Headphone", "Digital", "DAC")

    def __init__(self, control: str | None = None, card: str | None = None):
        self.card = card
        self.control: str | None = None
        if shutil.which("amixer") is None:
            logger.info("amixer not found — volume goes through mpv")
            return
        names = self._scontrols()
        if control:
            self.control = control if control in names else None
            if not self.control:
                logger.warning("Mixer control %r not found (have: %s) — volume goes through mpv", control, names)
        else:
            for name in self._CANDIDATES:
                if name in names and self._has_volume(name):
                    self.control = name
                    break
            if not self.control:
                self.control = next((n for n in names if self._has_volume(n)), None)
        if self.control:
            logger.info("Volume: ALSA mixer control %r%s", self.control, f" on card {card}" if card else "")

    @property
    def available(self) -> bool:
        return self.control is not None

    def _amixer(self, *args: str) -> str | None:
        cmd = ["amixer", "-M"]
        if self.card is not None:
            cmd += ["-c", str(self.card)]
        cmd += list(args)
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
        except Exception:
            return None

    def _scontrols(self) -> list[str]:
        out = self._amixer("scontrols") or ""
        return re.findall(r"Simple mixer control '([^']+)'", out)

    def _has_volume(self, name: str) -> bool:
        out = self._amixer("sget", name) or ""
        caps = re.search(r"Capabilities:(.*)", out)
        return bool(caps and "volume" in caps.group(1))

    def get(self) -> tuple[float, bool] | None:
        """(level 0..1, muted) or None when it can't be read."""
        if not self.control:
            return None
        out = self._amixer("sget", self.control)
        if not out:
            return None
        levels = [int(x) for x in re.findall(r"\[(\d+)%\]", out)]
        if not levels:
            return None
        switches = re.findall(r"\[(on|off)\]", out)
        muted = bool(switches) and all(sw == "off" for sw in switches)
        return round(sum(levels) / len(levels) / 100.0, 2), muted

    def set_level(self, level: float) -> None:
        if self.control:
            self._amixer("sset", self.control, f"{max(0, min(100, round(level * 100)))}%")

    def set_muted(self, muted: bool) -> None:
        if self.control:
            self._amixer("sset", self.control, "mute" if muted else "unmute")


class TokenRejected(Exception):
    """The server doesn't know this speaker's token (removed in the app)."""


async def pair(server: str, name: str) -> str:
    """Link this speaker to the server without copying a token by hand: ask
    for a code, wait until an admin taps "Add" in the app, take the token.
    New codes are asked for when one expires (15 min) or is dismissed."""
    server = server.rstrip("/")
    async with aiohttp.ClientSession() as http:
        while True:
            try:
                async with http.post(f"{server}/api/speakers/pair", json={"name": name},
                                     timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    req = await resp.json()
            except Exception as exc:
                logger.warning("Can't reach %s to link this speaker (%s) — retrying in 10s", server, exc)
                await asyncio.sleep(10)
                continue
            logger.info("=" * 60)
            logger.info("  Link this speaker: open the app → devices (speaker icon)")
            logger.info("  → \"New speaker wants to connect\" → Add.  Code: %s", req["code"])
            logger.info("=" * 60)
            while True:
                await asyncio.sleep(3)
                try:
                    async with http.get(f"{server}/api/speakers/pair/{req['pair_id']}",
                                        timeout=aiohttp.ClientTimeout(total=10)) as resp:
                        ans = await resp.json()
                except Exception:
                    continue
                status = ans.get("status")
                if status == "approved":
                    logger.info("Linked as speaker %r", ans.get("name"))
                    return ans["token"]
                if status == "rejected":
                    logger.info("The request was dismissed — asking again in 60s")
                    await asyncio.sleep(60)
                    break
                if status != "pending":
                    break   # expired: ask for a new code


class CastClient:
    def __init__(self, server: str, name: str, device_id: str, token: str,
                 mixer: AlsaMixer | None = None, audio_device: str | None = None,
                 sock: str = _MPV_SOCK):
        # One mpv per speaker: several speakers can share a process (player/finder.py).
        self._sock = sock
        self._audio_device = audio_device
        self.server = server.rstrip("/")
        self.token = token
        self.name = name
        self.device_id = device_id

        self._proc: subprocess.Popen | None = None
        self._current_track_id: int | None = None
        self._is_mpv_playing = False
        self._volume = 1.0
        self._muted = False
        self._is_active = False
        self._last_tick_pos: float | None = None
        self._stall_ticks = 0
        self._last_seek_seq: int | None = None
        self._room: str | None = None
        self._available = shutil.which("mpv") is not None
        if not self._available:
            logger.error("mpv not found on PATH — install it before running this client")

        # System volume (see AlsaMixer). When it's there, mpv runs at 100% and
        # the shared volume/mute in the player state mean the mixer's level.
        self._mixer = mixer if (mixer and mixer.available) else None
        # The volume/mute in the last snapshot seen. A snapshot only touches the
        # mixer when these change — someone moved the slider — so routine
        # snapshots never undo a change made on the machine itself.
        self._snap_volume: float | None = None
        self._snap_muted: bool | None = None
        # Last level read from / written to the mixer.
        self._mixer_seen: tuple[float, bool] | None = None

        self._session: aiohttp.ClientSession | None = None

    async def run(self) -> None:
        # Every request carries the speaker's token — it's this client's only credential.
        self._session = aiohttp.ClientSession(headers={"X-Device-Token": self.token})
        tasks = [asyncio.create_task(c) for c in (
            self._sse_loop(), self._heartbeat_loop(), self._tick_loop(), self._mixer_loop())]
        try:
            # The loops run forever; one ending means it failed (TokenRejected:
            # the speaker was removed). Stop the others with it.
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            for t in done:
                t.result()
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._silence()
            await self._session.close()

    # What a speaker of another kind does its own way (player/dlna.py).

    async def _silence(self) -> None:
        self._stop_mpv()

    def _playhead(self) -> float | None:
        return self._mpv_get("time-pos")

    # ── SSE state subscriber ─────────────────────────────────────────────

    async def _sse_loop(self) -> None:
        url = f"{self.server}/api/player/stream"
        while True:
            try:
                async with self._session.get(url, timeout=aiohttp.ClientTimeout(total=None)) as resp:
                    if resp.status == 401:
                        raise TokenRejected()
                    logger.info("Connected to %s", url)
                    buf = ""
                    async for chunk in resp.content.iter_any():
                        buf += chunk.decode("utf-8", "ignore")
                        while "\n\n" in buf:
                            event, buf = buf.split("\n\n", 1)
                            for line in event.splitlines():
                                if line.startswith("data:"):
                                    try:
                                        snap = json.loads(line[len("data:"):].strip())
                                    except json.JSONDecodeError:
                                        continue
                                    await self._on_snapshot(snap)
            except TokenRejected:
                raise
            except Exception as exc:
                logger.warning("SSE connection lost (%s) — reconnecting in 3s", exc)
                await asyncio.sleep(3)

    async def _on_snapshot(self, snap: dict) -> None:
        room = snap.get("room")
        if room and room != self._room:
            # Now playing someone else's player (or back to our own): its
            # seek counter means nothing next to the old room's.
            if self._room is not None:
                logger.info("Now playing %s", room)
            self._room = room
            self._last_seek_seq = None
        was_active = self._is_active
        self._is_active = self._available and snap.get("active_device_id") == self.device_id
        if self._mixer:
            await self._sync_mixer_from_snapshot(snap, became_active=self._is_active and not was_active)

        # A person moved the slider on another device: follow it. Ordinary
        # snapshots repeat the same seek_seq, so position echoes never rewind us.
        seq = snap.get("seek_seq")
        if isinstance(seq, int):
            if self._last_seek_seq is not None and seq != self._last_seek_seq and self._is_active and self._proc is not None:
                self._mpv_cmd({"command": ["seek", float(snap.get("position", 0.0)), "absolute"]})
            self._last_seek_seq = seq

        if not self._is_active:
            if self._proc is not None:
                self._stop_mpv()
            self._current_track_id = None
            return

        track = snap.get("current_track")
        track_id = track.get("id") if track else None

        if track_id != self._current_track_id:
            if track_id is None:
                self._stop_mpv()
                self._current_track_id = None
            else:
                self._play_track(
                    track, snap.get("position", 0.0), snap.get("status", "playing"),
                    snap.get("volume", 1.0), snap.get("muted", False),
                )
        else:
            self._sync_playback(snap)

    def _sync_playback(self, state: dict) -> None:
        """Same track as last snapshot — reconcile transport/volume/mute.
        Deliberately does NOT reconcile position here — an earlier attempt
        (so a seek from a different device would reach this client too)
        caused this client's own heartbeat to echo back a since-superseded
        position and rewind already-heard audio, among other regressions.
        Reverted; see the matching note in app.js's _reconcileActiveAudio."""
        if self._proc is None:
            return
        if self._proc.poll() is not None:
            # mpv exited on its own (crash, or finished without EOF registering first)
            ended = self._current_track_id
            self._current_track_id = None
            self._proc = None
            asyncio.create_task(self._send_command("track_ended", track_id=ended))
            return

        should_play = state.get("status") == "playing"
        if should_play != self._is_mpv_playing:
            self._mpv_set("pause", not should_play)
            self._is_mpv_playing = should_play

        if self._mixer:
            return   # volume lives in the system mixer (_sync_mixer_from_snapshot)
        vol = state.get("volume", 1.0)
        if vol != self._volume:
            self._volume = vol
            self._mpv_set("volume", int(vol * 100))
        muted = state.get("muted", False)
        if muted != self._muted:
            self._muted = muted
            self._mpv_set("mute", muted)

    def _play_track(
        self, track: dict, position: float, status: str, volume: float = 1.0, muted: bool = False,
    ) -> None:
        # Read volume/muted from the snapshot that triggered this call, not
        # self._volume/self._muted — those are otherwise only refreshed inside
        # _sync_playback, which never runs on the passive->active transition
        # (nor on a fresh track start), so they could still hold their __init__
        # defaults (1.0/False) or a stale value from whatever this client last
        # played. Found causing every "become active" / new-track moment to
        # launch mpv at the wrong volume until some unrelated command happened
        # to trigger _sync_playback again.
        self._volume = volume
        self._muted = muted
        if self._mixer:
            # The mixer carries the level; mpv must not attenuate on top of it.
            self._volume, self._muted = 1.0, False

        stream_url = f"{self.server}/api/stream/{track['id']}"
        self._stop_mpv()
        self._current_track_id = track["id"]

        args = [
            "mpv",
            "--no-video",
            "--no-terminal",
            "--really-quiet",
            f"--input-ipc-server={self._sock}",
            # mpv fetches the stream itself, so it needs the credential too.
            f"--http-header-fields=X-Device-Token: {self.token}",
            f"--volume={int(self._volume * 100)}",
        ]
        level = _level_db(track)
        if level:
            # Loudness levelling (server loudness.py): every track about as loud.
            args.append(f"--af=lavfi=[volume={level:.2f}dB]")
        if self._audio_device:
            args.append(f"--audio-device={self._audio_device}")
        if self._muted:
            args.append("--mute=yes")
        if status != "playing":
            args.append("--pause")
        if position > 0:
            args.append(f"--start={position}")
        args.append(stream_url)

        logger.info("Playing %s — %s (%s)", track.get("artist"), track.get("title"), stream_url)
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._is_mpv_playing = status == "playing"
        # Fresh stream — forget the previous playhead so the stall watchdog
        # doesn't read the restart itself as a frozen position.
        self._last_tick_pos = None
        self._stall_ticks = 0
        time.sleep(0.5)  # give mpv a moment to create the IPC socket

    def _stop_mpv(self) -> None:
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                pass
            self._proc = None
        try:
            os.unlink(self._sock)
        except FileNotFoundError:
            pass
        self._is_mpv_playing = False

    # ── mpv IPC helpers ───────────────────────────────────────────────────

    def _mpv_cmd(self, payload: dict) -> Any:
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.5)
            s.connect(self._sock)
            s.sendall(json.dumps(payload).encode() + b"\n")
            data = s.recv(4096)
            s.close()
            return json.loads(data)
        except Exception:
            return None

    def _mpv_get(self, prop: str) -> Any:
        r = self._mpv_cmd({"command": ["get_property", prop]})
        if r and r.get("error") == "success":
            return r.get("data")
        return None

    def _mpv_set(self, prop: str, value: Any) -> None:
        self._mpv_cmd({"command": ["set_property", prop, value]})

    # ── Heartbeat: presence + the app's one and only position-correction path ─

    async def _heartbeat_loop(self) -> None:
        while True:
            try:
                body: dict[str, Any] = {
                    "device_id": self.device_id,
                    "device_name": self.name,
                    "is_cast_client": True,
                }
                # Only while genuinely playing — same reasoning as the
                # browser's heartbeat (app.js): nothing should be drifting
                # while paused, so there's nothing to correct, and reporting
                # a paused position that later turns out stale/wrong risks
                # corrupting the shared pause position for everyone.
                if self._is_active and self._is_mpv_playing:
                    pos = self._playhead()
                    if pos is not None:
                        body["position_sec"] = round(float(pos))
                async with self._session.post(
                    f"{self.server}/api/player/heartbeat", json=body,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    await resp.read()
                    if resp.status == 401:
                        raise TokenRejected()
            except TokenRejected:
                raise
            except Exception as exc:
                logger.debug("Heartbeat failed: %s", exc)
            await asyncio.sleep(_HEARTBEAT_INTERVAL)

    # ── Local tick: eof/crash detection between snapshots ─────────────────

    async def _tick_loop(self) -> None:
        while True:
            await asyncio.sleep(_TICK_INTERVAL)
            if not self._is_active or self._proc is None or not self._is_mpv_playing:
                self._stall_ticks = 0
                continue
            if self._proc.poll() is not None:
                ended = self._current_track_id
                self._current_track_id = None
                self._proc = None
                self._stall_ticks = 0
                await self._send_command("track_ended", track_id=ended)
                continue
            if self._mpv_get("eof-reached"):
                ended = self._current_track_id
                self._current_track_id = None
                self._stall_ticks = 0
                await self._send_command("track_ended", track_id=ended)
                continue
            self._check_stall()

    def _check_stall(self) -> None:
        """mpv can stay alive and "playing" while its playhead is frozen — a
        stalled network read from /api/stream looks exactly like this. Nothing
        used to notice: only process death and EOF were checked, so the server
        kept reporting `playing` and every device's progress bar kept
        advancing from wall-clock while the Pi was silent."""
        pos = self._mpv_get("time-pos")
        # mpv reports buffering directly; trust it over inferring from time-pos.
        buffering = bool(self._mpv_get("paused-for-cache"))

        advanced = (
            pos is not None
            and self._last_tick_pos is not None
            and pos - self._last_tick_pos > _STALL_EPSILON_S
        )
        self._last_tick_pos = pos

        if advanced and not buffering:
            self._stall_ticks = 0
            return

        self._stall_ticks += 1
        if self._stall_ticks < _STALL_TICKS_BEFORE_RECOVERY:
            return

        # Restart the stream from where it froze rather than waiting for an
        # EOF that a stalled read will never deliver.
        self._stall_ticks = 0
        resume_at = pos if pos is not None else 0.0
        track_id = self._current_track_id
        logger.warning("Playback stalled at %.1fs — restarting stream", resume_at)
        if track_id is None:
            return
        self._play_track(
            {"id": track_id, "artist": "", "title": ""},
            resume_at, "playing", self._volume, self._muted,
        )

    # ── System volume (ALSA mixer) ───────────────────────────────────────

    async def _sync_mixer_from_snapshot(self, snap: dict, became_active: bool) -> None:
        vol = float(snap.get("volume", 1.0))
        muted = bool(snap.get("muted", False))
        prev_vol, prev_muted = self._snap_volume, self._snap_muted
        self._snap_volume, self._snap_muted = vol, muted

        if became_active:
            # Taking over as the speaker: the machine's own level is the truth,
            # not whatever the previous device was set to — report it. Except
            # a mixer sitting at 100% (the untouched default, and where it was
            # left while mpv did the attenuating) with a quieter level in the
            # app: take the app's level, so switching over can't blast at full.
            cur = self._mixer.get()
            if cur and cur[0] >= 0.99 and vol < 0.99:
                self._mixer.set_level(vol)
                self._mixer.set_muted(muted)
                self._mixer_seen = self._mixer.get()
                return
            await self._report_mixer(force=True)
            return
        if not self._is_active or prev_vol is None:
            return
        if vol != prev_vol:
            self._mixer.set_level(vol)
        if muted != prev_muted:
            self._mixer.set_muted(muted)
        if vol != prev_vol or muted != prev_muted:
            self._mixer_seen = self._mixer.get()

    async def _report_mixer(self, force: bool = False) -> None:
        cur = self._mixer.get()
        if cur is None:
            return
        seen = self._mixer_seen
        self._mixer_seen = cur
        if not force and seen is not None and abs(cur[0] - seen[0]) < 0.015 and cur[1] == seen[1]:
            return
        level, muted = cur
        # Expect the echo, so it isn't taken for a slider move.
        self._snap_volume, self._snap_muted = level, muted
        await self._send_command("volume", level=level)
        await self._send_command("mute", muted=muted)

    async def _mixer_loop(self) -> None:
        """Notice volume changes made on the machine itself and show them in
        the app — only while this is the speaker; otherwise the shared volume
        belongs to whichever device is playing."""
        if not self._mixer:
            return
        while True:
            await asyncio.sleep(2.0)
            if self._is_active:
                try:
                    await self._report_mixer()
                except Exception:
                    logger.debug("Mixer poll failed", exc_info=True)

    async def _send_command(self, cmd: str, **kwargs) -> None:
        try:
            body = {"cmd": cmd, "device_id": self.device_id, **kwargs}
            async with self._session.post(
                f"{self.server}/api/player/command", json=body,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                await resp.read()
        except Exception as exc:
            logger.debug("Command %s failed: %s", cmd, exc)


def main() -> None:
    ap = argparse.ArgumentParser(description="Grail speaker client")
    ap.add_argument("--server", required=True, help="Grail server address, e.g. http://192.168.1.5:8080")
    ap.add_argument("--name", default=(os.environ.get("GRAIL_SPEAKER_NAME") or os.environ.get("GROOVE_SPEAKER_NAME")) or socket.gethostname(),
                    help="Name shown in the app when linking (default: this machine's host name)")
    ap.add_argument("--token", default=(os.environ.get("GRAIL_DEVICE_TOKEN") or os.environ.get("GROOVE_DEVICE_TOKEN")),
                    help="Shared-speaker token (env GRAIL_DEVICE_TOKEN). Optional: without one "
                         "the speaker shows a code and waits to be added in the app")
    ap.add_argument("--token-file", default=(os.environ.get("GRAIL_TOKEN_FILE") or os.environ.get("GROOVE_TOKEN_FILE") or ".groove_speaker_token"),
                    help="Where a token received by linking is kept")
    ap.add_argument("--device-id", default=None, help="Stable device id (auto-generated and persisted if omitted)")
    ap.add_argument("--device-id-file", default=".groove_device_id", help="Where to persist the auto-generated device id")
    ap.add_argument("--mixer", default=(os.environ.get("GRAIL_MIXER") or os.environ.get("GROOVE_MIXER") or "none"),
                    help="Put the volume in the system's ALSA mixer instead of mpv: a control "
                         "name (e.g. PCM, Master) or 'auto'. Off by default — many USB DACs "
                         "expose a volume control that reports changes but doesn't change the "
                         "sound (found on the Pi's 'USB AUDIO DAC'), and mpv is the only thing "
                         "playing on the machine anyway")
    ap.add_argument("--mixer-card", default=(os.environ.get("GRAIL_MIXER_CARD") or os.environ.get("GROOVE_MIXER_CARD")),
                    help="ALSA card for --mixer (default: the default card)")
    args = ap.parse_args()

    device_id = args.device_id or _load_or_create_device_id(Path(args.device_id_file))
    token_file = Path(args.token_file)
    logger.info("Starting cast client %r (id=%s) -> %s", args.name, device_id, args.server)

    mode = (args.mixer or "none").strip()
    mixer = None if mode.lower() == "none" else AlsaMixer(None if mode.lower() == "auto" else mode, args.mixer_card)

    async def _main() -> None:
        token = args.token
        while True:
            if not token:
                try:
                    token = token_file.read_text().strip() or None
                except OSError:
                    token = None
            if not token:
                token = await pair(args.server, args.name)
                try:
                    token_file.write_text(token)
                except OSError:
                    logger.warning("Could not save the token to %s — a restart will ask to link again", token_file)
            client = CastClient(args.server, args.name, device_id, token, mixer=mixer)
            try:
                await client.run()
                return
            except TokenRejected:
                if args.token:
                    logger.error("The server rejected the token given with --token / GRAIL_DEVICE_TOKEN")
                    await asyncio.sleep(30)
                    continue
                logger.warning("This speaker was removed in the app — linking again")
                try:
                    token_file.unlink()
                except OSError:
                    pass
                token = None

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
