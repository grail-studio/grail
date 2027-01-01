"""PlayerState — the single source of truth for playback: queue, current
track, status, position, volume/mute, radio mode, and which device is
currently producing audio. Every device (browser tab or a cast client) is a
thin renderer of this state — it sends commands via POST /api/player/command
and re-renders whenever the SSE stream (/api/player/stream) broadcasts a new
snapshot. No client keeps its own queue and hopes it stays in sync, and
nothing here is aware of any specific device (no Pi-specific branches) —
every device, including one running on the same machine as the server,
talks to this exclusively through the HTTP/SSE surface in player/routes.py.
"""
from __future__ import annotations

import json
import random
import logging
from collections import deque
import queue as _queue_mod
import threading
import time as _time

from beets_library import BeetsLibrary
from database import RADIO_SOURCES, kv_get, kv_set, radio_track_ids

logger = logging.getLogger(__name__)

_RADIO_REFILL = 5   # keep at least this many radio-tagged tracks queued ahead
_RADIO_LIKE_BOOST = 12.0   # a track as like the last chosen one as can be: 13× the weight
_RADIO_ARTIST_WINDOW = 12  # radio: how many recent tracks an artist must not appear in
_MAX_HISTORY  = 20  # played tracks kept behind the playhead (for `prev`), older ones trimmed
_RADIO_NEW_DAYS = 14         # tracks added this recently…
_RADIO_NEW_BOOST = 3.0       # …are this many times more likely to come up
_PLAYED_KEEP = 20000      # last-played times remembered (more than any realistic library)

_beets_library: BeetsLibrary | None = None


def coming_song(download_id: int) -> dict | None:
    """A track still downloading, as a queue holds it: id is minus the
    download's (the apps do the same). Once in the library it is the
    library's track. None if it's neither."""
    from downloader import live
    bid = live.landed_id(download_id)
    if bid:
        song = get_beets().get_song(bid)
        if song:
            return song
    from database import get_download
    row = get_download(download_id)
    if not row or row["status"] not in ("queued", "downloading"):
        return None
    row = dict(row)
    return {"id": -int(download_id), "title": row.get("title") or row.get("wanted_title") or "",
            "artist": row.get("artist") or row.get("wanted_artist") or "",
            "album": row.get("album") or "", "duration": row.get("duration_seconds") or 0,
            "format": (row.get("format") or "").upper(), "coming": True}


def get_beets() -> BeetsLibrary:
    """Shared lazy singleton — also used by player/routes.py for the audio
    stream endpoint, so there's one BeetsLibrary instance for the whole
    player package rather than each module opening its own."""
    global _beets_library
    if _beets_library is None:
        _beets_library = BeetsLibrary()
    return _beets_library


