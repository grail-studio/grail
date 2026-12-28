"""Multi-device presence registry — who's currently connected (browser tabs
and cast clients alike), NOT playback state (that's player/state.py). Any
device — a browser tab or a `player.cast_client` instance running anywhere
on the network — calls the same /api/player/heartbeat endpoint the same way;
nothing here is aware of any specific device.
"""
from __future__ import annotations

import logging
import time as _time

from flask import Blueprint, g, jsonify, request

import accounts
from player import found, speakers
from player.routes import room_for_request, user_room
from player.state import PlayerHub

logger = logging.getLogger(__name__)

devices_bp = Blueprint("devices", __name__)

_devices: dict[str, dict] = {}
_DEVICE_TIMEOUT_SEC = 35.0

_hub: PlayerHub | None = None


def init_devices(hub: PlayerHub) -> None:
    global _hub
    _hub = hub


def _err(message: str, code: int = 400):
    return jsonify({"error": message}), code


# A phone playing a jam goes quiet once it is paused in the background (the
# app sleeps). It stays the jam's player this long, so the guests still see
# what was on and their Play reaches it when the app wakes.
_JAM_HOST_TIMEOUT_SEC = 20 * 60


def _hosting_jam(dev: dict) -> bool:
    uid = dev.get("user_id")
    if not uid or dev.get("is_cast_client"):
        return False
    if _hub.get(user_room(uid)).get_active_device_id() != dev.get("device_id"):
        return False
    return any(gst.get("status") == "joined" for gst in accounts.jam_state(uid).get("guests", []))


def _cleanup_devices() -> None:
    now = _time.time()
    gone = {k for k, v in _devices.items() if v.get("last_seen", 0) < now - _DEVICE_TIMEOUT_SEC
            and (v.get("last_seen", 0) < now - _JAM_HOST_TIMEOUT_SEC or not _hosting_jam(v))}
    for k in gone:
        _devices.pop(k, None)

    # Nothing ever cleared active_device_id if the active device simply
    # disappeared (crashed, unplugged, network drop) — it stayed "stuck"
    # forever, and no other device could become active without a manual
    # "Play here". Auto-release it here so playback can self-heal onto
    # whatever device the user picks next. Every room is checked: each
    # person's player and each shared speaker has its own active device.
    if gone:
        for st in _hub.all():
            active_id = st.get_active_device_id()
            if active_id and active_id in gone:
                st.release_active_device(active_id)


def _adopt_previous_instance(room, dev_id: str, base: str) -> None:
    """A browser tab (or the installed app) that was closed and reopened is the
    same device under a new id. If the speaker is still the old instance — same
    installation (`base`), gone quiet — hand the speaker role to the new one, so
    the person doesn't land on "playing on another device" and a manual "Play
    here". A live instance (a second tab) is left alone."""
    active = room.get_active_device_id()
    if not base or not active or active == dev_id:
        return
    if active != base and not active.startswith(base + "-"):
        return                                   # a different browser/device
    prev = _devices.get(active)
    if prev is None or _time.time() - prev.get("last_seen", 0) > 10:
        room.command("set_active", target_device_id=dev_id)
        logger.info("Device %s took over from its previous instance %s", dev_id, active)


