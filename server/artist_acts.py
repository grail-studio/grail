"""Is "A & B" one act or two artists? ("Курган & Agregat" is a band, "The
Mamas & the Papas" too; "Bicep & Eliza" is Bicep with a guest.)

Asked of Deezer once per name, in the background, and kept: a name Deezer has
as one artist with a real following stays whole in the library's artist list.
Until the answer is in, a name is split as before.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time

logger = logging.getLogger(__name__)

_KEY = "artist_acts"
# Deezer also has one-off pairings as artists ("Bicep & Hammer", 124 fans):
# an act has a following of its own.
MIN_FANS = 1000
_RECHECK_NO = 30 * 86400

_lock = threading.Lock()
_known: dict[str, list] | None = None      # name lower -> [is act, checked at]
_pending: set[str] = set()


def _load() -> dict[str, list]:
    global _known
    if _known is None:
        try:
            from database import kv_get
            _known = json.loads(kv_get(_KEY) or "{}")
        except Exception:
            _known = {}
    return _known


def is_act(name: str) -> bool:
    """Known as one act. Never waits for the network."""
    with _lock:
        entry = _load().get(name.strip().lower())
    return bool(entry and entry[0])


def check_later(names) -> None:
    """Ask Deezer about the names not asked yet (or asked long ago and not
    an act then), in the background."""
    now = time.time()
    with _lock:
        known = _load()
        todo = {n.strip() for n in names if n and n.strip()}
        todo = {n for n in todo if n.lower() not in _pending and not (
            n.lower() in known and (known[n.lower()][0] or now - known[n.lower()][1] < _RECHECK_NO))}
        if not todo:
            return
        _pending.update(n.lower() for n in todo)
    threading.Thread(target=_run, args=(sorted(todo),), daemon=True, name="artist-acts").start()


def _run(names: list[str]) -> None:
    try:
        asyncio.run(_check(names))
    except Exception:
        logger.warning("Checking artist names failed", exc_info=True)
    finally:
        with _lock:
            _pending.difference_update(n.lower() for n in names)


async def _check(names: list[str]) -> None:
    from search.deezer import DeezerClient
    deezer = DeezerClient()
    try:
        for name in names:
            try:
                found = await deezer.find_artist(name)
            except Exception as exc:
                logger.debug("Deezer lookup of %r failed: %s", name, exc)
                continue
            act = bool(found and (found.get("fans") or 0) >= MIN_FANS)
            with _lock:
                _load()[name.lower()] = [act, time.time()]
                data = json.dumps(_known)
            from database import kv_set
            kv_set(_KEY, data)
            if act:
                logger.info("%r is one act, not several artists", name)
    finally:
        close = getattr(deezer, "close", None)
        if close:
            await close()
