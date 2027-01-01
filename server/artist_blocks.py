"""Artists taken out by hand, on top of the country block.

  blocked   the admin's, for everyone: treated like an artist from a blocked
            country (search/country_block.py asks is_blocked): never
            downloaded, never shown, never played.
  hidden    one person's own: left out of everything the server answers that
            person (library, search, Discover, moods, similar, the radio),
            for nobody else. Undone from the list in Settings.

Names are compared folded (country_block._key), and "A feat. B" counts as A
and B too.
"""
from __future__ import annotations

import json
import threading

_lock = threading.Lock()
_BLOCKED = "blocked_artists"
_memo: dict[str, list[str]] = {}


def _hidden_key(user_id: int) -> str:
    return f"hidden_artists:u:{user_id}"


def _load(key: str) -> list[str]:
    if key in _memo:
        return _memo[key]
    from database import kv_get
    try:
        names = [n for n in json.loads(kv_get(key) or "[]") if isinstance(n, str) and n.strip()]
    except (ValueError, TypeError):
        names = []
    _memo[key] = names
    return names


def _save(key: str, names: list[str]) -> None:
    from database import kv_set
    kv_set(key, json.dumps(names, ensure_ascii=False))
    _memo[key] = names


def _fold(name: str) -> str:
    from search.country_block import _key
    return _key(name)


def _change(key: str, name: str, on: bool) -> list[str]:
    name = (name or "").strip()
    if not name:
        return _load(key)
    with _lock:
        names = [n for n in _load(key) if _fold(n) != _fold(name)]
        if on:
            names.append(name)
        _save(key, sorted(names, key=str.casefold))
    return _memo[key]


# ── the admin's, for everyone ─────────────────────────────────────────────

def blocked() -> list[str]:
    return list(_load(_BLOCKED))


def block(name: str, on: bool = True) -> list[str]:
    out = _change(_BLOCKED, name, on)
    try:
        from search import country_block
        country_block._memo.clear()       # its verdicts are kept a minute
    except Exception:
        pass
    return out


def is_blocked(name: str) -> bool:
    if not name:
        return False
    names = _load(_BLOCKED)
    return bool(names) and _fold(name) in {_fold(n) for n in names}


# ── one person's own ──────────────────────────────────────────────────────

def hidden(user_id: int | None) -> list[str]:
    return list(_load(_hidden_key(user_id))) if user_id else []


def hide(user_id: int, name: str, on: bool = True) -> list[str]:
    return _change(_hidden_key(user_id), name, on)


def hidden_set(user_id: int | None) -> set[str]:
    return {_fold(n) for n in hidden(user_id)}


def matches(folded: set[str], *names: str | None) -> bool:
    """Is any of these artists (each with its featured artists) in `folded`?"""
    if not folded:
        return False
    from search.country_block import split_artists
    return any(_fold(p) in folded for n in names if n for p in split_artists(n))


def hidden_ids(user_id: int | None, rows: list[dict]) -> set[int]:
    """Ids of library rows ({id, artist, albumartist}) this person hid."""
    folded = hidden_set(user_id)
    if not folded:
        return set()
    return {r["id"] for r in rows if matches(folded, r.get("artist"), r.get("albumartist"))}


# ── leaving them out of an answer ─────────────────────────────────────────

_ARTIST_LISTS = ("artists", "related", "similar_artists")


def strip(data, folded: set[str], _key: str = ""):
    """The JSON answer without what is by these artists: any object in a list
    whose artist (or albumartist, or, in a list of artists, its name) is one
    of them. Everything else stays as it is."""
    if isinstance(data, dict):
        return {k: strip(v, folded, k) for k, v in data.items()}
    if isinstance(data, list):
        out = []
        for it in data:
            if isinstance(it, dict):
                names = [it.get("artist"), it.get("albumartist"), it.get("albumArtist")]
                if _key in _ARTIST_LISTS:
                    names.append(it.get("name"))
                if matches(folded, *[n for n in names if isinstance(n, str)]):
                    continue
            out.append(strip(it, folded))
        return out
    return data
