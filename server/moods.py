"""Playlists by mood, from the library itself.

Every track heard by sound.py has mood scores (aggressive, happy, sad,
relaxed, party, danceable, valence = how bright, arousal = how charged), as
standard scores against this library: what tells tracks apart is where each
stands among the rest. A mood here is a weighted sum of those; the tracks that
score highest, at most three by one artist, make its playlist. A mood with too
few clear tracks is left out.
"""
from __future__ import annotations

import random
import time

import numpy as np

from sound import MOODS

# (id, title, subtitle, weights by MOODS name)
_MOODS = [
    ("calm", "Calm", "Slow, soft, nothing sharp",
     {"relaxed": 1.0, "arousal": -1.0, "aggressive": -0.7, "party": -0.3}),
    ("happy", "Happy", "Bright and light",
     {"happy": 1.0, "valence": 1.0, "sad": -0.6}),
    ("sad", "Sad", "For the grey days",
     {"sad": 1.0, "valence": -1.0, "happy": -0.6}),
    ("energy", "Energy", "Charged, for moving",
     {"arousal": 1.0, "relaxed": -0.6, "danceable": 0.4}),
    ("party", "Party", "Danceable, loud, together",
     {"party": 1.0, "danceable": 1.0, "happy": 0.3}),
    ("dark", "Dark", "Heavy and angry",
     {"aggressive": 1.0, "valence": -0.6, "happy": -0.4}),
]
SIZE = 40          # tracks in a mood's playlist
MIN_TRACKS = 8     # fewer clear ones: no such playlist
PER_ARTIST = 3
_MIN_SCORE = 0.8   # in standard scores: clearly this mood, not just average

_cache: tuple[tuple, float, list[dict]] | None = None


def _row(it: dict) -> dict:
    return {"id": it["id"], "title": it["title"], "artist": it["artist"], "album": it.get("album") or ""}


def _describe(mood: np.ndarray) -> str:
    """"calm and sad": the two moods the listening leans to most."""
    names = {"aggressive": "angry", "happy": "happy", "sad": "sad", "relaxed": "calm",
             "party": "party", "danceable": "danceable", "valence": "bright", "arousal": "charged"}
    lean = sorted(((float(v), MOODS[i]) for i, v in enumerate(mood)), reverse=True)
    words = [names[m] for v, m in lean[:2] if v > 0.3]
    if not words and lean[-1][0] < -0.3:
        words = ["calm" if lean[-1][1] == "arousal" else "dark" if lean[-1][1] == "valence" else "quiet"]
    return " and ".join(words)


def yours(items: dict[int, dict], played: dict[str, float]) -> dict | None:
    """"Your mood": the feel of what was played these three days (the last 20
    tracks), and the library's tracks closest to it in mood and sound that
    weren't played in those days. None with fewer than five heard plays."""
    import sound
    from sound import mood_gap
    profiles = sound.profiles()
    now = time.time()
    recent = sorted(((t, int(k)) for k, t in played.items()
                     if now - t < 3 * 86400 and k.isdigit() and int(k) in profiles), reverse=True)[:20]
    if len(recent) < 5:
        return None
    heard = [profiles[tid] for _, tid in recent]
    mood = np.mean([m for _, m in heard], 0)
    vec = np.mean([v for v, _ in heard], 0)
    vec /= max(float(np.linalg.norm(vec)), 1e-6)
    skip = {tid for _, tid in recent} | {int(k) for k, t in played.items() if k.isdigit() and now - t < 3 * 86400}
    scored = []
    for tid, (v, m) in profiles.items():
        if tid in skip or tid not in items:
            continue
        scored.append((float(v @ vec) - 0.6 * mood_gap(mood, m), tid))
    scored.sort(reverse=True)
    picked, per_artist = [], {}
    for _, tid in scored:
        it = items[tid]
        a = (it.get("albumartist") or it.get("artist") or "").casefold()
        if per_artist.get(a, 0) >= PER_ARTIST:
            continue
        per_artist[a] = per_artist.get(a, 0) + 1
        picked.append(_row(it))
        if len(picked) >= SIZE // 2:
            break
    if len(picked) < MIN_TRACKS:
        return None
    lately = _describe(mood)
    return {"id": "yours", "title": "Your mood",
            "subtitle": f"Lately {lately}: more like it" if lately else "Like what you played lately",
            "items": picked}


def playlists(items: dict[int, dict], played: dict[str, float] | None = None) -> list[dict]:
    """[{id, title, subtitle, items: [{id, title, artist, album}]}] for the
    moods the library has enough of, "Your mood" first when `played` (the
    user's {track id: last played}) says enough. `items` is discover_home's
    library snapshot. The mood lists are kept until the library or its
    analysis changes, and for at most a day, so they don't jump between visits."""
    mine = yours(items, played) if played else None
    return ([mine] if mine else []) + _moods(items)


def _moods(items: dict[int, dict]) -> list[dict]:
    global _cache
    import sound
    profiles = sound.profiles()
    key = (sound.stamp(), len(items))
    if _cache and _cache[0] == key and time.time() - _cache[1] < 86400:
        return _cache[2]
    ids = [tid for tid in profiles if tid in items]
    if not ids:
        return []
    mood = np.stack([profiles[tid][1] for tid in ids])
    rng = random.Random(int(time.time() // 86400))       # a new order each day
    out = []
    for mid, title, subtitle, weights in _MOODS:
        w = np.array([weights.get(m, 0.0) for m in MOODS], np.float32)
        score = mood @ w / np.abs(w).sum()
        order = np.argsort(-score)
        picked, per_artist = [], {}
        for i in order:
            if score[i] < _MIN_SCORE / 2 or len(picked) >= SIZE:
                break
            it = items[ids[i]]
            a = (it.get("albumartist") or it.get("artist") or "").casefold()
            if per_artist.get(a, 0) >= PER_ARTIST:
                continue
            per_artist[a] = per_artist.get(a, 0) + 1
            picked.append(_row(it))
        if len(picked) < MIN_TRACKS:
            continue
        rng.shuffle(picked)
        out.append({"id": mid, "title": title, "subtitle": subtitle, "items": picked})
    _cache = (key, time.time(), out)
    return out
