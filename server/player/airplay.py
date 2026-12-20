#!/usr/bin/env python3
"""This machine's sound output as an AirPlay speaker: it appears in the
iPhone's own list next to AirPods, works from every app, and the phone's volume
buttons turn it. The music then comes from the phone, not from Grail.

Runs shairport-sync (classic AirPlay) with its own little D-Bus and Avahi. The
output is shared with Grail's speaker on this machine through ALSA's dmix (the
two containers need the same IPC namespace), and they take turns: AirPlay
starting pauses Grail, Grail starting ends AirPlay.

    python -m player.airplay --name "Raspberry Pi"

Needs the machine's own network (Docker: network_mode: host). With a firewall,
let the home network in to TCP 5000 and UDP 6001-6010.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import subprocess
from pathlib import Path

import aiohttp

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("airplay")

_RUN = Path("/run/grail-airplay")
_ACTIVE = _RUN / "active"
_OBJ, _IFACE = "/org/gnome/ShairportSync", "org.gnome.ShairportSync"

_POLICY = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><policy user="root"><allow own="org.gnome.ShairportSync"/><allow own_prefix="org.mpris.MediaPlayer2"/>
<allow send_destination="org.gnome.ShairportSync"/></policy></busconfig>
"""


def quoted(text: str) -> str:
    """For shairport-sync's configuration file."""
    return '"' + text.replace("\\", "").replace('"', "").replace("%", "").strip()[:50] + '"'


def config(name: str, output: str) -> str:
    return f"""general = {{
  name = {quoted(name)};
  port = 5000;
  udp_port_base = 6001;
  udp_port_range = 10;
  interpolation = "basic";
  dbus_service_bus = "system";
}};
sessioncontrol = {{
  run_this_before_entering_active_state = "{_RUN}/on";
  run_this_after_exiting_active_state = "{_RUN}/off";
  active_state_timeout = 5.0;
  wait_for_completion = "no";
  allow_session_interruption = "yes";
  session_timeout = 60;
}};
alsa = {{ output_device = {quoted(output)}; }};
"""


def default_interface(routes: str) -> str | None:
    """From /proc/net/route: where the home network is."""
    for line in routes.splitlines()[1:]:
        f = line.split()
        if len(f) > 2 and f[1] == "00000000":
            return f[0]
    return None


def _start(name: str, output: str) -> subprocess.Popen:
    _RUN.mkdir(parents=True, exist_ok=True)
    _ACTIVE.unlink(missing_ok=True)
    for script, body in (("on", f"touch {_ACTIVE}"), ("off", f"rm -f {_ACTIVE}")):
        (_RUN / script).write_text(f"#!/bin/sh\n{body}\n")
        (_RUN / script).chmod(0o755)
    (_RUN / "shairport.conf").write_text(config(name, output))
    # This container's own bus; the machine's isn't touched.
    Path("/etc/dbus-1/system.d/grail-airplay.conf").write_text(_POLICY)
    iface = default_interface(Path("/proc/net/route").read_text())
    (_RUN / "avahi.conf").write_text(
        "[server]\nhost-name=grail-airplay\nuse-ipv4=yes\nuse-ipv6=no\n"
        + (f"allow-interfaces={iface}\n" if iface else "")
        + "[publish]\npublish-hinfo=no\npublish-workstation=no\n[rlimits]\n")
    for pid in ("/run/dbus/pid", "/run/avahi-daemon/pid"):
        Path(pid).unlink(missing_ok=True)
    Path("/run/dbus").mkdir(exist_ok=True)
    subprocess.run(["dbus-uuidgen", "--ensure"], check=True)
    subprocess.run(["dbus-daemon", "--system", "--fork"], check=True)
    subprocess.run(["avahi-daemon", "--daemonize", "--no-chroot", "-f", str(_RUN / "avahi.conf")], check=True)
    return subprocess.Popen(["shairport-sync", "-c", str(_RUN / "shairport.conf")])


def _end_airplay() -> None:
    subprocess.run(["dbus-send", "--system", "--print-reply", f"--dest={_IFACE}", _OBJ, f"{_IFACE}.DropSession"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)


class Turns:
    """Who has the speaker. `step` is called about once a second."""

    def __init__(self, playing, pause, end_airplay):
        self._playing, self._pause, self._end = playing, pause, end_airplay
        self._was_active = False
        self._quiet = False         # Grail has been seen paused since AirPlay began
        self._ending = 0            # seconds since we ended it; it looks active a bit longer

    async def step(self, active: bool) -> None:
        began, self._was_active = active and not self._was_active, active
        if not active:
            return
        if began:
            self._quiet, self._ending = False, 0
        if self._ending:
            self._ending += 1
            if self._ending < 12:
                return
            self._ending, self._quiet = 0, True     # still there: end it again
        if not await self._playing():
            self._quiet = True
        elif self._quiet:
            logger.info("Grail plays here now: AirPlay steps aside")
            self._ending = 1
            await self._end()
        else:
            logger.info("AirPlay plays here now: Grail pauses")
            await self._pause()


async def run(server: str, token: str | None, shairport: subprocess.Popen) -> None:
    server = server.rstrip("/")
    async with aiohttp.ClientSession(headers={"X-Device-Token": token or ""},
                                     timeout=aiohttp.ClientTimeout(total=5)) as http:
        async def playing() -> bool:
            async with http.get(f"{server}/api/player/state") as r:
                r.raise_for_status()
                return (await r.json()).get("status") == "playing"

        async def pause() -> None:
            async with http.post(f"{server}/api/player/command", json={"cmd": "pause", "via": "airplay"}) as r:
                r.raise_for_status()

        async def end() -> None:
            await asyncio.to_thread(_end_airplay)

        turns = Turns(playing, pause, end)
        while shairport.poll() is None:
            if token:
                try:
                    await turns.step(_ACTIVE.exists())
                except (aiohttp.ClientError, asyncio.TimeoutError, subprocess.SubprocessError) as exc:
                    logger.warning("Can't ask Grail: %s", exc or type(exc).__name__)
            await asyncio.sleep(1)
    raise SystemExit(f"shairport-sync ended ({shairport.returncode})")


def main() -> None:
    ap = argparse.ArgumentParser(description="AirPlay speaker next to Grail's")
    ap.add_argument("--name", default=os.environ.get("AIRPLAY_NAME", "Grail"))
    ap.add_argument("--output", default=os.environ.get("AIRPLAY_OUTPUT", "sysdefault"),
                    help="ALSA output, e.g. sysdefault:CARD=DAC")
    ap.add_argument("--server", default=os.environ.get("GRAIL_SERVER", "http://localhost:8080"))
    ap.add_argument("--token", default=os.environ.get("GROOVE_DEVICE_TOKEN"),
                    help="Token of Grail's speaker on the same output, to take turns with it")
    a = ap.parse_args()
    shairport = _start(a.name, a.output)
    logger.info("AirPlay speaker %r on %s", a.name, a.output)
    try:
        asyncio.run(run(a.server, a.token, shairport))
    except KeyboardInterrupt:
        pass
    finally:
        shairport.terminate()


if __name__ == "__main__":
    main()
