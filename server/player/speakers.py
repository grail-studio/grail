"""Shared speakers (cast clients): which player each one is playing, and
linking a new one without copying tokens around.

Where a speaker plays ("target"):
    By default a speaker renders its own room, "d:<id>". When someone picks it
    in their device list ("Play here"), it renders THAT person's room instead
    ("u:<uid>"): their queue, their radio, their history, just as Spotify
    Connect does. When the music moves to another device of theirs, the speaker
    goes back to its own room by itself (player/devices.py, heartbeat). The
    target survives a server restart.

Linking ("pairing"):
    A cast client started without a token asks for a pairing code. The code
    shows up for admins in the app ("New speaker wants to connect · 4821"); one
    tap on Add creates the speaker and hands the client its token, which it
    keeps. Nothing to copy, no restart. Pending requests live in memory only,
    expire after 15 minutes and are capped, so an unauthenticated caller can't
    pile them up.
"""
from __future__ import annotations

import secrets
import threading
import time as _time

import accounts
from database import kv_get, kv_set

_PAIR_TTL = 15 * 60          # a request (or an approved token not yet picked up) lives this long
_MAX_PENDING = 8

_lock = threading.Lock()
_targets: dict[str, str] = {}
_pairs: dict[str, dict] = {}   # pair_id → {code, name, created, status, token?, speaker_id?}


# ── Target room ──────────────────────────────────────────────────────────────

def home_room(speaker_id: str) -> str:
    return f"d:{speaker_id}"


def get_target(speaker_id: str) -> str:
    with _lock:
        if speaker_id not in _targets:
            saved = kv_get(f"speaker_target:{speaker_id}")
            _targets[speaker_id] = saved if saved and saved.startswith(("u:", "d:")) else home_room(speaker_id)
        return _targets[speaker_id]


def set_target(speaker_id: str, room: str) -> None:
    with _lock:
        if _targets.get(speaker_id) == room:
            return
        _targets[speaker_id] = room
    kv_set(f"speaker_target:{speaker_id}", room)


def forget(speaker_id: str) -> None:
    with _lock:
        _targets.pop(speaker_id, None)


# ── Pairing ──────────────────────────────────────────────────────────────────

def _expire() -> None:
    now = _time.time()
    for pid in [p for p, v in _pairs.items() if now - v["created"] > _PAIR_TTL]:
        _pairs.pop(pid, None)


def request_pairing(name: str) -> dict:
    name = (name or "").strip()[:60] or "Speaker"
    with _lock:
        _expire()
        pending = sorted((p for p in _pairs.items() if p[1]["status"] == "pending"),
                         key=lambda p: p[1]["created"])
        while len(pending) >= _MAX_PENDING:
            _pairs.pop(pending.pop(0)[0], None)
        codes = {v["code"] for v in _pairs.values()}
        code = f"{secrets.randbelow(10000):04d}"
        while code in codes:
            code = f"{secrets.randbelow(10000):04d}"
        pair_id = secrets.token_urlsafe(18)
        _pairs[pair_id] = {"code": code, "name": name, "created": _time.time(), "status": "pending"}
        return {"pair_id": pair_id, "code": code}


def poll_pairing(pair_id: str) -> dict:
    """What the waiting speaker sees. The token is handed out once."""
    with _lock:
        _expire()
        p = _pairs.get(pair_id)
        if not p:
            return {"status": "expired"}
        if p["status"] == "approved":
            _pairs.pop(pair_id, None)
            return {"status": "approved", "token": p["token"],
                    "speaker_id": p["speaker_id"], "name": p["name"]}
        if p["status"] == "rejected":
            _pairs.pop(pair_id, None)
            return {"status": "rejected"}
        return {"status": "pending", "code": p["code"]}


def pending() -> list[dict]:
    with _lock:
        _expire()
        now = _time.time()
        return [{"code": v["code"], "name": v["name"], "age_sec": round(now - v["created"])}
                for v in sorted(_pairs.values(), key=lambda v: v["created"])
                if v["status"] == "pending"]


def answer(code: str, approve: bool, name: str | None = None) -> dict | None:
    """Admin's Add / Dismiss. Returns the new speaker on Add, None if the
    code isn't waiting any more. A new speaker is open to everyone (a home
    speaker); the admin page can narrow that down."""
    with _lock:
        _expire()
        hit = next((v for v in _pairs.values() if v["code"] == code and v["status"] == "pending"), None)
        if not hit:
            return None
        if not approve:
            hit["status"] = "rejected"
            return {}
        hit["status"] = "approving"   # a second click can't make two speakers
    try:
        dev = accounts.create_shared_device((name or "").strip() or hit["name"])
        accounts.set_shared_device_members(dev["id"], [u["id"] for u in accounts.list_users()])
    except Exception:
        with _lock:
            hit["status"] = "pending"
        raise
    with _lock:
        hit.update(status="approved", token=dev["token"], speaker_id=dev["id"], name=dev["name"],
                   created=_time.time())
    return {"id": dev["id"], "name": dev["name"]}
