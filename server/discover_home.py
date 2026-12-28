"""Discover home feed: recommendations built from what a person actually has.

A *profile* is a weighted list of artists taken from one scope:

    me        — this user's likes, playlists, downloads and recent plays
    library   — the whole shared library (newer additions count a bit more)
    pl:<id>   — one of this user's playlists

From the profile's top artists ("seeds") the feed asks Deezer's public API
(no key, no storefront limits) for related artists, adds up how often and
how strongly each one is related to the seeds, and builds sections from the
best: a track mix, artists to explore,
library tracks that fit but haven't been played, and Deezer's chart.

The seed draw is random but seeded by the day (or the client's refresh
counter), so the feed stays the same until the person asks for a new one.
"""
from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import sqlite3
import time
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from config import config
from search import country_block

logger = logging.getLogger(__name__)

_CACHE_TTL = 6 * 3600
_cache: dict[tuple, tuple[dict, float]] = {}
_current_seed: dict[tuple, tuple[int, int]] = {}   # (user, scope) → (day, seed)

_W_LIKE, _W_PLAYLIST, _W_OWNED, _W_PLAYED, _W_RECENT = 3.0, 2.0, 1.0, 1.0, 1.0
_RECENT_DAYS = 21
_SEEDS = 8
_RELEASE_DAYS = 180



def _norm(s: str | None) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


_FEAT_RE = re.compile(r"\s*\b(?:feat|featuring|ft|with)\b\.?\s*", re.I)
_JOIN_RE = re.compile(r"\s*(?:,|&|\bx\b)\s*", re.I)


def _split(raw: str) -> list[str]:
    """Artists of one credit: "A feat. B" and "A & B" are two. But "Hayes & Y"
    is one duo: a part of one or two letters joined by & , or x isn't an
    artist of its own (Deezer's "Y" is someone else). After "feat." it is
    ("Kendrick Lamar ft. U2")."""
    parts: list[str] = []
    for chunk in _FEAT_RE.split(raw or ""):
        sub = [p.strip() for p in _JOIN_RE.split(chunk) if p.strip()]
        if len(sub) > 1 and any(len(re.sub(r"\W", "", p)) < 3 for p in sub):
            sub = [chunk.strip()]
        parts += [p for p in sub if p]
    return parts or ([raw.strip()] if raw and raw.strip() else [])


# ── Library snapshot ─────────────────────────────────────────────────────────

