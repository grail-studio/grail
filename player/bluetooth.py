"""Bluetooth speakers for the finder: search, pair, stay connected.

BlueZ (the machine's own Bluetooth service) does the radio part, over D-Bus;
BlueALSA turns a connected speaker into a sound output that mpv can play to.
Both are optional: without them the finder just doesn't offer Bluetooth.

The machine needs BlueALSA's D-Bus permission file in /etc/dbus-1/system.d
(docker/bluealsa.conf), and the container the bus: /run/dbus.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import time

try:
    from dbus_fast import BusType, Message, MessageType, Variant
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import ServiceInterface, method
except ImportError:                      # an older image
    MessageBus = None

logger = logging.getLogger("bluetooth")

_BLUEZ = "org.bluez"
_DEVICE = "org.bluez.Device1"
_AUDIO_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
_SEARCH_S = 30           # an inquiry round is 10 s, and not every speaker answers the first
_KEEP_FOUND_S = 300
PREFIX = "bt:"


class BluetoothError(Exception):
    pass


def is_speaker(props: dict) -> bool:
    """Says it can play music (or at least that it is an audio device)."""
    if any(u.lower() == _AUDIO_SINK for u in props.get("UUIDs") or []):
        return True
    return ((props.get("Class") or 0) >> 8) & 0x1F == 0x04


def _entry(props: dict) -> dict:
    mac = props["Address"]
    return {"uid": PREFIX + mac, "kind": "bluetooth", "name": props.get("Alias") or props.get("Name") or mac,
            "detail": mac, "device": f"alsa/bluealsa:DEV={mac},PROFILE=a2dp"}


def _retry_after(failures: int) -> int:
    """Looking for a switched-off speaker takes radio time from everything
    else on Bluetooth (sensors in Home Assistant, say): often at first, then rarely."""
    return 20 if failures < 6 else 120


if MessageBus:
    class _Agent(ServiceInterface):
        """Speakers have no keyboard: agree without a code."""

        def __init__(self):
            super().__init__("org.bluez.Agent1")

        @method()
        def Release(self):
            pass

        @method()
        def RequestConfirmation(self, device: "o", passkey: "u"):
            pass

        @method()
        def RequestAuthorization(self, device: "o"):
            pass

        @method()
        def AuthorizeService(self, device: "o", uuid: "s"):
            pass

        @method()
        def RequestPinCode(self, device: "o") -> "s":
            return "0000"                # what old speakers expect

        @method()
        def Cancel(self):
            pass


class Bluetooth:
    def __init__(self):
        self.bus = None
        self.adapter: str | None = None
        self.found: dict[str, tuple[dict, float]] = {}     # uid → (entry, seen at)
        self.connected: dict[str, dict] = {}               # uid → entry, of the added ones
        self._added: set[str] = set()
        self._keepers: dict[str, asyncio.Task] = {}
        self._busy = asyncio.Lock()                        # one radio: one thing at a time
        self._alsa = None

    async def start(self) -> bool:
        if not MessageBus or not shutil.which("bluealsa"):
            return False
        try:
            self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
            objects = await self._objects()
            self.adapter = next((p for p, i in objects.items() if "org.bluez.Adapter1" in i), None)
            if not self.adapter:
                raise BluetoothError("no Bluetooth adapter")
            path = "/org/grail/agent"
            self.bus.export(path, _Agent())
            await self._call("/org/bluez", "org.bluez.AgentManager1", "RegisterAgent", "os", [path, "NoInputNoOutput"])
            self._alsa = await asyncio.create_subprocess_exec("bluealsa", "-p", "a2dp-source")
            await asyncio.sleep(1)
            if self._alsa.returncode is not None:
                raise BluetoothError("BlueALSA didn't start (is its D-Bus permission file installed?)")
        except Exception as exc:
            logger.info("No Bluetooth speakers: %s", exc or type(exc).__name__)
            self.stop()
            return False
        logger.info("Bluetooth is ready")
        return True

    def stop(self) -> None:
        for t in self._keepers.values():
            t.cancel()
        if self._alsa and self._alsa.returncode is None:
            self._alsa.terminate()
        if self.bus:
            self.bus.disconnect()
        self.bus = None

    # ── D-Bus ────────────────────────────────────────────────────────────

    async def _call(self, path: str, interface: str, member: str, signature: str = "", body=None, timeout: float = 10):
        ans = await asyncio.wait_for(self.bus.call(Message(
            destination=_BLUEZ, path=path, interface=interface, member=member,
            signature=signature, body=body or [])), timeout)
        if ans.message_type == MessageType.ERROR:
            raise BluetoothError(f"{member}: {(ans.body or [ans.error_name])[0]}")
        return ans.body

    async def _objects(self) -> dict:
        raw = (await self._call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"))[0]
        return {p: {i: {k: v.value for k, v in props.items()} for i, props in ifs.items()} for p, ifs in raw.items()}

    async def _device(self, uid: str) -> tuple[str, dict] | None:
        mac = uid[len(PREFIX):]
        for path, ifs in (await self._objects()).items():
            if ifs.get(_DEVICE, {}).get("Address") == mac and path.startswith(self.adapter):
                return path, ifs[_DEVICE]
        return None

    # ── Search ───────────────────────────────────────────────────────────

    async def search(self) -> None:
        """Only when someone asks: a search disturbs Bluetooth music and sensors."""
        async with self._busy:
            try:
                await self._call(self.adapter, "org.bluez.Adapter1", "SetDiscoveryFilter", "a{sv}",
                                 [{"Transport": Variant("s", "bredr")}])
                await self._call(self.adapter, "org.bluez.Adapter1", "StartDiscovery")
            except (BluetoothError, asyncio.TimeoutError) as exc:
                logger.warning("Bluetooth search: %s", exc or "no answer")
                return
            try:
                for _ in range(_SEARCH_S // 2):
                    await asyncio.sleep(2)
                    for ifs in (await self._objects()).values():
                        props = ifs.get(_DEVICE)
                        # RSSI: heard just now, not remembered from some other day.
                        if props and "RSSI" in props and is_speaker(props):
                            e = _entry(props)
                            self.found[e["uid"]] = (e, time.monotonic())
            finally:
                try:
                    await self._call(self.adapter, "org.bluez.Adapter1", "StopDiscovery")
                except (BluetoothError, asyncio.TimeoutError):
                    pass

    def report(self) -> list[dict]:
        now = time.monotonic()
        self.found = {u: f for u, f in self.found.items() if now - f[1] < _KEEP_FOUND_S}
        return [*{**{u: f[0] for u, f in self.found.items()}, **self.connected}.values()]

    # ── The added ones ───────────────────────────────────────────────────

    async def keep(self, wanted: set[str]) -> None:
        """`wanted`: every Bluetooth speaker added in the app."""
        for uid in self._added - wanted:
            self._keepers.pop(uid).cancel()
            self.connected.pop(uid, None)
            await self._unpair(uid)
        for uid in wanted - self._added:
            self._keepers[uid] = asyncio.create_task(self._keeper(uid))
        self._added = set(wanted)

    async def _unpair(self, uid: str) -> None:
        try:
            dev = await self._device(uid)
            if dev:
                await self._call(self.adapter, "org.bluez.Adapter1", "RemoveDevice", "o", [dev[0]])
        except (BluetoothError, asyncio.TimeoutError) as exc:
            logger.info("Couldn't forget %s: %s", uid, exc)

    async def _keeper(self, uid: str) -> None:
        failures = 0
        while True:
            try:
                dev = await self._device(uid)
                if dev and dev[1].get("Connected") and dev[1].get("ServicesResolved"):
                    if uid not in self.connected:
                        logger.info("%s is connected", dev[1].get("Alias"))
                    self.connected[uid] = _entry(dev[1])
                    failures = 0
                    await asyncio.sleep(5)
                    continue
                self.connected.pop(uid, None)
                if not dev:
                    raise BluetoothError("not seen yet: put it in pairing mode and search again")
                async with self._busy:
                    await self._connect(*dev)
                failures = 0
                await asyncio.sleep(2)
            except (BluetoothError, asyncio.TimeoutError) as exc:
                failures += 1
                if failures in (1, 6):
                    logger.info("%s: %s", uid, exc or "no answer")
                await asyncio.sleep(_retry_after(failures))

    async def _connect(self, path: str, props: dict) -> None:
        if not props.get("Paired"):
            await self._call(path, _DEVICE, "Pair", timeout=40)
        if not props.get("Trusted"):     # lets it connect by itself when switched on
            await self._call(path, "org.freedesktop.DBus.Properties", "Set", "ssv",
                             [_DEVICE, "Trusted", Variant("b", True)])
        await self._call(path, _DEVICE, "Connect", timeout=30)