@devices_bp.route("/api/player/heartbeat", methods=["POST"])
def api_player_heartbeat():
    """Presence only — playback state lives entirely in PlayerState.
    The active device also uses this to keep shared position honest against
    drift (browser tabs and cast clients alike, same endpoint, same shape)."""
    data = request.get_json(silent=True) or {}
    dev_id = data.get("device_id", "").strip()
    if not dev_id:
        return _err("device_id required")

    _cleanup_devices()

    shared = getattr(g, "device", None)
    user = getattr(g, "user", None)
    if shared:
        _devices[dev_id] = {
            "device_id": dev_id, "device_name": shared["name"], "is_cast_client": True,
            "shared_id": shared["id"], "last_seen": _time.time(),
        }
        room = _speaker_room(shared["id"], dev_id)
    elif user:
        room = _hub.get(user_room(user["id"]))
        info = data.get("device_info")
        _devices[dev_id] = {
            "device_id": dev_id, "device_name": data.get("device_name", "Unknown"),
            "is_cast_client": False, "user_id": user["id"], "last_seen": _time.time(),
            # What the device told us about itself (kind, OS, app or browser, build…).
            "info": info if isinstance(info, dict) else {},
        }
        _adopt_previous_instance(room, dev_id, (data.get("device_base") or "").strip())
    else:
        return _err("Not signed in", 401)

    # The phone playing the music says which version of the player it last
    # saw (its own commands' answers). Another number before this beat's own
    # seek means someone else changed it: a jam guest queued, skipped or paused.
    rev_before = room.get_state()["rev"]
    if dev_id == room.get_active_device_id() and "position_sec" in data:
        # A position report only means something while the music is playing. While
        # paused it is stale or zero (a freshly opened player has loaded nothing yet)
        # and used to overwrite the saved place, so the next Play began from the start.
        if room.get_state()["status"] == "playing":
            room.command("seek", position=float(data["position_sec"]), device_id=dev_id)

    owner = user["id"] if user else None
    mine = [d for d in _devices.values() if d.get("user_id") == owner]
    # Whether this device is the one that should be playing: the app takes the
    # music when another device moves it here ("Play on iPhone" on the web).
    out = {"peer_count": len(mine), "active": dev_id == room.get_active_device_id(),
           # Nobody plays this person's music: a phone that was playing it
           # (a jam's) takes it back instead of stopping.
           "free": room.get_active_device_id() is None}
    if out["active"]:
        known = data.get("rev")
        out["rev"] = room.get_state()["rev"]
        out["changed"] = isinstance(known, int) and known != rev_before
    if user:
        # Jam invitations ride along with the heartbeat every device already
        # sends every few seconds — no separate channel to keep open.
        out["jam"] = accounts.jam_state(user["id"])
    return jsonify(out)


def _carry_volume(src, dst) -> None:
    """The level belongs to the speaker, not to whoever's music it plays:
    moving between rooms takes it along, so nothing gets louder or quieter."""
    s = src.get_state()
    d = dst.get_state()
    if s["volume"] != d["volume"]:
        dst.command("volume", level=s["volume"])
    if s["muted"] != d["muted"]:
        dst.command("mute", muted=s["muted"])


def _speaker_room(speaker_id: str, dev_id: str):
    """The room a speaker renders right now. Its own room it always renders.
    Someone's room only while it is that room's speaker: once they move the
    music to another device ("Play here" on the phone), it goes home."""
    home = speakers.home_room(speaker_id)
    target = speakers.get_target(speaker_id)
    if target != home:
        room = _hub.get(target)
        if room.get_active_device_id() == dev_id:
            return room
        speakers.set_target(speaker_id, home)
        logger.info("Speaker %s left %s (the music moved to %s)", speaker_id, target,
                    room.get_active_device_id())
        _carry_volume(room, _hub.get(home))
    room = _hub.get(home)
    if room.get_active_device_id() != dev_id:
        room.command("set_active", target_device_id=dev_id)
    return room


def _jam_host(room: str, user: dict) -> dict | None:
    """The host, when `room` is someone else's player (a jam), else None."""
    if room.startswith("u:") and room[2:].isdigit() and room != user_room(user["id"]):
        return accounts.get_user(int(room[2:]))
    return None


def return_borrowed_speakers(host_id: int) -> None:
    """Someone left a jam, or it ended. A speaker that played for the host only
    because a guest brought it goes back to its own queue; the host's music
    pauses where it was. Speakers the host may use keep playing."""
    room_id = user_room(host_id)
    host = accounts.get_user(host_id)
    people = [host] + [accounts.get_user(u) for u in accounts.jam_guest_ids(host_id)]
    for dev in accounts.list_shared_devices():
        if speakers.get_target(dev["id"]) != room_id:
            continue
        if any(p and accounts.can_use_shared_device(p, dev["id"]) for p in people):
            continue
        room, home = _hub.get(room_id), speakers.home_room(dev["id"])
        live = _live_speaker(dev["id"])
        _carry_volume(room, _hub.get(home))
        if live and room.get_active_device_id() == live["device_id"]:
            room.command("release", device_id=live["device_id"])
        speakers.set_target(dev["id"], home)
        logger.info("Speaker %s went home from %s: the guest who brought it left", dev["id"], room_id)


