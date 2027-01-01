"""Playlists by mood, from the library itself.

Every track heard by sound.py has mood scores (aggressive, happy, sad,
relaxed, party, danceable, valence = how bright, arousal = how charged), as
standard scores against this library, and a sound vector. A mood here is a
weighted sum of the scores, and a track must clearly lean the mood's way on
what defines it (calm: not charged, not angry). The mood scores alone mix
worlds (ambient next to a rock ballad), so the tracks of a mood are split by
how they sound into a few lists, each one kind of music, and a list plays as
a chain: every next track the closest to the one before. A track is in one
mood only, the one it is most clearly. Interludes, skits and spoken pieces
are not songs and stay out.

The words count too where the lyrics were read (lyrics_sense.py): a song
about heartbreak leans a little to Sad whatever its beat, and a song whose
words clearly say the opposite of a mood stays out of it (a party song on a
sad beat is not Sad, a song about grief is not Party).

All of it is plain arithmetic on what sound.py and lyrics_sense.py stored:
no model runs here.
"""
from __future__ import annotations

import json
import random
import re
import time

import numpy as np

from sound import MOODS

# (id, title, subtitle, weights by MOODS name), in the order they are shown.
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
# What a track must clearly be to count: (score, which way, at least this far).
_GATES = {
    "calm": [("arousal", -1, 0.3), ("aggressive", -1, 0.0)],
    "energy": [("arousal", 1, 0.5)],
    "party": [("party", 1, 0.3), ("danceable", 1, 0.0)],
    "dark": [("aggressive", 1, 0.5), ("valence", -1, 0.0)],
    "sad": [("valence", -1, 0.3), ("happy", -1, 0.0)],
    "happy": [("valence", 1, 0.3), ("sad", -1, 0.0)],
}
# What the words of each mood are about: lyrics_sense THEMES and their weight.
_WORDS = {
    "calm": {"nature": 1.0, "nostalgia": 0.6, "faith": 0.5, "party": -0.6, "war": -0.6},
    "happy": {"love": 0.8, "party": 0.8, "freedom": 0.5, "sadness": -1.0, "death": -0.8, "heartbreak": -0.6},
    "sad": {"sadness": 1.0, "heartbreak": 0.9, "loneliness": 0.8, "death": 0.6, "party": -0.8},
    "energy": {"freedom": 0.8, "money": 0.6, "party": 0.5, "sadness": -0.5},
    "party": {"party": 1.0, "desire": 0.6, "night": 0.6, "money": 0.4, "sadness": -1.0, "death": -0.8},
    "dark": {"war": 1.0, "death": 0.9, "loneliness": 0.4, "love": -0.6, "party": -0.6},
}
WORDS_PULL = 0.3   # the words' share next to the sound's (standard scores both)
WORDS_VETO = -1.0  # words this clearly against the mood: not in it

SIZE = 30          # tracks in a list
MIN_TRACKS = 10    # fewer: no such list
MIN_ARTISTS = 4
PER_ARTIST = 2
POOL = 120         # a mood's strongest tracks, split into lists
_MIN_SCORE = 0.5   # in standard scores: clearly this mood, not just average
_NOT_SONG = re.compile(r"\b(interlude|intro|outro|skit|isolated vocals|acapella|a cappella|"
                       r"commentary|game size|tv size)\b", re.I)
_SPOKEN = {"Monolog", "Spoken Word", "Interview", "Poetry", "Audiobook", "Comedy", "Dialogue"}

_cache: tuple[tuple, float, list[dict]] | None = None


def _row(it: dict) -> dict:
    return {"id": it["id"], "title": it["title"], "artist": it["artist"], "album": it.get("album") or ""}


_FEAT = re.compile(r"\s+(?:&|and|x|×|feat\.?|featuring|ft\.?|with|vs\.?)\s+|\s*[,;/]\s*", re.I)


def _lead(it: dict) -> str:
    """The first named artist: "Fred again.. & Brian Eno" is Fred again.."""
    name = it.get("albumartist") or it.get("artist") or ""
    return _FEAT.split(name, 1)[0].strip() or name


def _artist(it: dict) -> str:
    return _lead(it).casefold()


def _spoken() -> set[int]:
    """Tracks the model hears as speech first (a monologue, an interview)."""
    from database import get_conn
    out = set()
    try:
        with get_conn() as conn:
            for r in conn.execute("SELECT beets_id, styles FROM track_sound WHERE styles IS NOT NULL"):
                first = (json.loads(r["styles"] or "[]") or [""])[0]
                if first.split("---")[-1] in _SPOKEN:
                    out.add(r["beets_id"])
    except Exception:
        pass
    return out


