"""HTTP/SSE surface for playback: state snapshot, live stream, commands, and
the audio file stream itself. This is the *entire* public interface a device
— a browser tab or a `player.cast_client` instance running anywhere on the
network — is allowed to use; nothing in player/state.py is reachable except
through these routes.
"""
from __future__ import annotations

import json
import logging
import queue as _queue_mod
import time as _time
from pathlib import Path

import os
import re

from flask import Blueprint, Response, g, jsonify, redirect, request, send_file, stream_with_context

import accounts
from player import speakers
from player.state import PlayerHub, PlayerState, get_beets

logger = logging.getLogger(__name__)

player_bp = Blueprint("player", __name__)

_hub: PlayerHub | None = None


def init_player_routes(hub: PlayerHub) -> None:
    global _hub
    _hub = hub


def _err(message: str, code: int = 400):
    return jsonify({"error": message}), code


def user_room(user_id: int) -> str:
    return f"u:{user_id}"


def room_for_request(requested: str | None) -> tuple[PlayerState | None, tuple | None]:
    """The PlayerState this request may act on, or (None, error response).

    A person's default is their own room. They may instead name a shared
    speaker ("d:<id>") they've been given access to — that is the "jam": a
    single queue several people drive at once. A cast client authenticates
    with its device token and only ever reaches the room it is playing: its
    own, or the one of whoever picked it (player/speakers.py)."""
    dev = getattr(g, "device", None)
    if dev:
        return _hub.get(speakers.get_target(dev["id"])), None
    user = getattr(g, "user", None)
    if not user:
        return None, _err("Not signed in", 401)
    requested = (requested or "").strip()
    if not requested or requested == "me":
        return _hub.get(user_room(user["id"])), None
    if requested.startswith("d:") and accounts.can_use_shared_device(user, requested[2:]):
        return _hub.get(requested), None
    # A jam on someone's own player — only once the invitation was accepted.
    if requested.startswith("u:") and requested[2:].isdigit():
        host_id = int(requested[2:])
        if host_id == user["id"] or accounts.jam_is_guest(user["id"], host_id):
            return _hub.get(requested), None
    return None, _err("No access to that player", 403)


_AUDIO_MIME = {
    ".flac": "audio/flac",
    ".mp3":  "audio/mpeg",
    ".mp4":  "audio/mp4",
    ".m4a":  "audio/mp4",
    ".ogg":  "audio/ogg",
    ".opus": "audio/ogg; codecs=opus",
    ".wav":  "audio/wav",
    ".aac":  "audio/aac",
    ".aiff": "audio/aiff",
    ".ape":  "audio/ape",
    ".wv":   "audio/x-wavpack",
}


@player_bp.route("/api/stream/<int(signed=True):beets_id>")
def api_stream(beets_id: int):
    """Raw file passthrough with HTTP Range support (via send_file's
    conditional=True) — the one place audio bytes actually leave the server,
    used identically by a browser's <audio> element and by mpv on a cast
    client (which fetches this URL itself, same as any other client).
    Below zero: a track still downloading (minus its download id), played
    as it comes — on a speaker as on a phone — and from the library once
    it's there."""
    if beets_id < 0:
        from downloader import live
        landed = live.landed_id(-beets_id)
        if not landed:
            return listen_while_downloading(-beets_id)
        beets_id = landed
    path = get_beets().get_path(beets_id)
    if not path:
        return _err("Not found", 404)
    song = get_beets().get_song(beets_id) or {}
    from search import country_block
    if country_block.track_blocked(song.get("artist"), song.get("albumartist")):
        return _err("Тут не слухають ру лайно", 451)       # blocked country: never played
    p = Path(path)
    if not p.exists():
        return _err("File not on disk", 404)
    mime = _AUDIO_MIME.get(p.suffix.lower(), "audio/mpeg")
    resp = send_file(str(p), mimetype=mime, conditional=True)
    # A track's bytes never change, so let clients keep them. The app-wide
    # SEND_FILE_MAX_AGE_DEFAULT=0 (web/app.py) otherwise stamps every response
    # `no-cache`, which meant re-listening to a track — or skipping back one —
    # re-downloaded the whole file over the network every single time, and
    # made client-side caching impossible. Re-tagging writes a new mtime/size,
    # which changes the ETag send_file already emits, so a genuinely edited
    # file still invalidates correctly.
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


@player_bp.route("/api/player/state")
def api_player_state():
    st, err = room_for_request(request.args.get("room"))
    if err:
        return err
    return jsonify(st.get_state())