class PlayerState:
    def __init__(self, room: str = "default"):
        # One PlayerState per room — "u:<user_id>" for a person's own player,
        # "d:<device_id>" for a shared speaker everyone with access drives
        # together. See PlayerHub below.
        self.room = room
        self._kv_key = f"player_state:{room}"
        self._lock = threading.Lock()
        self._queue: list[dict] = []          # full track dicts, each tagged _qsrc
        self._current_idx: int = -1
        self._status: str = "stopped"         # playing / paused / stopped
        self._position: float = 0.0
        self._position_ts: float = 0.0        # wall-clock when position was recorded
        self._volume: float = 1.0
        self._muted: bool = False
        self._radio_mode: bool = False
        # Shuffle on: the ids of what was queued ahead, in the order before
        # (to put it back when shuffle goes off); None when off.
        self._shuffle_order: list | None = None
        # What the radio draws from (database.RADIO_SOURCES) and whose likes /
        # playlists that means — the person who last set it (in a shared
        # speaker room that's whoever picked the mode).
        self._radio_source: str = "library"
        self._radio_user: int | None = None
        self._active_device_id: str | None = None
        # Bumped whenever someone OTHER than the playing device scrubs. The
        # renderer (a browser tab or the Pi) uses it to tell "a person moved
        # the slider" from the routine position echoes it must ignore.
        self._seek_seq: int = 0
        # When each track last became the current one: {track id (str): unix time}.
        # The radio uses it to play what hasn't been heard for longest, instead of
        # drawing at random every time (which repeated some tracks while others
        # never came up). Persisted with the rest of the state.
        self._played: dict[str, float] = {}
        # Radio rounds: when the current round started, per source
        # ("library", "liked:<uid>", "mine:<uid>") — see _maybe_radio_fill.
        self._radio_cycles: dict[str, float] = {}
        self._last_marked_id = None
        # The track sounding now, for the statistics (listens.py): how far it
        # got, when it began, from where it came.
        self._heard: dict | None = None
        # The track someone started by hand (play, a tap in the queue): its
        # play is "picked"; what follows it by itself is "auto".
        self._picked_id = None
        # Protocol v2 (docs/player-protocol.md). `rev` grows with every change
        # and keeps growing across restarts (it starts from the wall clock in
        # ms), so a client can drop a snapshot older than one it already has.
        self._rev: int = int(_time.time() * 1000)
        # Ids of recently applied commands: a retried command runs once.
        self._seen_cmd_ids: deque[str] = deque(maxlen=100)
        self._clients: list[_queue_mod.Queue] = []
        self._save_timer: threading.Timer | None = None
        self._last_saved_at: float = 0.0
        self._load_snapshot()

    # ── Persistence (survives container restarts) ──────────────────────────

    def _load_snapshot(self) -> None:
        raw = kv_get(self._kv_key)
        if not raw:
            return
        try:
            snap = json.loads(raw)
        except Exception:
            logger.warning("Failed to parse persisted player state", exc_info=True)
            return
        self._queue = snap.get("queue", [])
        self._current_idx = snap.get("current_idx", -1)
        # Nobody is actually producing sound right after a restart.
        self._status = "paused" if snap.get("status") == "playing" else snap.get("status", "stopped")
        self._position = snap.get("position", 0.0)
        self._position_ts = _time.time()
        self._volume = snap.get("volume", 1.0)
        self._muted = snap.get("muted", False)
        self._radio_mode = snap.get("radio_mode", False)
        order = snap.get("shuffle_order")
        self._shuffle_order = order if isinstance(order, list) else None
        src = snap.get("radio_source")
        self._radio_source = src if src in RADIO_SOURCES else "library"
        self._radio_user = snap.get("radio_user")
        self._active_device_id = snap.get("active_device_id")
        played = snap.get("played")
        self._played = played if isinstance(played, dict) else {}
        cycles = snap.get("radio_cycles")
        self._radio_cycles = cycles if isinstance(cycles, dict) else {}
        rev = snap.get("rev")
        if isinstance(rev, int) and rev >= self._rev:
            self._rev = rev + 1

    def _save_snapshot_debounced(self) -> None:
        # Plain debounce (cancel+reset on every call) has no ceiling —
        # continuous activity (rapid track changes, queue edits) means the
        # timer never actually fires, so the on-disk snapshot can silently
        # lag arbitrarily far behind. Confirmed in practice: a container
        # restart during an active session reloaded a queue that was
        # several minutes stale. Force a save at least every 10s even if
        # activity never stops.
        if self._save_timer:
            self._save_timer.cancel()
        if _time.time() - self._last_saved_at >= 10.0:
            self._save_snapshot()
            return
        self._save_timer = threading.Timer(3.0, self._save_snapshot)
        self._save_timer.daemon = True
        self._save_timer.start()

    def _save_snapshot(self) -> None:
        self._last_saved_at = _time.time()
        try:
            kv_set(self._kv_key, json.dumps({
                "queue": self._queue,
                "current_idx": self._current_idx,
                "status": self._status,
                "position": self._position,
                "volume": self._volume,
                "muted": self._muted,
                "radio_mode": self._radio_mode,
                "radio_source": self._radio_source,
                "radio_user": self._radio_user,
                "shuffle_order": self._shuffle_order,
                "active_device_id": self._active_device_id,
                "played": self._played,
                "radio_cycles": self._radio_cycles,
                "rev": self._rev,
            }))
        except Exception:
            logger.warning("Failed to persist player state", exc_info=True)

    # ── Snapshot / broadcast ─────────────────────────────────────────────────

    def _snapshot(self) -> dict:
        pos = self._position
        if self._status == "playing":
            pos = pos + (_time.time() - self._position_ts)
        current = self._queue[self._current_idx] if 0 <= self._current_idx < len(self._queue) else None
        # Never report a position past the end of the track. Clients seek to
        # this value when they take over playback, and an out-of-range seek
        # ends the track immediately instead of playing it.
        duration = (current or {}).get("duration") or 0
        if duration and pos > duration:
            pos = duration
        if current and self._heard and self._heard["id"] == current.get("id"):
            self._heard["max"] = max(self._heard["max"], pos)
        return {
            "queue": self._queue,
            "current_idx": self._current_idx,
            "current_track": current,
            "status": self._status,
            "position": round(pos, 1),
            "volume": self._volume,
            "muted": self._muted,
            "radio_mode": self._radio_mode,
            "radio_source": self._radio_source,
            "shuffle": self._shuffle_order is not None,
            "active_device_id": self._active_device_id,
            "seek_seq": self._seek_seq,
            "rev": self._rev,
            "room": self.room,
        }

    def _broadcast(self):
        # A device whose SSE connection stalls even briefly (tab backgrounded,
        # brief network hiccup) can fall behind during a burst of rapid
        # commands. Only the latest state ever matters here (each snapshot is
        # a full state, not a delta), so on Full we drop the oldest pending
        # snapshot and keep the client instead of dropping the client —
        # a client that fell behind must still catch up, not go permanently
        # silent for the rest of the session.
        self._rev += 1
        snap = self._snapshot()
        dead = []
        for q in self._clients:
            while True:
                try:
                    q.put_nowait(snap)
                    break
                except _queue_mod.Full:
                    try:
                        q.get_nowait()
                    except _queue_mod.Empty:
                        pass
                except Exception:
                    dead.append(q)
                    break
        for q in dead:
            self._clients.remove(q)

    def subscribe(self) -> _queue_mod.Queue:
        q: _queue_mod.Queue = _queue_mod.Queue(maxsize=32)
        with self._lock:
            self._clients.append(q)
            q.put_nowait(self._snapshot())
        return q

    def unsubscribe(self, q: _queue_mod.Queue):
        with self._lock:
            try:
                self._clients.remove(q)
            except ValueError:
                pass

    def get_state(self) -> dict:
        with self._lock:
            return self._snapshot()

    def get_active_device_id(self) -> str | None:
        with self._lock:
            return self._active_device_id

    def release_active_device(self, expected_id: str) -> None:
        """Compare-and-clear: only releases if `expected_id` is still the
        active device (guards against a race where a different device
        already claimed active status by the time this fires). Used when a
        device's presence entry expires without it ever explicitly handing
        off — otherwise nothing else could ever auto-become active again."""
        with self._lock:
            if self._active_device_id == expected_id:
                self._active_device_id = None
                # Also stop the clock. Leaving status="playing" with nobody
                # producing audio made _snapshot() keep interpolating position
                # from wall-clock forever — a device that dropped out during a
                # 4-minute track left the shared position at 54 minutes, and
                # the next device to become active then seeked there, past the
                # end of the track, so playback ended instantly and looked
                # like "this track won't play".
                if self._status == "playing":
                    # The speaker reports its position every ~8 s. It vanished
                    # somewhere after its last report, not at the moment the
                    # presence entry timed out (up to 35 s later) — counting all
                    # of that would make "Play" resume noticeably AHEAD of where
                    # the music really stopped.
                    self._position += min(_time.time() - self._position_ts, 8.0)
                    self._status = "paused"
                self._broadcast()
        self._save_snapshot_debounced()

    def copy_music(self) -> dict:
        """What is playing and how, for another room to go on with (take_music)."""
        with self._lock:
            return {"queue": [dict(t) for t in self._queue], "current_idx": self._current_idx,
                    "status": self._status, "position": self._snapshot()["position"],
                    "volume": self._volume, "muted": self._muted,
                    "radio_mode": self._radio_mode, "radio_source": self._radio_source,
                    "active_device_id": self._active_device_id}

    def take_music(self, music: dict, user_id: int) -> None:
        """Go on with another room's music, at the same place and on the same
        speaker. The radio now draws from `user_id`'s likes and playlists."""
        with self._lock:
            self._queue = music["queue"]
            self._current_idx = music["current_idx"]
            self._status = music["status"]
            self._position = music["position"]
            self._position_ts = _time.time()
            self._volume = music["volume"]
            self._muted = music["muted"]
            self._radio_mode = music["radio_mode"]
            self._radio_source = music["radio_source"]
            self._radio_user = user_id
            self._active_device_id = music["active_device_id"]
            self._mark_current_played()
            self._broadcast()
        self._save_snapshot_debounced()

    # ── Commands ─────────────────────────────────────────────────────────────

    def _current_id(self):
        cur = self._queue[self._current_idx] if 0 <= self._current_idx < len(self._queue) else None
        return cur.get("id") if cur else None

    def _is_stale(self, cmd: str, device_id: str | None, kwargs: dict) -> bool:
        """V2: commands that only make sense for a given moment. A retried
        command (same cmd_id), a `track_ended`/`next` about a track that is no
        longer current, or a `track_ended` from a device that isn't the
        speaker would otherwise skip one track too many."""
        cmd_id = kwargs.get("cmd_id")
        if cmd_id:
            if cmd_id in self._seen_cmd_ids:
                return True
            self._seen_cmd_ids.append(cmd_id)
        if cmd in ("track_ended", "next") and kwargs.get("track_id") is not None:
            if str(kwargs["track_id"]) != str(self._current_id()):
                return True
        if cmd == "track_ended" and device_id and self._active_device_id \
                and device_id != self._active_device_id:
            return True
        return False

    def command(self, cmd: str, device_id: str | None = None, **kwargs) -> None:
        before = self._active_device_id
        self._command(cmd, device_id, **kwargs)
        after = self._active_device_id
        if before != after:
            # Who takes the sound, and from whom: the one thing the clients'
            # own playback logs can't tell.
            logger.info("%s: speaker %s → %s (%s from %s)", self.room, before, after, cmd, device_id)

    def _command(self, cmd: str, device_id: str | None = None, **kwargs) -> None:
        with self._lock:
            if self._is_stale(cmd, device_id, kwargs):
                return
            # Who asked, as the server knows them (player/routes.py): shown
            # beside the track, so a jam can see who added what.
            by = kwargs.get("by")
            if cmd == "play":
                self._cmd_play(self._signed(kwargs.get("track"), by), float(kwargs.get("position", 0.0)), device_id)
            elif cmd == "pause":
                if self._status == "playing":
                    self._position += _time.time() - self._position_ts
                self._status = "paused"
            elif cmd == "resume":
                # Idempotent: a second "resume" (the page and the browser both
                # reporting the same start) must not reset the clock and drop
                # the time played since the first one.
                if self._queue:
                    if self._status != "playing":
                        self._status = "playing"
                        self._position_ts = _time.time()
                    if device_id and not self._active_device_id:
                        self._active_device_id = device_id
            elif cmd == "toggle":
                if self._status == "playing":
                    self._position += _time.time() - self._position_ts
                    self._status = "paused"
                elif self._queue:
                    self._status = "playing"
                    self._position_ts = _time.time()
                    if device_id and not self._active_device_id:
                        self._active_device_id = device_id
            elif cmd == "seek":
                self._position = float(kwargs.get("position", 0))
                self._position_ts = _time.time()
                # The playing device itself seeks locally and reports back via
                # heartbeats; only a seek from elsewhere needs to reach it.
                if device_id != self._active_device_id:
                    self._seek_seq += 1
            elif cmd == "next":
                self._advance()
            elif cmd == "track_ended":
                self._advance()
            elif cmd == "prev":
                if self._current_idx > 0:
                    self._current_idx -= 1
                    self._position = 0.0
                    self._position_ts = _time.time()
            elif cmd == "enqueue":
                tracks = kwargs.get("tracks") or self._songs(kwargs.get("track_ids"))
                self._cmd_enqueue([self._signed(t, by) for t in tracks], kwargs.get("qsrc", "user"))
            elif cmd == "play_next" and kwargs.get("track_ids"):
                # A whole list (a guest's Play on a playlist): in its order,
                # right behind the track playing.
                for track in reversed(self._songs(kwargs["track_ids"][:500])):
                    self._cmd_play_next(self._signed(track, by))
            elif cmd == "play_next":
                track = kwargs.get("track")
                if not track and kwargs.get("track_id") is not None:
                    track = next(iter(self._songs([kwargs["track_id"]])), None)
                self._cmd_play_next(self._signed(track, by))
            elif cmd == "load":
                self._cmd_load(kwargs.get("track_ids") or [], kwargs.get("index", 0),
                               float(kwargs.get("position", 0.0)), bool(kwargs.get("play", False)),
                               keep_queued=bool(kwargs.get("keep_queued")))
            elif cmd == "jump":
                idx = self._find(kwargs.get("idx"), kwargs.get("track_id"))
                if idx is None:
                    return
                self._current_idx = idx
                self._picked_id = self._queue[idx].get("id")
                self._position = 0.0
                self._position_ts = _time.time()
                self._status = "playing"
            elif cmd == "promote":
                self._cmd_promote(kwargs.get("track_id"), by)
            elif cmd == "remove":
                self._cmd_remove(self._find(kwargs.get("idx"), kwargs.get("track_id")))
            elif cmd == "reorder":
                # With the id: in a jam someone may have moved the queue since.
                self._cmd_reorder(self._find(kwargs.get("from_idx"), kwargs.get("track_id")), kwargs.get("to_idx"))
            elif cmd == "clear":
                keep = self._queue[self._current_idx] if 0 <= self._current_idx < len(self._queue) else None
                # With the radio on, what it lined up stays: Clear takes
                # what the person queued (and the album going on), and the
                # radio goes on as it was.
                radio = ([t for t in self._queue[self._current_idx + 1:] if t.get("_qsrc") == "radio"]
                         if self._radio_mode and keep else [])
                self._queue = ([keep] + radio) if keep else []
                self._current_idx = 0 if keep else -1
                self._shuffle_order = None
            elif cmd == "volume":
                self._volume = max(0.0, min(1.0, float(kwargs.get("level", self._volume))))
            elif cmd == "mute":
                self._muted = bool(kwargs.get("muted", not self._muted))
            elif cmd == "radio_mode":
                self._cmd_radio_mode(
                    bool(kwargs.get("enabled", False)),
                    source=kwargs.get("source"),
                    user_id=kwargs.get("user_id"),
                )
            elif cmd == "shuffle":
                self._cmd_shuffle(kwargs.get("on"))
            elif cmd == "set_active":
                self._active_device_id = kwargs.get("target_device_id") or None
            elif cmd == "claim":
                # V3: "the sound is with me now" — explicit, no guessing.
                if not device_id:
                    return
                if kwargs.get("position") is not None:
                    self._position = float(kwargs["position"])
                    self._position_ts = _time.time()
                self._active_device_id = device_id
            elif cmd == "release":
                # V3: the speaker is going away (app to background, tab
                # closing): stop the clock exactly where it was. Only the
                # speaker itself can release (compare-and-clear, like R6).
                if not device_id or device_id != self._active_device_id:
                    return
                if kwargs.get("position") is not None:
                    self._position = float(kwargs["position"])
                elif self._status == "playing":
                    self._position += _time.time() - self._position_ts
                self._position_ts = _time.time()
                if self._status == "playing":
                    self._status = "paused"
                self._active_device_id = None
            else:
                return
            self._mark_current_played()
            self._trim_history()
            self._broadcast()
        self._save_snapshot_debounced()

    @staticmethod
    def _signed(track: dict | None, by: str | None) -> dict | None:
        """The track with who added it; never a name the client claims."""
        if not isinstance(track, dict):
            return None
        out = {k: v for k, v in track.items() if k != "_added_by"}
        if by:
            out["_added_by"] = by
        return out

    def _find(self, idx, track_id=None) -> int | None:
        """Where in the queue a command points. With several people editing at
        once the place someone tapped may hold another track by now, so the
        track's id wins: its copy nearest to that place, or None once it's
        gone. Clients that send only the place still work."""
        ok = isinstance(idx, int) and 0 <= idx < len(self._queue)
        if track_id is None:
            return idx if ok else None
        want = str(track_id)
        if ok and str(self._queue[idx].get("id")) == want:
            return idx
        near = idx if isinstance(idx, int) else self._current_idx
        hits = [i for i, t in enumerate(self._queue) if str(t.get("id")) == want]
        return min(hits, key=lambda i: abs(i - near)) if hits else None

    @staticmethod
    def _banned(track: dict | None) -> bool:
        """By an artist from a blocked country (search/country_block.py):
        never played, even if it got into the library."""
        if not isinstance(track, dict):
            return False
        from search import country_block
        return country_block.track_blocked(track.get("artist"), track.get("albumartist"))

    @staticmethod
    def _songs(ids) -> list[dict]:
        """Library tracks by id, in order, skipping ones gone from the library.
        Lets a client (the iOS app) send ids instead of whole track objects."""
        out = []
        if not isinstance(ids, list):
            return out
        beets = get_beets()
        for i in ids:
            try:
                i = int(i)
                song = coming_song(-i) if i < 0 else beets.get_song(i)
            except (TypeError, ValueError):
                continue
            if song and not PlayerState._banned(song):
                out.append(song)
        return out

    def _cmd_load(self, ids: list, index, position: float, play: bool, keep_queued: bool = False) -> None:
        """Replace the queue (a phone handing its queue to a speaker): the
        track at `index` of `ids` becomes current, at `position`.
        `keep_queued`: a playlist or album started by tapping a track - what
        the person queued by hand (Play next, Add to queue) and hasn't heard
        yet stays first, right after the new track."""
        queued = [t for t in self._queue[self._current_idx + 1:] if t.get("_qsrc") == "user"] if keep_queued else []
        try:
            want = int(ids[int(index)])
        except (TypeError, ValueError, IndexError):
            want = None
        songs = self._songs(ids)
        if not songs:
            return
        self._queue = [{**t, "_qsrc": "context"} for t in songs]
        self._shuffle_order = None
        self._current_idx = next((i for i, t in enumerate(songs) if t.get("id") == want), 0)
        self._picked_id = self._queue[self._current_idx].get("id")
        if queued:
            here = self._queue[self._current_idx].get("id")
            queued = [t for t in queued if t.get("id") != here]
            self._queue[self._current_idx + 1:self._current_idx + 1] = queued
        self._position = max(0.0, position)
        self._position_ts = _time.time()
        self._status = "playing" if play else "paused"
        self._maybe_radio_fill()

    def _cmd_play(self, track: dict | None, position: float, device_id: str | None) -> None:
        if not track or not track.get("id") or self._banned(track):
            return
        track_id = track["id"]
        tagged = {**track, "_qsrc": track.get("_qsrc") or "context"}

        # Explicitly playing a track always swaps it into the *current*
        # slot in place — never jumps the play-head forward to wherever it
        # might already sit in the queue. Jumping used to silently treat
        # everything in between as "already passed" and drop it from view
        # (confirmed: clicking a track that happened to already be queued
        # 2 slots ahead made the tracks in between vanish from the queue
        # entirely). If this track is already queued elsewhere, drop that
        # other occurrence first (avoid a literal duplicate) — everything
        # else keeps its exact position.
        existing_idx = next((i for i, t in enumerate(self._queue) if t.get("id") == track_id), None)
        # Playing something already lined up: still whoever added it.
        if existing_idx is not None and self._queue[existing_idx].get("_added_by"):
            tagged["_added_by"] = self._queue[existing_idx]["_added_by"]
        if existing_idx is not None and existing_idx != self._current_idx:
            self._queue.pop(existing_idx)
            if existing_idx < self._current_idx:
                self._current_idx -= 1

        if 0 <= self._current_idx < len(self._queue):
            self._queue[self._current_idx] = tagged
        else:
            self._queue.append(tagged)
            self._current_idx = len(self._queue) - 1

        self._picked_id = track_id
        self._status = "playing"
        self._position = position
        self._position_ts = _time.time()
        # Only claim the active device if nobody currently owns playback —
        # picking a track from a different (passive) device must NOT hijack
        # output away from whichever device is already playing. Deliberate
        # handover is a separate, explicit action (the "Play here" button →
        # the `set_active` command).
        if device_id and not self._active_device_id:
            self._active_device_id = device_id

    def _trim_history(self) -> None:
        """Cap already-played tracks kept behind the playhead. Left
        unbounded, a long-running radio session accumulates every played
        track forever (confirmed: a multi-day session reached 100+ entries),
        which made re-queuing a track that already played earlier match
        against that ancient history instead of being treated as new — see
        _cmd_enqueue's ahead-only existing_ids scoping below."""
        excess = self._current_idx - _MAX_HISTORY
        if excess > 0:
            del self._queue[:excess]
            self._current_idx -= excess

    def _cmd_enqueue(self, tracks: list[dict], qsrc: str = "user") -> None:
        # Only the current track + upcoming ones count as "already queued" —
        # matching against played history blocked re-adding anything that
        # had played earlier in the session (see _trim_history).
        existing_ids = {t.get("id") for t in self._queue[max(self._current_idx, 0):]}
        for track in tracks:
            if not track or not track.get("id") or track["id"] in existing_ids or self._banned(track):
                continue
            tagged = {**track, "_qsrc": qsrc}
            if qsrc == "user":
                # Insert right after the last contiguous 'user' track (ahead of
                # context/radio) instead of at the end.
                insert_at = self._current_idx + 1
                while insert_at < len(self._queue) and self._queue[insert_at].get("_qsrc") == "user":
                    insert_at += 1
                self._queue.insert(insert_at, tagged)
            else:
                self._queue.append(tagged)
            existing_ids.add(track["id"])

    def _cmd_play_next(self, track: dict | None) -> None:
        """Put a track right behind the one playing, without touching anything
        else in the queue — the playhead, the tracks already lined up and the
        radio filler all keep their order. A copy already waiting further down
        is moved up rather than duplicated; asking for the track that is
        playing right now is a no-op."""
        if not track or not track.get("id") or self._banned(track):
            return
        tid = track["id"]
        current = self._queue[self._current_idx] if 0 <= self._current_idx < len(self._queue) else None
        if current and current.get("id") == tid:
            return
        start = self._current_idx + 1
        self._queue = self._queue[:start] + [t for t in self._queue[start:] if t.get("id") != tid]
        self._queue.insert(start, {**track, "_qsrc": "user"})

    def _cmd_promote(self, track_id: int | None, by: str | None = None) -> None:
        """Move a track that's already queued as radio/context filler to
        right after the current track and mark it user-picked. Explicitly
        queuing something that happens to already be scheduled somewhere in
        the auto-filled tail isn't a duplicate from the user's point of
        view — they want it next, not wherever it landed."""
        if track_id is None:
            return
        # Look only ahead of the current track: the same id can also sit in
        # the already-played part (the radio may bring a track back).
        idx = next((i for i in range(self._current_idx + 1, len(self._queue))
                    if self._queue[i].get("id") == track_id), None)
        if idx is None:
            return
        track = {**self._queue.pop(idx), "_qsrc": "user"}
        if by:
            track["_added_by"] = by
        insert_at = self._current_idx + 1
        while insert_at < len(self._queue) and self._queue[insert_at].get("_qsrc") == "user":
            insert_at += 1
        self._queue.insert(insert_at, track)

    def _cmd_remove(self, idx: int | None) -> None:
        if idx is None or not (0 <= idx < len(self._queue)):
            return
        was_current = idx == self._current_idx
        self._queue.pop(idx)
        if idx < self._current_idx:
            self._current_idx -= 1
        elif was_current:
            if self._current_idx >= len(self._queue):
                self._current_idx = len(self._queue) - 1
            if self._current_idx >= 0:
                self._position = 0.0
                self._position_ts = _time.time()
            else:
                self._status = "stopped"
        self._maybe_radio_fill()

    def _cmd_shuffle(self, on: bool | None = None) -> None:
        """Shuffle on/off (a toggle without `on`) for what's queued ahead:
        the playlist or album and what was added to the queue, never the
        radio's picks (they stay last). Off puts it back in the order before;
        anything added since goes after."""
        import random
        if on is None:
            on = self._shuffle_order is None
        before = self._queue[:self._current_idx + 1]
        after_all = self._queue[self._current_idx + 1:]
        mine = [t for t in after_all if t.get("_qsrc") != "radio"]
        radio = [t for t in after_all if t.get("_qsrc") == "radio"]
        if on:
            if self._shuffle_order is None:
                self._shuffle_order = [t.get("id") for t in mine]
            random.shuffle(mine)
        elif self._shuffle_order is not None:
            rank = {tid: i for i, tid in enumerate(self._shuffle_order)}
            mine.sort(key=lambda t: rank.get(t.get("id"), len(rank)))
            self._shuffle_order = None
        self._queue = before + mine + radio

    def _cmd_reorder(self, from_idx: int | None, to_idx: int | None) -> None:
        if from_idx is None or to_idx is None:
            return
        if not (0 <= from_idx < len(self._queue) and 0 <= to_idx < len(self._queue)) or from_idx == to_idx:
            return
        item = self._queue.pop(from_idx)
        self._queue.insert(to_idx, item)
        if self._current_idx == from_idx:
            self._current_idx = to_idx
        elif from_idx < self._current_idx <= to_idx:
            self._current_idx -= 1
        elif to_idx <= self._current_idx < from_idx:
            self._current_idx += 1

    def _drop_upcoming_radio(self) -> None:
        """Drop queued-but-unplayed radio picks — leave the current track and
        anything already played untouched."""
        self._queue = [
            t for i, t in enumerate(self._queue)
            if i <= self._current_idx or t.get("_qsrc") != "radio"
        ]

    def _cmd_radio_mode(self, enabled: bool, source: str | None = None, user_id: int | None = None) -> None:
        changed = False
        if source in RADIO_SOURCES and source != self._radio_source:
            self._radio_source = source
            changed = True
        if user_id is not None and user_id != self._radio_user:
            self._radio_user = user_id
            changed = True
        self._radio_mode = enabled
        if enabled:
            # A different source: what's lined up came from the old one.
            if changed:
                self._drop_upcoming_radio()
            self._maybe_radio_fill()
        else:
            self._drop_upcoming_radio()

    def _advance(self) -> None:
        if self._current_idx + 1 < len(self._queue):
            self._current_idx += 1
            self._position = 0.0
            self._position_ts = _time.time()
        else:
            self._status = "stopped"
        self._maybe_radio_fill()

    def note_played(self, track_id: int, at: float) -> None:
        """A listen that happened elsewhere (the phone, offline): the radio
        should know the track was heard then. An older report never moves
        a newer time back."""
        with self._lock:
            key = str(track_id)
            if at > self._played.get(key, 0.0):
                self._played[key] = at
        self._save_snapshot_debounced()

    def played_times(self) -> dict[str, float]:
        """{track id (str): unix time it last became current} — a copy."""
        with self._lock:
            return dict(self._played)

    def _mark_current_played(self) -> None:
        """Note the time a track becomes the current one — whether the radio
        chose it, it came from the queue, or you picked it yourself."""
        cur = self._queue[self._current_idx] if 0 <= self._current_idx < len(self._queue) else None
        cid = cur.get("id") if cur else None
        if cid is None or cid == self._last_marked_id:
            return
        self._last_marked_id = cid
        self._keep_listen()
        how = "picked" if cid == self._picked_id else \
            {"radio": "radio", "user": "queued"}.get(cur.get("_qsrc") or "", "auto")
        self._picked_id = None if how == "picked" else self._picked_id
        self._heard = {"id": cid, "max": 0.0, "at": _time.time(), "len": cur.get("duration") or None,
                       "src": how, "device": self._active_device_id}
        self._played[str(cid)] = _time.time()
        if len(self._played) > _PLAYED_KEEP:
            for k, _ in sorted(self._played.items(), key=lambda kv: kv[1])[:len(self._played) - _PLAYED_KEEP]:
                del self._played[k]

    def _keep_listen(self) -> None:
        """The track that sounded before: into the statistics, unless a phone
        played it (the phone's own journal sends that one)."""
        h, self._heard = self._heard, None
        if not h or not self.room.startswith("u:"):
            return
        # Only what a browser or a speaker played: with no device playing the
        # room is a phone's mirror, and phones send their own.
        try:
            from player import devices
            dev = devices._devices.get(h["device"] or "")
        except Exception:
            dev = None
        if not dev or (dev.get("info") or {}).get("kind") in ("phone", "tablet"):
            return
        device = "speaker" if dev.get("is_cast_client") else "web"
        if h["max"] < 3:
            return          # gone by before it began
        user = int(self.room[2:]) if self.room[2:].isdigit() else None
        src = h["src"]

        tid = h["id"]
        if isinstance(tid, int) and tid < 0:
            from downloader import live
            tid = live.landed_id(-tid)
            if not tid:
                return      # not in the library (yet): nothing to count it for

        def write():
            try:
                import listens
                listens.record_with_jam(user, tid, h["at"], h["max"], track_seconds=h["len"], source=src,
                                        device=device)
            except Exception:
                logger.warning("Listen not kept", exc_info=True)
        threading.Thread(target=write, daemon=True).start()

    @staticmethod
    def _artist_key(track: dict) -> str:
        return (track.get("albumartist") or track.get("artist") or "").strip().lower()

    def _radio_cycle_key(self) -> str:
        if self._radio_source == "library":
            return "library"
        return f"{self._radio_source}:{self._radio_user}"

    def _radio_likeness(self, beets) -> dict[int, float]:
        """Closeness to the last track someone chose (not a radio pick):
        the radio goes on in its spirit. Empty when there's nothing to go by."""
        seed = next((t for t in reversed(self._queue) if t.get("_qsrc") != "radio" and t.get("id")), None)
        if seed is None and 0 <= self._current_idx < len(self._queue):
            seed = self._queue[self._current_idx]
        if not seed:
            return {}
        try:
            import library_similar
            import sound
            return library_similar.likeness(seed["id"], beets.get_similarity_index(), sound.profiles())
        except Exception:
            logger.warning("Radio likeness failed", exc_info=True)
            return {}

    def _maybe_radio_fill(self) -> None:
        if not self._radio_mode:
            return
        # Shuffle-bag, not a dice roll. Every track of the source plays once,
        # in random order, before any of them comes back; when the whole set
        # has been heard a new round starts with a fresh shuffle.
        #
        # What "already heard this round" means needs no list of its own: the
        # last time each track played is already kept (self._played), so a
        # round is just the moment it started — one number per source
        # (self._radio_cycles). Heard this round = played after that moment.
        # Newly downloaded / liked tracks simply join the current round, and
        # nothing has to be rebuilt when the library or a playlist changes.
        try:
            index = get_beets().get_track_index()
        except Exception:
            logger.warning("Radio fill failed", exc_info=True)
            return
        try:
            allowed = radio_track_ids(self._radio_user, self._radio_source)
        except Exception:
            logger.warning("Radio source lookup failed", exc_info=True)
            allowed = None
        if allowed is not None:
            index = [p for p in index if p[0] in allowed]
        try:
            from search import country_block
            import artist_blocks
            rows = get_beets().get_similarity_index()
            banned = country_block.blocked_ids(rows) | artist_blocks.hidden_ids(self._radio_user, rows)
            index = [p for p in index if p[0] not in banned]
        except Exception:
            logger.warning("Radio: country check failed", exc_info=True)
        if not index:
            return

        # How far ahead to line up picks. A small source (a dozen likes) gets a
        # shorter lookahead, so each pick is drawn from what's actually left
        # this round instead of the whole set being queued at once.
        lookahead = min(_RADIO_REFILL, max(1, len(index) // 2))
        ahead = self._queue[self._current_idx + 1:]
        missing = lookahead - sum(1 for t in ahead if t.get("_qsrc") == "radio")
        if missing <= 0:
            return

        played = self._played
        key = self._radio_cycle_key()
        # No round recorded yet (first use, or state from before rounds
        # existed): start at 0, so everything ever played counts as heard and
        # the never-played tracks come first.
        cycle_start = self._radio_cycles.get(key, 0.0)
        # Playing now or already lined up — never picked twice.
        upcoming = {t.get("id") for t in self._queue[max(self._current_idx, 0):]}

        window = self._queue[max(0, self._current_idx + 1 - _RADIO_ARTIST_WINDOW):]
        recent_artists = {self._artist_key(t) for t in window if self._artist_key(t)}
        now = _time.time()
        beets = get_beets()
        added = 0
        new_round = False
        like = self._radio_likeness(beets)

        while added < missing:
            # Strictly after: the track that closed the last round was marked
            # at (or a hair before) the moment the new round began.
            unheard = [p for p in index if played.get(str(p[0]), 0.0) <= cycle_start]
            left = [p for p in unheard if p[0] not in upcoming]
            if not left:
                # The rest of this round is already lined up: wait for it to
                # play. Starting the next round now would let a track come
                # back before every other one has had its turn.
                if unheard or new_round:
                    break
                new_round = True
                cycle_start = now
                self._radio_cycles[key] = now
                # Keep the last few heard out of the very start of the new
                # round, so the end of one round and the start of the next
                # don't play the same track twice in a row.
                fresh = [p for p in index if p[0] not in upcoming]
                fresh.sort(key=lambda p: played.get(str(p[0]), 0.0))
                hold_back = min(len(fresh) // 3, _RADIO_ARTIST_WINDOW)
                left = fresh[:len(fresh) - hold_back] if hold_back else fresh
                if not left:
                    break
                logger.info("Radio (%s): new round over %d tracks", key, len(index))

            # Random order, newly added tracks somewhat more likely to come
            # early (Efraimidis–Spirakis: sort by u^(1/w)).
            keyed = []
            for tid, artist, t_added in left:
                w = _RADIO_NEW_BOOST if t_added and now - t_added < _RADIO_NEW_DAYS * 86400 else 1.0
                # Sounding like what the queue ended with comes much earlier.
                w *= 1.0 + _RADIO_LIKE_BOOST * like.get(tid, 0.0)
                keyed.append((random.random() ** (1.0 / w), tid, artist))
            keyed.sort(reverse=True)

            got = 0
            # Prefer an artist not heard recently; relax so a small (or
            # single-artist) source still fills the queue.
            for require_new_artist in (True, False):
                for _, tid, artist in keyed:
                    if added >= missing:
                        break
                    if tid in upcoming:
                        continue
                    if require_new_artist and artist and artist in recent_artists:
                        continue
                    song = beets.get_song(tid)
                    if not song:
                        upcoming.add(tid)   # gone from disk — skip it this fill
                        continue
                    self._queue.append({**song, "_qsrc": "radio"})
                    upcoming.add(tid)
                    if artist:
                        recent_artists.add(artist)
                    added += 1
                    got += 1
                if added >= missing:
                    break
            if not got:
                break


class PlayerHub:
    """Every room's PlayerState, created on first use. Rooms are independent:
    two people playing on their own devices never see each other's queue,
    while a shared speaker's room has one queue everybody with access edits."""

    def __init__(self):
        self._lock = threading.Lock()
        self._rooms: dict[str, PlayerState] = {}

    def get(self, room: str) -> PlayerState:
        with self._lock:
            st = self._rooms.get(room)
            if st is None:
                st = self._rooms[room] = PlayerState(room)
            return st

    def all(self) -> list[PlayerState]:
        with self._lock:
            return list(self._rooms.values())

    def drop(self, room: str) -> None:
        with self._lock:
            self._rooms.pop(room, None)

    def flush(self) -> None:
        for st in self.all():
            st._save_snapshot()