def is_song(it: dict, spoken: set[int] = frozenset()) -> bool:
    """Not an interlude, a skit, an isolated vocal or speech."""
    if 0 < (it.get("length") or 0) < 75:
        return False
    return not _NOT_SONG.search(it.get("title") or "") and it["id"] not in spoken


def _describe(mood: np.ndarray) -> str:
    """"calm and sad": the two moods the listening leans to most."""
    names = {"aggressive": "angry", "happy": "happy", "sad": "sad", "relaxed": "calm",
             "party": "party", "danceable": "danceable", "valence": "bright", "arousal": "charged"}
    lean = sorted(((float(v), MOODS[i]) for i, v in enumerate(mood)), reverse=True)
    words = [names[m] for v, m in lean[:2] if v > 0.3]
    if not words and lean[-1][0] < -0.3:
        words = ["calm" if lean[-1][1] == "arousal" else "dark" if lean[-1][1] == "valence" else "quiet"]
    return " and ".join(words)


# How one list of a mood sounds next to its other lists: (score, which way, word).
_LEANS = [("relaxed", 1, "softer"), ("aggressive", 1, "harder"), ("arousal", 1, "with drive"),
          ("arousal", -1, "slower"), ("danceable", 1, "to move to"), ("valence", 1, "lighter"),
          ("valence", -1, "darker")]


def _variants(means: list[np.ndarray]) -> list[str]:
    """A different word for each list, by what sets it apart from the others."""
    at = {m: i for i, m in enumerate(MOODS)}
    whole = np.mean(means, 0)
    pairs = sorted(((float(way * (m[at[name]] - whole[at[name]])), n, word)
                    for n, m in enumerate(means) for name, way, word in _LEANS), reverse=True)
    words: dict[int, str] = {}
    for _lean, n, word in pairs:
        if n not in words and word not in words.values():
            words[n] = word
    return [words.get(n, "more") for n in range(len(means))]


def _split(vecs: np.ndarray, k: int, seed: int = 1) -> np.ndarray:
    """Which of k groups each track goes to by sound (k-means on the unit
    vectors, by angle). Seeded: the same library splits the same way."""
    rng = np.random.default_rng(seed)
    centres = vecs[rng.choice(len(vecs), k, replace=False)].copy()
    group = np.zeros(len(vecs), int)
    for _ in range(20):
        group = np.argmax(vecs @ centres.T, 1)
        for j in range(k):
            if (group == j).any():
                c = vecs[group == j].mean(0)
                centres[j] = c / max(float(np.linalg.norm(c)), 1e-6)
    return group


def _chain(ids: list[int], score: dict[int, float], profiles: dict, items: dict[int, dict],
           rng: random.Random) -> list[int]:
    """The list as it plays: from one of its strongest tracks, each next the
    closest in sound and mood to the one before, never the same artist twice
    in a row and at most PER_ARTIST times."""
    from sound import mood_gap
    left = set(ids)
    first = max(ids, key=lambda t: score[t] + rng.random() * 0.3)   # a new start each day
    out, per = [first], {_artist(items[first]): 1}
    left.discard(first)
    while left and len(out) < SIZE:
        vec, mood = profiles[out[-1]]
        last = _artist(items[out[-1]])
        cands = [t for t in left if _artist(items[t]) != last and per.get(_artist(items[t]), 0) < PER_ARTIST]
        if not cands:
            break
        nxt = max(cands, key=lambda t: float(profiles[t][0] @ vec) - 0.3 * mood_gap(mood, profiles[t][1])
                  + 0.4 * score[t] + rng.random() * 0.1)
        out.append(nxt)
        left.discard(nxt)
        per[_artist(items[nxt])] = per.get(_artist(items[nxt]), 0) + 1
    return out


def _by(ids: list[int], items: dict[int, dict]) -> str:
    """"Moderat, Bicep, The Blaze": the artists a list has most of."""
    count: dict[str, list] = {}
    for t in ids:
        name = _lead(items[t])
        c = count.setdefault(name.casefold(), [0, name])
        c[0] += 1
    names = [n for _, n in sorted(count.values(), key=lambda c: -c[0]) if n][:3]
    return ", ".join(names)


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
    spoken = _spoken()
    scored = []
    for tid, (v, m) in profiles.items():
        if tid in skip or tid not in items or not is_song(items[tid], spoken):
            continue
        scored.append((float(v @ vec) - 0.6 * mood_gap(mood, m), tid))
    scored.sort(reverse=True)
    picked, per_artist = [], {}
    for _, tid in scored:
        it = items[tid]
        a = _artist(it)
        if per_artist.get(a, 0) >= PER_ARTIST:
            continue
        per_artist[a] = per_artist.get(a, 0) + 1
        picked.append(_row(it))
        if len(picked) >= SIZE:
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