@player_bp.route("/api/player/played")
def api_player_played():
    """{track id: unix time last heard} on this person's player — the phone's
    own radio merges it, so both pick from what hasn't been heard for longest."""
    user = _me()
    if not user:
        return _err("Sign in first", 401)
    return jsonify(_hub.get(user_room(user["id"])).played_times())


@player_bp.route("/api/player/stream")
def api_player_stream():
    """SSE endpoint for real-time player state — the single feed every
    device (browser tab or cast client) renders from."""
    st, err = room_for_request(request.args.get("room"))
    if err:
        return err
    dev = getattr(g, "device", None)
    speaker_id = dev["id"] if dev else None

    def generate():
        # A speaker's feed follows its target: picked by someone, it switches
        # to their room on the next tick, with that room's full snapshot first.
        room = st
        q = room.subscribe()
        last_sent = _time.time()
        try:
            yield ": connected\n\n"
            while True:
                if speaker_id:
                    target = speakers.get_target(speaker_id)
                    if target != room.room:
                        room.unsubscribe(q)
                        room = _hub.get(target)
                        q = room.subscribe()
                try:
                    snap = q.get(timeout=1 if speaker_id else 25)
                    # Moved to another room meanwhile: this is the old room
                    # letting go, and acting on it would cut the music.
                    if speaker_id and speakers.get_target(speaker_id) != room.room:
                        continue
                    yield f"data: {json.dumps(snap)}\n\n"
                    last_sent = _time.time()
                except _queue_mod.Empty:
                    if _time.time() - last_sent >= 25:
                        yield ": keepalive\n\n"
                        last_sent = _time.time()
        finally:
            room.unsubscribe(q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        # No "Connection" header here: it's hop-by-hop, which PEP 3333
        # forbids a WSGI app from setting. Werkzeug's dev server tolerated it,
        # but waitress rejects the response outright — which killed the SSE
        # feed (and with it every device's live state) the moment we switched.
        # Keep-alive is the server's business, not ours.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@player_bp.route("/api/player/command", methods=["POST"])
def api_player_command():
    data = request.get_json(silent=True) or {}
    cmd = data.get("cmd", "").strip()
    if not cmd:
        return _err("cmd required")
    st, err = room_for_request(data.get("room"))
    if err:
        return err
    kwargs = {k: v for k, v in data.items() if k not in ("cmd", "device_id", "room", "user_id", "by")}
    user = _me()
    if user:
        kwargs["by"] = user["username"]
        # A guest moves the sound only by picking a speaker
        # (/api/player/speakers/<id>/play), where the host's say is checked.
        if cmd in ("set_active", "claim") and st.room.startswith("u:") and st.room != user_room(user["id"]):
            return _err("Pick a speaker from the list instead", 403)
    if cmd == "radio_mode":
        # "Liked" / "mine" radio means the likes and playlists of whoever set
        # it — never a user id the client claims.
        kwargs["user_id"] = accounts.current_user_id()
    if cmd in ("pause", "resume", "toggle"):
        # "Why did the music stop?" — who asked, and from which button.
        logger.info("%s: %s by %s (via %r, device %r)", st.room, cmd,
                    user["username"] if user else "the speaker",
                    str(kwargs.pop("via", ""))[:20], str(data.get("device_id") or "")[:60])
    st.command(cmd, device_id=data.get("device_id"), **kwargs)
    return jsonify({"ok": True, "state": st.get_state()})


# ── Jam on a person's own player (accounts.jam_*) ────────────────────────────

def _me():
    user = getattr(g, "user", None)
    return user


def _return_speakers(host_id: int) -> None:
    from player.devices import return_borrowed_speakers   # devices imports this module
    return_borrowed_speakers(host_id)


@player_bp.route("/api/jam/settings", methods=["POST"])
def api_jam_settings():
    """The host's say over their jam: may guests choose the speaker."""
    user = _me()
    if not user:
        return _err("Not signed in", 401)
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("guests_can_pick"), bool):
        return _err("guests_can_pick must be true or false")
    accounts.jam_set_guests_can_pick(user["id"], data["guests_can_pick"])
    return jsonify(accounts.jam_state(user["id"]))


@player_bp.route("/api/jam")
def api_jam():
    user = _me()
    if not user:
        return _err("Not signed in", 401)
    state = accounts.jam_state(user["id"])
    # Who can be invited: everyone else, by name only.
    state["users"] = [{"id": u["id"], "username": u["username"]}
                      for u in accounts.list_users() if u["id"] != user["id"]]
    return jsonify(state)


