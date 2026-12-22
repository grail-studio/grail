"""Updating Grail from its own Settings.

The new version comes as a new Docker image (built by GitHub Actions for each
release). Grail can't replace its own container, so a small helper next to it
in docker-compose.yml, Watchtower ("updater"), does it: it has the Docker
socket, updates only the containers labelled for it (Grail's) and listens
only on the compose network, to requests that carry the key install.sh put
in .env (GRAIL_UPDATE_TOKEN), which both of them read.

    GET  /api/admin/update   what runs now, the newest release, whether one is waiting
    POST /api/admin/update   update now: the server is back in a minute or two

With "Update by itself" on (settings.yml: auto_update), a waiting release is
installed between 4 and 5 at night, local time.

Without the helper (an older docker-compose.yml, or Grail built from source)
Settings says how to update by hand.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import settings

logger = logging.getLogger(__name__)

REPO = os.environ.get("GRAIL_REPO", "grail-studio/grail")
# The same repository on Codeberg, asked when GitHub doesn't answer (blocked,
# down): releases are copied there too (.github/workflows/mirror.yml).
MIRROR = os.environ.get("GRAIL_MIRROR", "codeberg.org/" + REPO).rstrip("/")
UPDATER_URL = os.environ.get("GRAIL_UPDATER_URL", "").rstrip("/")
UPDATER_TOKEN = os.environ.get("GRAIL_UPDATER_TOKEN", "")
# A release image says which (v1.2.3), one from main says main-<commit>, a
# build here says dev; images from before this existed say nothing.
VERSION = os.environ.get("GRAIL_VERSION", "").strip() or "unknown"

_RELEASE_TTL = 6 * 3600
_lock = threading.Lock()
_release: dict | None = None
_release_at = 0.0
_check: dict | None = None
_check_at = 0.0
_updating_since = 0.0


def _version_tuple(v: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", (v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def newer(latest: str, current: str) -> bool | None:
    """Is release `latest` newer than `current`? None when `current` is no
    release number (a build from source or from main)."""
    a, b = _version_tuple(latest), _version_tuple(current)
    if a is None or b is None:
        return None
    return a > b


def latest_release(force: bool = False) -> dict | None:
    """The newest release: {version, url, notes, published}, cached. From
    GitHub, else from the Codeberg mirror (same answer format)."""
    global _release, _release_at
    with _lock:
        if not force and _release is not None and time.time() - _release_at < _RELEASE_TTL:
            return _release
    host, _, path = MIRROR.partition("/")
    rel = None
    for name, url in (("GitHub", f"https://api.github.com/repos/{REPO}/releases/latest"),
                      (host, f"https://{host}/api/v1/repos/{path}/releases/latest")):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "Grail"})
            with urllib.request.urlopen(req, timeout=10) as r:
                d = json.load(r)
            if d.get("tag_name"):
                rel = {"version": d.get("tag_name", ""), "url": d.get("html_url", ""),
                       "notes": (d.get("body") or "")[:4000], "published": d.get("published_at", "")}
                break
        except Exception as e:                              # offline, rate-limited, blocked
            logger.info("update check: no answer from %s (%s)", name, e)
    if rel is None:
        with _lock:
            return _release
    with _lock:
        _release, _release_at = rel, time.time()
    return rel


def _updater(path: str, timeout: float) -> dict | None:
    req = urllib.request.Request(UPDATER_URL + path, method="POST",
                                 headers={"Authorization": f"Bearer {UPDATER_TOKEN}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    try:
        return json.loads(body) if body else {}
    except ValueError:
        return {}


def can_update() -> bool:
    # A build from source ("dev") has no image to pull: it updates from git.
    return bool(UPDATER_URL and UPDATER_TOKEN) and VERSION != "dev"


def image_waiting(force: bool = False) -> bool | None:
    """Does the registry hold a newer image than the one Grail runs? Asked of
    the updater (it compares digests without downloading). None: unknown."""
    global _check, _check_at
    if not can_update():
        return None
    with _lock:
        if not force and _check is not None and time.time() - _check_at < 1800:
            return _check.get("waiting")
    try:
        d = _updater("/v1/check?timeout=60s", timeout=70) or {}
        found = [c for c in d.get("containers", []) if c.get("update_available")]
        waiting = bool(found)
    except Exception as e:
        logger.info("update check: the updater didn't answer (%s)", e)
        return None
    with _lock:
        _check, _check_at = {"waiting": waiting}, time.time()
    return waiting


def status(force: bool = False) -> dict:
    rel = latest_release(force)
    latest = (rel or {}).get("version", "")
    by_number = newer(latest, VERSION) if latest else None
    waiting = image_waiting(force)
    # The release number says it best; for a build without one, the image.
    if VERSION == "unknown":
        available = bool(latest)        # older than every numbered release
    elif by_number is not None:
        available = by_number
    else:
        available = bool(waiting)
    return {
        "version": VERSION,
        "latest": latest,
        "release_url": (rel or {}).get("url", ""),
        "notes": (rel or {}).get("notes", ""),
        "available": available,
        "can_update": can_update(),
        "auto": settings.get_bool("auto_update"),
        "updating": time.time() - _updating_since < 600,
        "manual": ("git pull && docker compose up -d --build" if VERSION == "dev"
                   else "docker compose pull && docker compose up -d"),
    }


def start_update() -> None:
    """Ask the updater to pull the new image and recreate Grail. That stops
    this very process, so it is asked from a thread, and this returns now."""
    global _updating_since
    if not can_update():
        raise RuntimeError("This install has no updater: update it by hand.")
    _updating_since = time.time()

    def run():
        try:
            _updater("/v1/update", timeout=900)
        except Exception as e:
            # When Grail itself was replaced the connection just drops; this
            # line is only seen when the update didn't happen.
            logger.warning("update: %s", e)

    threading.Thread(target=run, daemon=True, name="grail-update").start()
    logger.info("update: asked the updater for %s", (_release or {}).get("version", "the new image"))


def _auto_loop() -> None:
    time.sleep(120)
    while True:
        try:
            if settings.get_bool("auto_update") and can_update() and datetime.now().hour == 4:
                s = status(force=True)
                if s["available"] and not s["updating"]:
                    logger.info("update: installing %s by itself", s["latest"] or "the new image")
                    start_update()
        except Exception:
            logger.exception("update: automatic check failed")
        time.sleep(1800)


def start_background() -> None:
    threading.Thread(target=_auto_loop, daemon=True, name="grail-auto-update").start()