def entered_jam(user_id: int, before: int | None) -> None:
    """Someone went into a jam (`before`: the host they were with until now).
    They listen there, so their own player pauses instead of holding a speaker,
    and speakers that were only lent to the jams they left go home."""
    for host_id in {before, user_id} - {None, accounts.jam_joined_host(user_id)}:
        return_borrowed_speakers(host_id)
    own = _hub.get(user_room(user_id))
    if own.get_state()["status"] == "playing":
        own.command("pause")


def _listening_on(speaker_id: str, user: dict, room: str) -> dict | None:
    """Who else is listening on this speaker right now: the person whose music
    it plays, unless that's the caller or the very player they're sending.
    Paused music frees the speaker, but not while it's a jam: people are in it."""
    target = speakers.get_target(speaker_id)
    if target == room:
        return None
    host = _jam_host(target, user)
    live = _live_speaker(speaker_id)
    if not host or not live:
        return None
    st = _hub.get(target)
    if st.get_active_device_id() != live["device_id"]:
        return None
    if st.get_state()["status"] != "playing" and not accounts.jam_guest_ids(host["id"]):
        return None
    return host


def _live_speaker(speaker_id: str) -> dict | None:
    return next((d for d in _devices.values() if d.get("shared_id") == speaker_id), None)


@devices_bp.route("/api/player/devices")
def api_player_devices():
    """The caller's own devices — other people's devices are none of their business."""
    user = getattr(g, "user", None)
    if not user:
        return _err("Not signed in", 401)
    _cleanup_devices()
    active_id = _hub.get(user_room(user["id"])).get_active_device_id()
    out = []
    now = _time.time()
    mine = user_room(user["id"])
    for d in _devices.values():
        # A speaker playing this person's music is one of their devices for now.
        if d.get("user_id") != user["id"] and not (
                d.get("shared_id") and speakers.get_target(d["shared_id"]) == mine):
            continue
        out.append({**d, "is_active": d["device_id"] == active_id,
                    "age_sec": round(now - d.get("last_seen", now), 1)})
    return jsonify(out)


@devices_bp.route("/api/player/shared")
def api_player_shared():
    """Shared speakers this user may drive, with whether the speaker is
    online and what it's playing (the jam's current state).

    With ?room=u:<host> (a guest in their jam): the speakers that jam may play
    on — the guest's own and the host's. `here` marks the one playing it."""
    user = getattr(g, "user", None)
    if not user:
        return _err("Not signed in", 401)
    st, err = room_for_request(request.args.get("room"))
    if err:
        return err
    host = _jam_host(st.room, user)
    allowed = {d["id"] for d in accounts.shared_devices_for(user)}
    if host:
        allowed |= {d["id"] for d in accounts.shared_devices_for(host)}
    _cleanup_devices()
    online = {d["shared_id"] for d in _devices.values() if d.get("shared_id")}
    names = {u["id"]: u["username"] for u in accounts.list_users()}
    out = []
    active_id = st.get_active_device_id()
    for dev in accounts.list_shared_devices():
        room_id = speakers.home_room(dev["id"])
        target = speakers.get_target(dev["id"])
        live = _live_speaker(dev["id"])
        here = bool(live) and target == st.room and live["device_id"] == active_id
        # A guest's speaker shows up for the host while it plays their music.
        if dev["id"] not in allowed and not here:
            continue
        snap = _hub.get(target).get_state()
        listener = _listening_on(dev["id"], user, st.room)
        # Whose music it is playing: None for its own queue.
        playing_for = None
        if target.startswith("u:") and target[2:].isdigit():
            playing_for = names.get(int(target[2:]))
        out.append({
            "id": dev["id"], "room": room_id, "name": dev["name"],
            "online": dev["id"] in online,
            "target_room": target, "playing_for": playing_for, "here": here,
            # Someone else is listening on it now: ask before taking it.
            "busy_with": listener["username"] if listener else None,
            "status": snap["status"], "current_track": snap["current_track"],
            "members": [names[u] for u in dev["members"] if u in names],
        })
    return jsonify(out)