@player_bp.route("/api/jam/invite", methods=["POST"])
def api_jam_invite():
    user = _me()
    if not user:
        return _err("Not signed in", 401)
    try:
        accounts.jam_invite(user["id"], int((request.get_json(silent=True) or {}).get("user_id", 0)))
    except (accounts.AccountError, ValueError) as exc:
        return _err(str(exc))
    return jsonify(accounts.jam_state(user["id"]))


@player_bp.route("/api/jam/respond", methods=["POST"])
def api_jam_respond():
    user = _me()
    if not user:
        return _err("Not signed in", 401)
    data = request.get_json(silent=True) or {}
    try:
        host_id = int(data.get("host_id", 0))
    except ValueError:
        return _err("host_id required")
    before = accounts.jam_joined_host(user["id"])
    try:
        if not accounts.jam_respond(user["id"], host_id, bool(data.get("accept"))):
            return _err("That invitation is no longer open", 404)
    except accounts.AccountError as exc:
        return _err(str(exc), 409)
    if data.get("accept"):
        from player.devices import entered_jam   # devices imports this module
        entered_jam(user["id"], before)
        logger.info("%s accepted the invitation to the jam of user %s", user["username"], host_id)
    return jsonify(accounts.jam_state(user["id"]))


@player_bp.route("/api/jam/leave", methods=["POST"])
def api_jam_leave():
    """A guest leaving a jam (host_id) — or the host removing a guest or
    withdrawing an invite (user_id)."""
    user = _me()
    if not user:
        return _err("Not signed in", 401)
    data = request.get_json(silent=True) or {}
    try:
        if data.get("user_id") is not None:
            accounts.jam_remove(user["id"], int(data["user_id"]))
            _return_speakers(user["id"])
        elif data.get("host_id") is not None:
            accounts.jam_remove(int(data["host_id"]), user["id"])
            _return_speakers(int(data["host_id"]))
        else:
            return _err("host_id or user_id required")
    except ValueError:
        return _err("bad id")
    return jsonify(accounts.jam_state(user["id"]))


@player_bp.route("/api/jam/end", methods=["POST"])
def api_jam_end():
    """The host closes their jam: every guest and pending invite is dropped.
    Guests' apps notice on their next heartbeat and go back to their own player."""
    user = _me()
    if not user:
        return _err("Not signed in", 401)
    accounts.jam_end(user["id"])
    _return_speakers(user["id"])
    return jsonify(accounts.jam_state(user["id"]))


_AUDIO_TYPES = {"flac": "audio/flac", "mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac",
                "ogg": "audio/ogg", "opus": "audio/ogg", "wav": "audio/wav", "aiff": "audio/aiff"}


def listen_while_downloading(download_id: int):
    """The file as it comes, for playing before it's all here. Byte ranges
    as any stream (players ask for pieces); a piece not here yet is waited
    for, as long as bytes keep coming. Content-Length is the whole file's.
    Once it's in the library, the library's file."""
    from downloader import live
    size, done = live.size_of(download_id)
    f = live.open_file(download_id) if size else None
    if f is None:
        landed = live.landed_id(download_id)
        if landed:
            return redirect(f"/api/stream/{landed}")
        return _err("Not downloading now", 404)
    live.reader(download_id, +1)
    start, end = 0, size - 1
    rng = request.headers.get("Range", "")
    m = re.match(r"bytes=(\d*)-(\d*)", rng)
    if m:
        if m.group(1):
            start = int(m.group(1))
            if m.group(2):
                end = min(int(m.group(2)), size - 1)
        elif m.group(2):                         # the last N bytes
            start = max(0, size - int(m.group(2)))
    if start >= size:
        f.close()
        live.reader(download_id, -1)
        return Response(status=416, headers={"Content-Range": f"bytes */{size}"})

    def body():
        pos, quiet = start, _time.monotonic()
        try:
            while pos <= end:
                f.seek(pos)
                chunk = f.read(min(64 * 1024, end - pos + 1))
                if chunk:
                    yield chunk
                    pos += len(chunk)
                    quiet = _time.monotonic()
                    continue
                total, all_here = live.size_of(download_id)
                if (all_here and pos >= os.fstat(f.fileno()).st_size) or _time.monotonic() - quiet > 45:
                    return                          # it stopped coming
                _time.sleep(0.25)
        finally:
            f.close()
            live.reader(download_id, -1)

    ext = Path(getattr(f, "name", "")).suffix.lower().lstrip(".")
    resp = Response(body(), status=206 if m else 200,
                    mimetype=_AUDIO_TYPES.get(ext, "application/octet-stream"), direct_passthrough=True)
    resp.headers["Accept-Ranges"] = "bytes"
    resp.headers["Content-Length"] = str(end - start + 1)
    if m:
        resp.headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    resp.headers["Cache-Control"] = "no-store"
    return resp