def _library_items() -> dict[int, dict]:
    conn = sqlite3.connect(str(config.beets.db_path), timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT id, title, artist, albumartist, album, added, length FROM items").fetchall()
    finally:
        conn.close()
    out = {}
    for r in rows:
        out[r["id"]] = {
            "id": r["id"],
            "title": r["title"] or "",
            "artist": r["artist"] or r["albumartist"] or "",
            "albumartist": r["albumartist"] or r["artist"] or "",
            "album": r["album"] or "",
            "added": r["added"] or 0,
            "length": r["length"] or 0,
        }
    return out


def _item_artists(it: dict) -> list[str]:
    names = _split(it["artist"])
    for n in _split(it["albumartist"]):
        if _norm(n) not in {_norm(x) for x in names}:
            names.append(n)
    return names


# ── Profile ──────────────────────────────────────────────────────────────────

def build_profile(scope: str, user_id: int, played: dict[str, float]) -> dict:
    """Weighted artists for one scope. `played` is {track id: last played}
    from the user's own player room."""
    import database as db

    items = _library_items()
    now = time.time()
    track_w: dict[int, float] = defaultdict(float)

    if scope.startswith("pl:"):
        pid = int(scope[3:])
        if db.playlist_owner(pid) != user_id:
            raise PermissionError("not your playlist")
        for r in db.get_playlist_tracks(pid):
            track_w[r["beets_id"]] += 1.0
    elif scope == "library":
        for tid, it in items.items():
            track_w[tid] += 1.0
            if now - it["added"] < _RECENT_DAYS * 86400:
                track_w[tid] += _W_RECENT
    else:
        scope = "me"
        with db.get_conn() as conn:
            for r in conn.execute("SELECT beets_id FROM user_likes WHERE user_id=?", (user_id,)):
                track_w[r["beets_id"]] += _W_LIKE
            for r in conn.execute(
                    """SELECT pt.beets_id FROM playlist_tracks pt
                       JOIN playlists p ON p.id = pt.playlist_id WHERE p.user_id=?""", (user_id,)):
                track_w[r["beets_id"]] += _W_PLAYLIST
            for r in conn.execute("SELECT beets_id FROM track_owner WHERE user_id=?", (user_id,)):
                track_w[r["beets_id"]] += _W_OWNED
        for tid, ts in played.items():
            try:
                tid = int(tid)
            except ValueError:
                continue
            track_w[tid] += _W_PLAYED + (_W_RECENT if now - ts < _RECENT_DAYS * 86400 else 0)

    artist_w: dict[str, float] = defaultdict(float)
    display: dict[str, str] = {}
    for tid, w in track_w.items():
        it = items.get(tid)
        if not it:
            continue
        for name in _item_artists(it):
            k = _norm(name)
            if not k:
                continue
            artist_w[k] += w
            display.setdefault(k, name)

    # sqrt: an artist with 60 tracks matters more than one with 2, but
    # shouldn't drown everything else out.
    artists = sorted(
        ({"name": display[k], "key": k, "weight": round(math.sqrt(w), 3)} for k, w in artist_w.items()),
        key=lambda a: -a["weight"],
    )
    profile_ids = {tid for tid in track_w if tid in items}
    return {"scope": scope, "artists": artists, "track_ids": profile_ids, "items": items}


def _pick_seeds(artists: list[dict], rng: random.Random, n: int = _SEEDS) -> list[dict]:
    """The top two always, the rest drawn by weight from the top 30, so
    each refresh explores a different corner of the profile."""
    pool = artists[:30]
    seeds = pool[:2]
    rest = pool[2:]
    while rest and len(seeds) < n:
        total = sum(a["weight"] for a in rest)
        x = rng.uniform(0, total)
        for i, a in enumerate(rest):
            x -= a["weight"]
            if x <= 0:
                seeds.append(rest.pop(i))
                break
        else:
            seeds.append(rest.pop())
    return seeds


# ── Feed ─────────────────────────────────────────────────────────────────────

async def build_feed(dz, profile: dict, seed: int, played: dict[str, float]) -> dict:
    rng = random.Random(seed)
    items: dict[int, dict] = profile["items"]
    artists = profile["artists"]
    sem = asyncio.Semaphore(6)

    async def call(coro_fn, *args, default=None):
        async with sem:
            try:
                return await coro_fn(*args)
            except Exception as exc:
                logger.debug("discover home: %s%r failed: %s", coro_fn.__name__, args, exc)
                return default

    lib_artists: set[str] = set()
    lib_tracks: set[tuple[str, str]] = set()
    lib_albums: set[str] = set()
    lib_by_artist: dict[str, list[dict]] = defaultdict(list)
    for it in items.values():
        names = _item_artists(it)
        for n in names:
            lib_artists.add(_norm(n))
            lib_by_artist[_norm(n)].append(it)
            lib_tracks.add((_norm(n), _norm(it["title"])))
        lib_albums.add(_norm(it["album"]))

    def in_library(artist: str, title: str) -> bool:
        return any((_norm(a), _norm(title)) in lib_tracks for a in _split(artist))

    seeds = _pick_seeds(artists, rng)
    if not seeds:
        return {"seeds": [], "sections": []}
    max_w = max(s["weight"] for s in seeds) or 1

    # Seeds → Deezer artists → related artists.
    seed_dz = await asyncio.gather(*(call(dz.find_artist, s["name"]) for s in seeds))
    related = await asyncio.gather(*(
        call(dz.related_artists, a["id"], 25, default=[]) if a else asyncio.sleep(0, [])
        for a in seed_dz
    ))

    score: dict[str, float] = defaultdict(float)
    info: dict[str, dict] = {}
    because: dict[str, list[str]] = defaultdict(list)
    per_seed: list[tuple[dict, list[str]]] = []
    for s, rel in zip(seeds, related):
        keys = []
        for i, r in enumerate(rel or []):
            k = _norm(r["name"])
            if not k or k == s["key"]:
                continue
            score[k] += (s["weight"] / max_w) * (1.0 - 0.6 * i / max(len(rel), 1))
            info.setdefault(k, r)
            if s["name"] not in because[k]:
                because[k].append(s["name"])
            keys.append(k)
        per_seed.append((s, keys))

    ranked = sorted(score, key=lambda k: -score[k])
    # No artists from blocked countries (search/country_block.py).
    # Only names the feed can show are checked, best-ranked first: the top
    # new artists (mix + "Artists to explore") and each seed's first few.
    showable = [k for k in ranked if k not in lib_artists][:40]
    for _, keys in per_seed:
        showable += [k for k in keys if k not in lib_artists][:12]
    hidden, unchecked = await country_block.blocked([info[k]["name"] for k in dict.fromkeys(showable)])
    hidden_keys = {_norm(n) for n in hidden}
    ranked = [k for k in ranked if k not in hidden_keys]
    new_artists = [k for k in ranked if k not in lib_artists]
    known_related = [k for k in ranked if k in lib_artists and k not in {s["key"] for s in seeds}]

    # Top tracks of the best new artists → the mix.
    mix_keys = new_artists[:14]
    tops = await asyncio.gather(*(call(dz.artist_top_tracks, info[k]["id"], 10, default=[]) for k in mix_keys))
    top_by_key = dict(zip(mix_keys, tops))

    used: set[tuple[str, str]] = set()

    def track_out(t: dict, reason: str = "") -> dict:
        used.add((_norm(t["artist"]), _norm(t["title"])))
        return {"title": t["title"], "artist": t["artist"], "album": t.get("album", ""),
                "duration": t.get("duration") or 0, "cover_url": t.get("cover_url"),
                "reason": reason}

    def fresh(t: dict) -> bool:
        # Not already shown, not owned, and not by an artist already owned
        # (a related artist's top track is often a collab with the seed).
        return ((_norm(t["artist"]), _norm(t["title"])) not in used
                and not in_library(t["artist"], t["title"])
                and not any(_norm(a) in lib_artists for a in _split(t["artist"])))

    buckets = []
    for k in mix_keys:
        cand = [t for t in (top_by_key.get(k) or [])[:6] if fresh(t)]
        rng.shuffle(cand)
        buckets.append([track_out(t, "Like " + ", ".join(because[k][:2])) for t in cand[:2]])
    mix = []
    for rnd in range(2):  # round-robin: never two by the same artist in a row
        mix += [b[rnd] for b in buckets if len(b) > rnd]

    # "Because you listen to X" — the two heaviest seeds that have relatives.
    because_rows = []
    for s, keys in sorted(per_seed, key=lambda p: -p[0]["weight"]):
        if len(because_rows) == 2:
            break
        ks = [k for k in keys if k not in lib_artists and k not in hidden_keys][:8]
        if len(ks) < 3:
            continue
        missing = [k for k in ks if k not in top_by_key]
        more = await asyncio.gather(*(call(dz.artist_top_tracks, info[k]["id"], 10, default=[]) for k in missing))
        top_by_key.update(zip(missing, more))
        row = []
        for k in ks:
            cand = [t for t in (top_by_key.get(k) or [])[:5] if fresh(t)]
            if cand:
                row.append(track_out(rng.choice(cand)))
        if len(row) >= 3:
            because_rows.append({"id": f"because:{s['key']}", "kind": "tracks",
                                 "title": f"Because you listen to {s['name']}", "items": row})

    # Already in the library: tracks by related artists the profile doesn't
    # cover, least recently played first.
    lib_rows, seen_ids = [], set(profile["track_ids"])
    for k in known_related[:12]:
        pool = [it for it in lib_by_artist.get(k, []) if it["id"] not in seen_ids]
        pool.sort(key=lambda it: played.get(str(it["id"]), 0))
        for it in pool[:2]:
            seen_ids.add(it["id"])
            lib_rows.append({"id": it["id"], "title": it["title"], "artist": it["artist"],
                             "album": it["album"], "reason": "Like " + ", ".join(because[k][:2])})
    rng.shuffle(lib_rows)

    chart_raw = await call(dz.chart_tracks, 30, default=[]) or []
    chart_hidden, chart_unchecked = await country_block.blocked([t["artist"] for t in chart_raw])
    chart = [track_out(t) for t in chart_raw if t["artist"] not in chart_hidden]
    # Unchecked names pass here; the feed is then cached only briefly (below).

    artists_out = [{
        "name": info[k]["name"], "image_url": info[k].get("image_url"),
        "fans": info[k].get("fans") or 0, "because": because[k][:3],
    } for k in new_artists[:16]]

    sections = [
        {"id": "mix", "kind": "tracks", "title": "Your mix", "subtitle": "New to your library", "items": mix[:24]},
        {"id": "artists", "kind": "artists", "title": "Artists to explore", "items": artists_out},
        {"id": "library", "kind": "library", "title": "From your library",
         "subtitle": "Fits your taste, not played lately", "items": lib_rows[:16]},
        *because_rows,
        {"id": "chart", "kind": "tracks", "title": "Popular now", "subtitle": "Deezer worldwide chart",
         "items": chart},
    ]
    return {
        "seeds": [{"name": s["name"], "weight": s["weight"]} for s in seeds],
        "sections": [s for s in sections if s["items"]],
        # Artists whose country wasn't known yet: the feed is then kept only
        # briefly, so the next load hides them once they're checked.
        "unchecked": len(unchecked | chart_unchecked),
    }


async def home_feed(dz, scope: str, user_id: int, played: dict[str, float],
                    seed: int | None, refresh: bool = False) -> dict:
    if seed is None:
        # A client without its own seed (the iPhone app): pull-to-refresh draws
        # new seed artists and keeps them until the next refresh; a new day
        # starts from the day's draw again.
        today = date.today().toordinal()
        cur = _current_seed.get((user_id, scope))
        if refresh:
            seed = random.randrange(1, 10**9)
            _current_seed[(user_id, scope)] = (today, seed)
        elif cur and cur[0] == today:
            seed = cur[1]
        else:
            seed = today
    key = (user_id, scope, seed)
    hit = _cache.get(key)
    if hit and not refresh and time.time() < hit[1]:
        return hit[0]
    profile = build_profile(scope, user_id, played)
    fallback = False
    if scope == "me" and len(profile["artists"]) < 3:
        # Nothing liked, saved or played yet: the whole library stands in.
        profile = build_profile("library", user_id, played)
        fallback = True
    feed = await build_feed(dz, profile, seed, played)
    feed.update({
        "scope": scope, "seed": seed, "fallback": fallback,
        "profile": {"tracks": len(profile["track_ids"]), "artists": len(profile["artists"]),
                    "top": [a["name"] for a in profile["artists"][:12]]},
        "built_at": int(time.time()),
    })
    if len(_cache) > 200:
        _cache.clear()
    _cache[key] = (feed, time.time() + (120 if feed.get("unchecked") else _CACHE_TTL))
    return feed


# ── New releases by library artists ──────────────────────────────────────────
# Every artist in the library is checked, which is a few hundred Deezer calls
# (quota: 50 per 5 s), so it runs in the background, shared by all users, and
# is kept for half a day. Per request it's only filtered and sorted.

_REL_TTL = 12 * 3600
_rel: dict[str, Any] = {"at": 0.0, "by_artist": {}, "task": None}


async def _scan_releases(dz) -> None:
    items = _library_items()
    # Only real library artists: an album artist, or on at least two tracks.
    # A guest credited on one track is often a namesake on Deezer, whose
    # releases are noise.
    names: dict[str, str] = {}
    count: dict[str, int] = defaultdict(int)
    album_artists: set[str] = set()
    lib_albums: set[str] = set()
    for it in items.values():
        for n in _item_artists(it):
            names.setdefault(_norm(n), n)
            count[_norm(n)] += 1
        album_artists |= {_norm(n) for n in _split(it["albumartist"])}
        lib_albums.add(_norm(it["album"]))
    names = {k: v for k, v in names.items() if k and (k in album_artists or count[k] >= 2)}
    cutoff = (date.today() - timedelta(days=_RELEASE_DAYS)).isoformat()
    sem = asyncio.Semaphore(4)

    async def one(key: str, name: str) -> tuple[str, list[dict]]:
        async with sem:
            try:
                a = await dz.find_artist(name)
                albs = await dz.artist_albums(a["id"]) if a else []
            except Exception as exc:
                logger.debug("releases for %r failed: %s", name, exc)
                return key, []
        out, seen = [], set()
        for al in albs:
            rd = al.get("release_date") or ""
            if rd < cutoff or _norm(al["name"]) in seen or _norm(al["name"]) in lib_albums:
                continue
            seen.add(_norm(al["name"]))
            out.append({"name": al["name"], "artist": a["name"], "deezer_id": al["deezer_id"],
                        "image_url": al.get("image_url"), "release_date": rd,
                        "record_type": al.get("record_type") or ""})
        return key, out

    t = time.time()
    results = await asyncio.gather(*(one(k, n) for k, n in names.items()))
    _rel["by_artist"] = dict(results)
    _rel["at"] = time.time()
    logger.info("New releases: %d artists checked in %.0fs, %d releases",
                len(names), time.time() - t, sum(len(v) for _, v in results))


def warm_releases(dz) -> asyncio.Task | None:
    """Start a scan if the cache is stale and none is running. Call on the loop."""
    task = _rel["task"]
    if task and not task.done():
        return task
    if time.time() - _rel["at"] < _REL_TTL:
        return None
    _rel["task"] = asyncio.ensure_future(_scan_releases(dz))
    return _rel["task"]


async def releases_for(dz, scope: str, user_id: int, played: dict[str, float]) -> dict:
    task = warm_releases(dz)
    if task and not _rel["by_artist"]:
        await task          # first ever scan: wait for it
    profile = build_profile(scope, user_id, played)
    weight = {a["key"]: a["weight"] for a in profile["artists"]}

    import database as db
    liked: set[str] = set()
    with db.get_conn() as conn:
        ids = [r["beets_id"] for r in conn.execute(
            "SELECT beets_id FROM user_likes WHERE user_id=?", (user_id,))]
    for i in ids:
        it = profile["items"].get(i)
        if it:
            liked |= {_norm(n) for n in _item_artists(it)}

    # A playlist scope shows only its own artists; otherwise every library
    # artist, with liked ones and the ones you play most marked first.
    keys = set(weight) if scope.startswith("pl:") else set(_rel["by_artist"])
    # A pre-order dated months ahead (no cover, nothing to play) would sit
    # on top until its day; it shows up once it's out.
    today = date.today().isoformat()
    out = []
    for k in keys:
        for r in _rel["by_artist"].get(k, []):
            if r["release_date"] > today:
                continue
            out.append({**r, "liked": k in liked, "weight": weight.get(k, 0)})
    # Artists you like or play first, then the rest; newest first in each.
    out.sort(key=lambda r: r["release_date"], reverse=True)
    if not scope.startswith("pl:") and scope != "library":
        out.sort(key=lambda r: not (r["liked"] or r["weight"] > 0))
    # Not yet checked counts as blocked, like everywhere else in the feed:
    # better a release missing until the check is done than a wrong one.
    hidden, unchecked = await country_block.blocked([r["artist"] for r in out[:80]])
    out = [r for r in out if r["artist"] not in hidden | unchecked]
    return {"items": out[:40], "checked_at": int(_rel["at"]), "scanning": bool(task and not task.done())}