def _words_fit(ids: list[int]) -> np.ndarray | None:
    """[mood, track]: how much each track's words are about each mood, in
    standard scores (NaN where the lyrics weren't read). None without lyrics."""
    try:
        import lyrics_sense
        words = lyrics_sense.profiles()
    except Exception:
        return None
    if not words:
        return None
    keys = list(lyrics_sense.THEMES)
    out = np.full((len(_MOODS), len(ids)), np.nan, np.float32)
    for n, (mid, *_r) in enumerate(_MOODS):
        w = np.array([_WORDS[mid].get(k, 0.0) for k in keys], np.float32)
        w /= np.abs(w).sum()
        for j, tid in enumerate(ids):
            if tid in words:
                out[n, j] = float(words[tid][1] @ w)
    # Back to standard scores, so a veto reads the same for every mood.
    mu, sd = np.nanmean(out, 1, keepdims=True), np.nanstd(out, 1, keepdims=True)
    return (out - mu) / (sd + 1e-6)


def _moods(items: dict[int, dict]) -> list[dict]:
    global _cache
    import sound
    profiles = sound.profiles()
    import lyrics_sense
    key = (sound.stamp(), lyrics_sense.stamp(), len(items))
    if _cache and _cache[0] == key and time.time() - _cache[1] < 86400:
        return _cache[2]
    spoken = _spoken()
    ids, seen = [], set()
    for tid in profiles:                       # one copy of a song
        if tid in items and is_song(items[tid], spoken):
            song = (_artist(items[tid]), re.sub(r"\W+", "", (items[tid].get("title") or "").casefold()))
            if song not in seen:
                seen.add(song)
                ids.append(tid)
    if not ids:
        return []
    mood = np.stack([profiles[tid][1] for tid in ids])
    vecs = np.stack([profiles[tid][0] for tid in ids])
    at = {m: i for i, m in enumerate(MOODS)}
    words = _words_fit(ids)
    # Each track goes to the one mood it is most clearly: the moods share
    # their scores (sad and calm, party and energy), lists that share tracks
    # are the same list twice.
    scores = np.full((len(_MOODS), len(ids)), -np.inf, np.float32)
    for n, (mid, _t, _s, weights) in enumerate(_MOODS):
        w = np.array([weights.get(m, 0.0) for m in MOODS], np.float32)
        sc = mood @ w / np.abs(w).sum()
        if words is not None:
            said = words[n]
            sc = sc + WORDS_PULL * np.nan_to_num(said)
        ok = sc >= _MIN_SCORE
        if words is not None:
            ok &= ~(words[n] <= WORDS_VETO)
        for name, way, least in _GATES[mid]:
            ok &= way * mood[:, at[name]] >= least
        scores[n, ok] = sc[ok]
    best = np.argmax(scores, 0)
    rng = random.Random(int(time.time() // 86400))       # a new start each day
    out = []
    for n, (mid, title, subtitle, _w) in enumerate(_MOODS):
        score = scores[n]
        pool = np.where((best == n) & np.isfinite(score))[0]
        pool = pool[np.argsort(-score[pool])][:POOL]
        if len(pool) < MIN_TRACKS:
            continue
        k = max(1, min(3, len(pool) // 30))    # about 30 a list: small moods stay whole
        group = _split(vecs[pool], k) if k > 1 else np.zeros(len(pool), int)
        strength = {ids[i]: float(score[i]) for i in pool}
        made = []
        for j in sorted(range(k), key=lambda j: -int((group == j).sum())):
            members = [ids[i] for i in pool[group == j]]
            if len(members) < MIN_TRACKS or len({_artist(items[t]) for t in members}) < MIN_ARTISTS:
                continue
            chain = _chain(members, strength, profiles, items, rng)
            if len(chain) < MIN_TRACKS:
                continue
            by = _by(chain, items)
            made.append(({"id": mid if not made else f"{mid}-{len(made) + 1}", "title": title,
                          "subtitle": f"{by} and more" if by else subtitle,
                          "items": [_row(items[t]) for t in chain]},
                         mood[pool[group == j]].mean(0)))
        if len(made) > 1:                      # a mood in two lists: each says how it sounds
            for (lst, _m), word in zip(made, _variants([m for _l, m in made])):
                lst["variant"] = word
        out += [lst for lst, _m in made]
    _cache = (key, time.time(), out)
    return out
