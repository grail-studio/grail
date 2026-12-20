"""What the finder (player/finder.py) sees around the house, and which of it
was added as a speaker.

The finder runs beside the server, on the machine's own network, where network
speakers can be found at all (a container's private network can't see them).
The two share one small folder with a key in it; the server makes the key. No
folder, no finder: the rest of the app works as before.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time as _time
from pathlib import Path

import accounts
from database import kv_get, kv_set

_DIR = Path(os.environ.get("GRAIL_FINDER_DIR", "/finder"))
_KV = "found_speakers"       # {uid: shared device id}
_ONLINE_S = 30               # the finder calls every few seconds
_MAX = 64

_lock = threading.Lock()
_found: dict[str, dict] = {}
_seen_at = 0.0
_scan = 0                    # goes up with every "search now"


def _key() -> str | None:
    path = _DIR / "key"
    try:
        return path.read_text().strip() or None
    except OSError:
        pass
    if not _DIR.is_dir():
        return None
    key = secrets.token_urlsafe(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None          # being written right now: the finder asks again
    except OSError:
        return None
    with os.fdopen(fd, "w") as f:
        f.write(key)
    return key


def key_ok(given: str | None) -> bool:
    key = _key()
    return bool(key and given and hmac.compare_digest(key.encode(), given.encode()))


def ensure_key() -> None:
    """At start, so the finder has something to read."""
    _key()


def _added() -> dict[str, str]:
    try:
        saved = json.loads(kv_get(_KV) or "{}")
    except ValueError:
        return {}
    return saved if isinstance(saved, dict) else {}


def sync(items) -> dict:
    """The finder's call: here is what I see → here is what to run."""
    global _seen_at
    clean = {}
    for it in (items if isinstance(items, list) else [])[:_MAX]:
        if isinstance(it, dict) and it.get("uid") and it.get("kind") in ("network", "wired", "bluetooth"):
            uid = str(it["uid"])[:200]
            clean[uid] = {"uid": uid, "kind": it["kind"], "name": str(it.get("name") or "Speaker")[:60],
                          "detail": str(it.get("detail") or "")[:120]}
    with _lock:
        _found.clear()
        _found.update(clean)
        _seen_at = _time.time()
        scan = _scan
    run = []
    for uid, dev_id in _added().items():
        dev = accounts.get_shared_device(dev_id, with_token=True)
        if dev:
            run.append({"uid": uid, "name": dev["name"], "token": dev["token"]})
    return {"run": run, "scan": scan}


def listing() -> dict:
    added = _added()
    with _lock:
        return {"finder": _time.time() - _seen_at < _ONLINE_S,
                "speakers": sorted(({**v, "added": uid in added} for uid, v in _found.items()),
                                   key=lambda v: (v["added"], v["kind"], v["name"].lower()))}


def ask_scan() -> None:
    global _scan
    with _lock:
        _scan += 1


def add(uid: str, name: str | None = None) -> dict | None:
    """One tap on Add. Open to everyone at home, like a paired speaker."""
    with _lock:
        hit = _found.get(uid)
        if not hit:
            return None
        added = _added()
        if uid in added:
            dev = accounts.get_shared_device(added[uid])
            if dev:
                return {"id": dev["id"], "name": dev["name"]}
        dev = accounts.create_shared_device((str(name or "")).strip() or hit["name"])
        accounts.set_shared_device_members(dev["id"], [u["id"] for u in accounts.list_users()])
        added[uid] = dev["id"]
        kv_set(_KV, json.dumps(added))
    return {"id": dev["id"], "name": dev["name"]}


def forget(dev_id: str) -> None:
    """Deleted in the app: it can be found and added again."""
    with _lock:
        added = _added()
        left = {u: d for u, d in added.items() if d != dev_id}
        if left != added:
            kv_set(_KV, json.dumps(left))
