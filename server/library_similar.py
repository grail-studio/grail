"""Tracks in the library like a given one ("Play similar").

When the tracks have been heard (sound.py), what leads is how they sound and
their mood: a track close in sound, in the same mood, first; a track in another
mood (a sad one after an angry one) drops down whatever its tags. The list
then runs as a flow, each track close to the one before.

Before that, and for tracks not heard yet, two signals, both cheap:
- artists: Deezer's related artists of the track's artist (one hop), and theirs
  in turn (two hops, weaker), matched by name against the library;
- genres: the tags beets keeps, compared as words ("Hip-Hop" = "Hip Hop").
A year close to the track's adds a little. A pinch of chance keeps two
presses on the same track from giving the very same list.
"""
from __future__ import annotations

import asyncio
import random
import re
import unicodedata

from sound import mood_gap

MOOD_PULL = 2.0    # how much another mood costs, per library standard deviation
MOOD_EDGE = 0.9    # past this the mood is another one: last, if at all
GENRE_CLASH = 0.6  # both tagged and no genre shared
FALL = 0.7         # heard: the list ends this far below its fifth best...
MIN_KEEP = 20      # another mood or genre only while the list is shorter than this
OTHER_TONGUE = 0.4 # sung in another alphabet (by names and titles)
FLOW = 0.5         # how much the next track leans on the one just before
WORDS_PULL = 0.6   # how much songs about the same count (lyrics_sense.py), next to 2.0 for sound

_SPLIT = re.compile(r"\\?␀|[;,:/|]|\x00")
# Broad tags: sharing one of these alone says little.
_VAGUE = {"pop", "rock", "electronic", "alternative", "dance", "indie", "hiphop"}
# One name for the same thing.
_SAME = {"rap": "hiphop", "electronique": "electronic", "electronica": "electronic",
         "electro": "electronic", "alternatif": "alternative", "altrock": "alternativerock",
         "alternatifetinde": "alternative", "rnb": "randb", "contemporaryrandb": "randb"}

# Where a narrow tag belongs, for tracks tagged only narrowly ("Grunge").
_PARENT = {
    "rock": ("grunge", "punk", "metal", "psychedelic", "shoegaze", "britpop", "emo", "hardcore"),
    "electronic": ("house", "techno", "drumandbass", "dubstep", "garage", "idm", "bigbeat", "downtempo",
                   "ambient", "triphop", "trance", "electro", "synthpop", "disco", "drumstep", "breakbeat",
                   "edm", "electropop", "jungle"),
    "hiphop": ("trap", "cloudrap", "poprap", "grime", "drill", "boombap"),
}

SAME_ARTIST_MAX = 3
PER_ARTIST_MAX = 4


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def genre_words(raw: str) -> set[str]:
    """'Pop Rock\\␀Hip-Hop' -> {'poprock', 'hiphop'}: whole tags, spelling aside."""
    out: set[str] = set()
    for part in _SPLIT.split((raw or "").replace("&", "and")):
        tag = _norm(part).replace(" ", "")
        if tag:
            tag = _SAME.get(tag, tag)
            out.add(tag)
            out |= {p for p, kids in _PARENT.items() if any(tag.endswith(k) for k in kids)}
    return out


def _meets(a: str, b: str) -> bool:
    # "dancefloordrumandbass" is a kind of "drumandbass"; "alternativerock" of "rock".
    return a == b or (len(b) > 3 and a.endswith(b)) or (len(a) > 3 and b.endswith(a))