@devices_bp.route("/api/player/speakers/<speaker_id>/play", methods=["POST"])
def api_speaker_play_here(speaker_id: str):
    """"Play here" on a speaker: the speaker becomes the output of the
    caller's player (or the jam they're in), with its queue and position, and
    starts playing. If someone else is listening on it at the moment the answer
    is 423 with their name: the app asks whether to join their jam
    (/api/jam/join) or to play anyway, `take: true`, which pauses their music."""
    user = getattr(g, "user", None)
    if not user:
        return _err("Not signed in", 401)
    data = request.get_json(silent=True) or {}
    st, err = room_for_request(data.get("room"))
    if err:
        return err
    # In a jam the host's speakers are open to the guests too, but only to
    # play the jam, and only while the host lets guests choose.
    host = _jam_host(st.room, user)
    if host and not accounts.jam_guests_can_pick(host["id"]):
        return _err(f"{host['username']} chooses where this jam plays", 403)
    if not accounts.can_use_shared_device(user, speaker_id) and not (
            host and accounts.can_use_shared_device(host, speaker_id)):
        return _err("No access to that speaker", 403)
    _cleanup_devices()
    live = _live_speaker(speaker_id)
    if not live:
        return _err("The speaker is offline", 409)
    listener = _listening_on(speaker_id, user, st.room)
    if listener and data.get("take") is not True:
        return jsonify({"error": f"{listener['username']} is listening on {live['device_name']}",
                        "busy_with": listener["username"]}), 423
    # Their own music on a speaker means they're no longer in anyone's jam.
    joined = accounts.jam_joined_host(user["id"]) if st.room == user_room(user["id"]) else None
    if joined:
        accounts.jam_remove(joined, user["id"])
        return_borrowed_speakers(joined)
        logger.info("%s left the jam of user %s: plays their own music", user["username"], joined)
    dev_id = live["device_id"]
    prev = speakers.get_target(speaker_id)
    if prev != st.room:
        old = _hub.get(prev)
        _carry_volume(old, st)
        if old.get_active_device_id() == dev_id:
            old.command("release", device_id=dev_id)
    logger.info("Speaker %s now plays %s (picked by %s)", speaker_id, st.room, user["username"])
    speakers.set_target(speaker_id, st.room)
    st.command("set_active", target_device_id=dev_id)
    snap = st.get_state()
    if snap["current_track"] and snap["status"] != "playing" and data.get("play", True):
        st.command("resume", device_id=dev_id)
    return jsonify({"ok": True, "state": st.get_state()})


@devices_bp.route("/api/jam/join", methods=["POST"])
def api_jam_join():
    """Join whoever is listening on a speaker. No invitation needed: the
    speaker is shared and their music is playing in the room. The host sees who
    joined and can remove them."""
    user = getattr(g, "user", None)
    if not user:
        return _err("Not signed in", 401)
    speaker_id = str((request.get_json(silent=True) or {}).get("speaker_id") or "")
    if not accounts.can_use_shared_device(user, speaker_id):
        return _err("No access to that speaker", 403)
    _cleanup_devices()
    host = _listening_on(speaker_id, user, user_room(user["id"]))
    if not host:
        return _err("Nobody is listening there any more", 409)
    before = accounts.jam_joined_host(user["id"])
    try:
        accounts.jam_join(user["id"], host["id"])
    except accounts.AccountError as exc:
        return _err(str(exc), 409)
    entered_jam(user["id"], before)
    logger.info("%s joined %s's jam from speaker %s", user["username"], host["username"], speaker_id)
    return jsonify(accounts.jam_state(user["id"]))