def _genre_score(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    weight = 0.0
    for tag in a:
        hit = [o for o in b if _meets(tag, o)]
        if hit:
            weight += 0.6 if tag in _VAGUE and all(o in _VAGUE for o in hit) else 1.0
    # Over both sizes: an artist tagged with everything meets everyone a little.
    return min(1.0, weight / max(1.0, (len(a) * len(b)) ** 0.5))


def _cyrillic(it: dict) -> bool:
    return bool(re.search("[\u0400-\u04ff]", (it.get("artist") or "") + (it.get("title") or "")))


def _song_key(it: dict) -> tuple[str, str]:
    raw = (it.get("title") or "").lower()
    title = re.sub(r"\s*[\(\[].*?[\)\]]", "", raw) or raw     # "(Intro)" stays itself
    return it["artist"], re.sub(r"\W+", " ", title).strip()


def rank(seed: dict, items: list[dict], related: dict[str, float], limit: int,
         rng: random.Random | None = None, sound: dict | None = None,
         words: dict | None = None) -> list[int]:
    """Ids of the tracks most like `seed`, best first, the same artist never
    twice in a row where it can be helped.

    items: {id, artist, genres, year}, artist already normalised.
    related: normalised artist name -> closeness 0..1.
    """
    rng = rng or random.Random()
    sound = sound or {}
    heard = sound.get(seed["id"])
    words = words or {}
    said = words.get(seed["id"])

    def about_same(tid: int) -> float:
        """-1..1 how alike the words are; 0 when either has no lyrics."""
        return float(said[0] @ words[tid][0]) if said is not None and tid in words else 0.0
    # Tags are patchy track by track: a track counts with its artist's too.
    by_artist: dict[str, set[str]] = {}
    for it in items:
        by_artist.setdefault(it["artist"], set()).update(genre_words(it.get("genres") or ""))

    def genres(it: dict) -> set[str]:
        return genre_words(it.get("genres") or "") | by_artist.get(it["artist"], set())

    seed_artist = seed["artist"]
    seed_genres = genres(seed)
    if not seed_genres:
        # An artist nobody tagged: borrow the sound of the closest ones we know.
        # Only what most of their tracks are: a guest's rap tag on one
        # collaboration isn't their sound.
        close = {a for _, a in sorted((c, a) for a, c in related.items())[-4:]}
        counts: dict[str, dict[str, int]] = {}
        tracks: dict[str, int] = {}
        for it in items:
            if it["artist"] in close:
                tracks[it["artist"]] = tracks.get(it["artist"], 0) + 1
                for w in genre_words(it.get("genres") or ""):
                    counts.setdefault(it["artist"], {})[w] = counts.get(it["artist"], {}).get(w, 0) + 1
        for a, ws in counts.items():
            seed_genres |= {w for w, n in ws.items() if n * 2 >= tracks[a]}
    # Loose company too: it ranks last, but beats a list of six.
    floor = 0.1
    seed_year = seed.get("year") or 0
    scored = []
    astray: set[int] = set()     # another mood or genre
    # One of each song: a second copy or a remaster isn't another track.
    seen = {_song_key(seed)}
    for it in items:
        if it["id"] == seed["id"]:
            continue
        if "title" in it:
            key = _song_key(it)
            if not key[1] or key in seen:
                continue                                 # untitled, or already in
            seen.add(key)
        artist = it["artist"]
        a = 0.8 if artist == seed_artist else related.get(artist, 0.0)
        g = _genre_score(seed_genres, genres(it))
        if a == 0 and g < floor and not (heard and it["id"] in sound):
            continue
        y = 0.0
        if seed_year and it.get("year"):
            y = max(0.0, 1 - abs(seed_year - it["year"]) / 15) * 0.15
        if heard and it["id"] in sound:
            vec, moods = sound[it["id"]]
            alike = float(heard[0] @ vec)                # -1..1, against the library's average
            gap = mood_gap(heard[1], moods)              # library standard deviations
            score = (2.0 * alike + 0.8 * a + 0.4 * g + y - MOOD_PULL * gap
                     + WORDS_PULL * about_same(it["id"]) + rng.random() * 0.1)
            off = False
            if gap > MOOD_EDGE:
                score -= 1.0                             # another mood: last, if at all
                off = True
            if seed_genres and genres(it) and g < 0.15:
                score -= GENRE_CLASH                     # tagged, and nothing in common: pop after trap
                off = True
            if _cyrillic(seed) != _cyrillic(it):
                score -= OTHER_TONGUE                    # Бумбокс after XXXTENTACION: another scene
            if off:
                astray.add(it["id"])
            scored.append((score, it["id"], artist))
            continue
        if artist != seed_artist and g < 0.15:
            a *= 0.3            # "listened to by the same people", yet nothing alike
        score = a + 0.8 * g + y + 0.5 * WORDS_PULL * about_same(it["id"]) + rng.random() * 0.2
        if heard:
            score = 0.5 * score - 0.5                    # not heard yet: after those that were
        scored.append((score, it["id"], artist))
    scored.sort(reverse=True)

    picked: list[tuple[int, str]] = []
    score_of = {tid: sc for sc, tid, _ in scored}
    per: dict[str, int] = {}
    # Another mood or genre only to make up a short list: twenty good ones
    # beat forty with Bieber at the end.
    others = [sc for sc, _, art in scored if art != seed_artist]
    floor_sc = others[min(4, len(others) - 1)] - FALL if heard and others else -1e9

    def astray_now(tid: int) -> bool:
        return (tid in astray or score_of[tid] < floor_sc) and len(picked) >= MIN_KEEP

    for _, tid, artist in scored:
        if astray_now(tid):
            continue
        cap = SAME_ARTIST_MAX if artist == seed_artist else PER_ARTIST_MAX
        if per.get(artist, 0) >= cap:
            continue
        per[artist] = per.get(artist, 0) + 1
        picked.append((tid, artist))
        if len(picked) >= limit:
            break
    # Few artists close by: rather more of each than a list of eight.
    if len(picked) < limit:
        taken = {tid for tid, _ in picked}
        for _, tid, artist in scored:
            if len(picked) >= limit:
                break
            if astray_now(tid):
                continue
            if tid not in taken and artist != seed_artist and per.get(artist, 0) < 2 * PER_ARTIST_MAX:
                per[artist] = per.get(artist, 0) + 1
                picked.append((tid, artist))

    if heard:
        return _flow(heard, seed_artist, picked, {tid: sc for sc, tid, _ in scored}, sound)
    # Spread artists out: take the best whose artist isn't the one just before.
    out: list[int] = []
    last = seed_artist
    left = picked
    while left:
        i = next((k for k, (_, art) in enumerate(left) if art != last), 0)
        tid, last = left.pop(i)
        out.append(tid)
    return out


def _flow(start, seed_artist: str, picked: list[tuple[int, str]], score: dict[int, float],
          sound: dict) -> list[int]:
    """The picks as a mix: each next one good in itself and close in sound to
    the one just played, never the same artist twice running if it can be
    helped."""
    out: list[int] = []
    cur, last = start, seed_artist
    left = list(picked)
    while left:
        def worth(p):
            tid, art = p
            near = float(cur[0] @ sound[tid][0]) - 0.3 * mood_gap(cur[1], sound[tid][1]) if tid in sound else 0.0
            return score[tid] + FLOW * near - (5.0 if art == last else 0.0)
        best = max(left, key=worth)
        left.remove(best)
        out.append(best[0])
        last = best[1]
        if best[0] in sound:
            cur = sound[best[0]]
    return out


def likeness(seed_id: int, rows: list[dict], sound: dict | None = None) -> dict[int, float]:
    """How much each track is like `seed_id`, 0..1; no network, for the
    radio. By sound and mood when both have been heard, else by genres (with
    each artist's) and a little by year. Empty when there's nothing to go by."""
    heard = (sound or {}).get(seed_id)
    if heard:
        out = {}
        for tid, (vec, moods) in sound.items():
            if tid != seed_id:
                out[tid] = max(0.0, min(1.0, float(heard[0] @ vec) - 0.6 * mood_gap(heard[1], moods)))
        return out
    items = [{**r, "artist": artist_key(r)} for r in rows]
    by_artist: dict[str, set[str]] = {}
    for it in items:
        by_artist.setdefault(it["artist"], set()).update(genre_words(it.get("genres") or ""))
    seed = next((i for i in items if i["id"] == seed_id), None)
    if not seed:
        return {}
    sg = genre_words(seed.get("genres") or "") | by_artist.get(seed["artist"], set())
    if not sg:
        return {}
    out = {}
    year = seed.get("year") or 0
    for it in items:
        g = _genre_score(sg, genre_words(it.get("genres") or "") | by_artist.get(it["artist"], set()))
        y = max(0.0, 1 - abs(year - it["year"]) / 15) * 0.15 if year and it.get("year") else 0.0
        out[it["id"]] = min(1.0, g + y)
    return out


async def related_artists(catalog, listenbrainz, artist: str, mbid: str | None,
                          library_artists: set[str]) -> dict[str, float]:
    """Library artists close to `artist`: Deezer's related ones 0.9 down to
    0.6 by Deezer's order, theirs 0.4; ListenBrainz's (by MusicBrainz id, a
    longer list) by its score against the top one, up to 0.85."""
    found, lb = await asyncio.gather(
        catalog._artist(artist),
        listenbrainz.get_similar_artists(mbid, limit=100) if mbid else asyncio.sleep(0, []),
        return_exceptions=True)
    out: dict[str, float] = {}
    lb = lb if isinstance(lb, list) else []
    # How strongly, not where in the list: far down it are simply popular
    # artists everyone also plays (REZZ's 62nd is Linkin Park, at a fifth of
    # the top score). Below 30 % of the top they don't count.
    top = max((a.get("score") or 0 for a in lb), default=0)
    for i, a in enumerate(lb):
        name = _norm(a.get("name") or "")
        if name not in library_artists:
            continue
        ratio = (a.get("score") or 0) / top if top else max(0.0, 1 - i / 60)
        if ratio >= 0.3:
            out[name] = max(out.get(name, 0), round(0.85 * ratio ** 0.5, 3))
    if not isinstance(found, dict):
        out.pop(_norm(artist), None)
        return out
    direct = [_norm(a["name"]) for a in found.get("related") or []]
    for i, name in enumerate(direct):
        if name in library_artists:
            out[name] = max(out.get(name, 0), 0.6, 0.9 - i * 0.02)
    # Second hop only through artists we have: they are what this list is made of.
    hops = [a["name"] for a in found.get("related") or [] if _norm(a["name"]) in library_artists][:6]
    results = await asyncio.gather(*(catalog._artist(n) for n in hops), return_exceptions=True)
    for res in results:
        if isinstance(res, dict):
            for a in res.get("related") or []:
                name = _norm(a["name"])
                if name in library_artists and name not in out:
                    out[name] = 0.4
    out.pop(_norm(artist), None)
    return out


def artist_key(row: dict) -> str:
    name = _norm(row.get("albumartist") or "")
    if not name or name in ("various artists", "va"):
        name = _norm(row.get("artist") or "")
    return name