@devices_bp.route("/api/jam/hand_over", methods=["POST"])
def api_jam_hand_over():
    """The host leaves and the music stays: a guest ({"user_id"}, or the only
    one there is) becomes the host, with the queue, the place in it and the
    speaker. The guest's own queue is replaced; the old host keeps a copy,
    paused."""
    user = getattr(g, "user", None)
    if not user:
        return _err("Not signed in", 401)
    guests = accounts.jam_guest_ids(user["id"])
    if not guests:
        return _err("Nobody is in your jam", 409)
    wanted = (request.get_json(silent=True) or {}).get("user_id")
    if wanted is None and len(guests) > 1:
        return _err("Choose who gets the jam")
    to = accounts.get_user(guests[0] if wanted is None else wanted) if wanted is None or wanted in guests else None
    if not to:
        return _err("They are no longer in your jam", 409)
    _cleanup_devices()
    mine = _hub.get(user_room(user["id"]))
    dev_id = mine.get_active_device_id()
    speaker = (_devices.get(dev_id) or {}).get("shared_id")
    if not speaker or speakers.get_target(speaker) != mine.room:
        return _err("Your music isn't on a shared speaker, so it can't go on without you", 409)
    if not accounts.can_use_shared_device(to, speaker):
        return _err(f"{to['username']} has no access to {_devices[dev_id]['device_name']}", 403)
    try:
        accounts.jam_hand_over(user["id"], to["id"])
    except accounts.AccountError as exc:
        return _err(str(exc), 409)
    # In this order the speaker always has a room that plays, so it never stops.
    theirs = _hub.get(user_room(to["id"]))
    theirs.take_music(mine.copy_music(), to["id"])
    speakers.set_target(speaker, theirs.room)
    mine.command("release", device_id=dev_id)
    logger.info("%s left their jam to %s, speaker %s plays on", user["username"], to["username"], speaker)
    return jsonify(accounts.jam_state(user["id"]))


# ── Linking a new speaker (player/speakers.py) ───────────────────────────────

@devices_bp.route("/api/speakers/pair", methods=["POST"])
def api_speaker_pair_request():
    """Public: a cast client without a token asks to be linked."""
    data = request.get_json(silent=True) or {}
    return jsonify(speakers.request_pairing(data.get("name", ""))), 201


@devices_bp.route("/api/speakers/pair/<pair_id>")
def api_speaker_pair_poll(pair_id: str):
    """Public: the waiting cast client asks whether it was added yet."""
    return jsonify(speakers.poll_pairing(pair_id))


def _admin():
    user = getattr(g, "user", None)
    return user if user and user.get("is_admin") else None


@devices_bp.route("/api/speakers/pending")
def api_speakers_pending():
    if not _admin():
        return jsonify([])
    return jsonify(speakers.pending())


@devices_bp.route("/api/speakers/pending/<code>", methods=["POST"])
def api_speakers_answer(code: str):
    if not _admin():
        return _err("Admin only", 403)
    data = request.get_json(silent=True) or {}
    try:
        res = speakers.answer(code, bool(data.get("approve", True)), data.get("name"))
    except accounts.AccountError as exc:
        return _err(str(exc))
    if res is None:
        return _err("That request has expired — restart the speaker to get a new code", 404)
    return jsonify({"ok": True, "speaker": res or None})


# ── Speakers found around the house (player/found.py, player/finder.py) ──────

@devices_bp.route("/api/finder/sync", methods=["POST"])
def api_finder_sync():
    """Only for the finder, which proves itself with the shared key."""
    if not found.key_ok(request.headers.get("X-Finder-Key")):
        return _err("Invalid finder key", 401)
    data = request.get_json(silent=True) or {}
    return jsonify(found.sync(data.get("found")))


@devices_bp.route("/api/speakers/found")
def api_speakers_found():
    if not _admin():
        return _err("Admin only", 403)
    return jsonify(found.listing())


@devices_bp.route("/api/speakers/found/scan", methods=["POST"])
def api_speakers_scan():
    if not _admin():
        return _err("Admin only", 403)
    found.ask_scan()
    return jsonify(found.listing())


@devices_bp.route("/api/speakers/found/add", methods=["POST"])
def api_speakers_found_add():
    if not _admin():
        return _err("Admin only", 403)
    data = request.get_json(silent=True) or {}
    try:
        dev = found.add(str(data.get("uid") or ""), data.get("name"))
    except accounts.AccountError as exc:
        return _err(str(exc))
    if dev is None:
        return _err("That speaker isn't there any more. Search again", 404)
    return jsonify({"ok": True, "speaker": dev})
