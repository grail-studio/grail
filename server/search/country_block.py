"""Keep artists from blocked countries out of recommendations.

Russia is always blocked (ALWAYS_BLOCKED, not a setting). More countries can
be added in the server settings (settings.py: blocked_countries, two-letter
codes).

Deezer has no artist country, so it comes from MusicBrainz (Wikidata when
MusicBrainz is away, by the same names, only entries with a MusicBrainz id): one Lucene query
covers ~20 names (`artist:"A" OR artist:"B" …`), and the answer per name is
kept for months in mb_cache, so only never-seen names cost a request. When
MusicBrainz gives a city or region instead of a country (Moscow, Ufa), the
area's "part of" chain is followed up to its country, also cached.

Letters only Ukrainian uses (і ї є ґ) mark a name as not Russian before
any lookup. An artist MusicBrainz doesn't know (small acts, Неором, Женя
Отрадная) is judged by the language of their songs on Deezer: two or more
Cyrillic titles (or one with ы э ъ ё) and not one with і ї є ґ is
Russian-language, hidden too. Letters only Russian uses (ы э ъ ё) decide only when MusicBrainz
doesn't know the artist: a Ukrainian artist can write their name in Russian
(Валентин Стрыкало). Among several MusicBrainz artists with exactly the name, any one from a
blocked country blocks the name: this errs on the side of hiding.
"""
from __future__ import annotations

import asyncio
import logging
import re
import unicodedata

import musicbrainzngs

import search.musicbrainz  # noqa: F401  (sets the MusicBrainz user agent + rate limit)
from database import mb_cache_get, mb_cache_set

logger = logging.getLogger(__name__)



# Built in, on every install; the setting can only add to it.
ALWAYS_BLOCKED = frozenset({"RU"})


def blocked_set() -> set[str]:
    import settings
    return set(ALWAYS_BLOCKED) | settings.blocked_countries()

_BATCH = 15
_CACHE_DAYS = 90
_RU_ONLY = re.compile(r"[ыэъё]", re.I)
_UA_ONLY = re.compile(r"[іїєґ]", re.I)


_GROUP_PREFIX = re.compile(r"^(группа|гурт|band)\s+", re.I)

# Countries that no longer exist: the artist's begin area (where they formed)
# says which country that is today — Leningrad's Кино → Russia.
_FORMER = {"SU", "XU", "CS", "YU", "DD"}


def _key(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "").casefold()
    s = " ".join(re.sub(r"[^\w]+", " ", s).split())
    return _GROUP_PREFIX.sub("", s)


async def _area_country(area_id: str, depth: int = 0) -> str:
    """ISO country of an area, walking "part of" links (city → region → country)."""
    ck = f"area_country:{area_id}"
    cached = mb_cache_get(ck)
    if cached is not None:
        return cached
    country = ""
    try:
        a = (await asyncio.to_thread(musicbrainzngs.get_area_by_id, area_id, includes=["area-rels"]))["area"]
        codes = a.get("iso-3166-1-code-list") or []
        if codes:
            country = codes[0]
        elif depth < 4:
            parent = next((r["area"] for r in a.get("area-relation-list", [])
                           if r.get("type") == "part of" and r.get("direction") == "backward"), None)
            if parent:
                country = await _area_country(parent["id"], depth + 1)
    except Exception as exc:
        logger.info("MB area %s lookup failed: %s", area_id, exc)
        return ""  # not cached: try again next time
    mb_cache_set(ck, country, days=_CACHE_DAYS * 4)
    return country


async def _artist_country(a: dict) -> str:
    """Today's country of a MusicBrainz artist: its own country, else its
    area's, else (for a country that no longer exists, or none) the country
    of the place it began in."""
    country = a.get("country") or ""
    if not country and a.get("area", {}).get("id"):
        country = await _area_country(a["area"]["id"])
    if (not country or country in _FORMER) and a.get("begin-area", {}).get("id"):
        country = await _area_country(a["begin-area"]["id"]) or country
    return country


async def _lookup(names: list[str]) -> dict[str, str]:
    """Countries of the MusicBrainz artists whose name, sort name or an
    alias is exactly one of `names` ("Mumiy Troll" is an alias of
    "Мумий Тролль"): {key: "RU,US" | ""}."""
    terms = []
    for n in names:
        q = _GROUP_PREFIX.sub("", n).replace('"', " ")
        terms += ['artist:"%s"' % q, 'alias:"%s"' % q]
    res = await asyncio.to_thread(musicbrainzngs.search_artists, query=" OR ".join(terms), limit=100)
    found: dict[str, set[str]] = {_key(n): set() for n in names}
    for a in res.get("artist-list", []):
        keys = {_key(a.get("name", "")), _key(a.get("sort-name", ""))}
        keys |= {_key(al.get("alias", "")) for al in a.get("alias-list", [])}
        hits = keys & found.keys()
        if not hits:
            continue
        country = await _artist_country(a)
        if country:
            for k in hits:
                found[k].add(country)
    return {k: ",".join(sorted(v)) for k, v in found.items()}


def _wikidata_countries(names: list[str]) -> dict[str, str]:
    """Countries from Wikidata, for when MusicBrainz is away: entries whose
    label or alias is exactly one of `names` and that have a MusicBrainz
    artist id (P434; so a musician or band, not a namesake), by citizenship
    (P27), country of origin (P495) or where the band was formed (P740).
    {key: "RU,US"} for the names found; names it doesn't know are left out.
    Synchronous; raises when Wikidata doesn't answer."""
    import json
    import urllib.parse
    import urllib.request

    def lit(n: str) -> str:
        return '"' + n.replace("\\", "\\\\").replace('"', '\\"') + '"'
    # Names kept as keys are lower-case; labels are as written: "Little Big".
    labels = {v for n in names for v in (n, n.title(), n.upper()) if v.strip()}
    values = " ".join(f"{lit(n)}@{lang}" for n in sorted(labels) for lang in ("en", "ru", "uk", "mul"))
    query = f"""SELECT ?label ?code WHERE {{
      VALUES ?label {{ {values} }}
      {{ ?item rdfs:label ?label }} UNION {{ ?item skos:altLabel ?label }}
      ?item wdt:P434 [] .
      {{ ?item wdt:P27 ?c }} UNION {{ ?item wdt:P495 ?c }} UNION {{ ?item wdt:P740 ?l . ?l wdt:P17 ?c }}
      ?c wdt:P297 ?code .
    }}"""
    req = urllib.request.Request(
        "https://query.wikidata.org/sparql",
        data=urllib.parse.urlencode({"query": query, "format": "json"}).encode(),
        headers={"User-Agent": "Grail (https://github.com/grail-studio/grail)",
                 "Accept": "application/sparql-results+json",
                 "Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=20) as r:
        rows = json.load(r)["results"]["bindings"]
    found: dict[str, set[str]] = {}
    for row in rows:
        found.setdefault(_key(row["label"]["value"]), set()).add(row["code"]["value"].upper())
    return {k: ",".join(sorted(v)) for k, v in found.items()}


def wikidata_sweep() -> None:
    """Once: what MusicBrainz answered before Wikidata was asked too gets
    Wikidata's countries added (MusicBrainz had only the American Little
    Big). Runs in the background at start; synchronous."""
    import time
    from database import get_conn
    if mb_cache_get("country_sweep:wikidata1") is not None:
        return
    with get_conn() as c:
        rows = c.execute("SELECT key, data_json FROM mb_cache WHERE key LIKE 'artist_country:%'").fetchall()
    cached = {r["key"].split(":", 1)[1]: r["data_json"] for r in rows}
    names = list(cached)
    # Wikidata is slow at times: a batch is tried three times, then in
    # halves, then skipped; where it got to is kept, so a restart goes on
    # from there instead of starting over (or giving up after one timeout).
    start = int(mb_cache_get("country_sweep:wikidata1_at") or 0)
    added = skipped = 0

    def ask(batch: list[str]) -> dict[str, str]:
        nonlocal skipped
        for wait in (0, 10, 30):
            time.sleep(wait)
            try:
                return _wikidata_countries(batch)
            except Exception as exc:
                logger.info("Wikidata sweep: %d names not answered (%s)", len(batch), exc)
        if len(batch) > 1:
            half = len(batch) // 2
            return {**ask(batch[:half]), **ask(batch[half:])}
        skipped += 1
        return {}

    for i in range(start - start % 10, len(names), 10):
        for k, v in ask(names[i:i + 10]).items():
            if k not in cached:
                continue
            joined = ",".join(sorted({x for x in (cached[k] + "," + v).split(",") if x}))
            if joined != cached[k]:
                mb_cache_set(f"artist_country:{k}", joined, days=_CACHE_DAYS)
                added += 1
        mb_cache_set("country_sweep:wikidata1_at", str(i + 10), days=30)
        time.sleep(1)
    mb_cache_set("country_sweep:wikidata1", "done", days=3650)
    logger.info("Wikidata sweep: %d of %d known artists got countries added (%d not answered)",
                added, len(names), skipped)


_pending: dict[str, None] = {}  # ordered: names asked about first are checked first
_worker: asyncio.Task | None = None
_failed_at = 0.0   # when a MusicBrainz lookup last failed


def lookups_work() -> bool:
    """False for two minutes after a MusicBrainz lookup failed: a caller that
    hides names still unchecked shows them then, rather than nothing at all
    while MusicBrainz is down."""
    import time
    return time.monotonic() - _failed_at > 120


_CYRILLIC = re.compile(r"[а-яёіїєґ]", re.I)


def _cached_verdict(name: str) -> bool | None:
    import artist_blocks
    if artist_blocks.is_blocked(name):
        return True         # the admin blocked this one by hand
    countries = blocked_set()
    if _UA_ONLY.search(name) and "UA" not in countries:
        return False
    cached = mb_cache_get(f"artist_country:{_key(name)}")
    if cached is None:
        return None
    if cached:
        return bool(set(cached.split(",")) & countries)
    # MusicBrainz doesn't know the artist: Russian-only letters in the name,
    # else the language of their songs, decide.
    if "RU" not in countries:
        return False
    if _RU_ONLY.search(name):
        return True
    lang = mb_cache_get(f"artist_lang2:{_key(name)}")
    return None if lang is None else lang == "ru"


def _deezer_language(name: str) -> str:
    """"ru" when the Deezer artist of exactly this name has no song or album
    title with Ukrainian-only letters, and two or more Cyrillic ones or one
    with Russian-only letters (Неором's "Люберцы"); "uk" when some title has
    Ukrainian-only letters; "" otherwise (Latin titles, not on Deezer).
    Synchronous."""
    import json
    import urllib.parse
    import urllib.request

    def get(path: str) -> list[dict]:
        with urllib.request.urlopen("https://api.deezer.com" + path, timeout=10) as r:
            return json.load(r).get("data") or []

    key = _key(name)
    artist = next((a for a in get("/search/artist?q=" + urllib.parse.quote(name))
                   if _key(a.get("name", "")) == key), None)
    if not artist:
        return ""
    titles = [t.get("title") or "" for t in get(f"/artist/{artist['id']}/top?limit=50")]
    titles += [a.get("title") or "" for a in get(f"/artist/{artist['id']}/albums?limit=50")]
    cyrillic = sum(bool(re.search(r"[а-яіїєґ]", t, re.I)) for t in titles)
    russian = sum(bool(_RU_ONLY.search(t)) for t in titles)
    ukrainian = sum(bool(_UA_ONLY.search(t)) for t in titles)
    if ukrainian:
        return "uk"
    return "ru" if cyrillic >= 2 or russian else ""


async def _languages(names: list[str]) -> None:
    """Looks up the song language of artists MusicBrainz doesn't know, a few
    at a time; a failed lookup is asked again next time."""
    sem = asyncio.Semaphore(4)

    async def one(n: str) -> None:
        async with sem:
            try:
                lang = await asyncio.to_thread(_deezer_language, n)
            except Exception as exc:
                logger.info("Deezer language lookup for %r failed: %s", n, exc)
                return
            mb_cache_set(f"artist_lang2:{_key(n)}", lang, days=_CACHE_DAYS)

    await asyncio.gather(*(one(n) for n in names))


async def _work() -> None:
    """Resolves queued names in batches, one batch at a time (MusicBrainz
    allows ~1 request/s); stops when the queue is empty."""
    global _failed_at
    import time
    while _pending:
        batch = list(_pending)[:_BATCH]
        try:
            # Names MusicBrainz already answered for are waiting on their language only.
            ask = [n for n in batch if mb_cache_get(f"artist_country:{_key(n)}") is None]
            countries = await _lookup(ask) if ask else {}
            if ask:
                # Wikidata too: MusicBrainz can miss one of several artists of
                # the same name (it knows only the American "Little Big").
                # Either one saying a blocked country hides the name.
                try:
                    more = await asyncio.to_thread(_wikidata_countries, ask)
                except Exception as exc:
                    logger.info("Wikidata country lookup failed: %s", exc)
                    more = {}
                for k, v in more.items():
                    if k in countries or countries.get(k) == "":
                        countries[k] = ",".join(sorted({c for c in (countries.get(k, "") + "," + v).split(",") if c}))
        except Exception as exc:
            logger.warning("MB country lookup failed, asking Wikidata: %s", exc)
            try:
                # Only what Wikidata knows is kept; the rest is asked of
                # MusicBrainz again next time they show up.
                countries = await asyncio.to_thread(_wikidata_countries, ask)
                for n in ask:
                    if _key(n) in countries:
                        mb_cache_set(f"artist_country:{_key(n)}", countries[_key(n)], days=_CACHE_DAYS)
                ask = []
            except Exception as exc2:
                _failed_at = time.monotonic()
                logger.warning("Wikidata country lookup failed too: %s", exc2)
                countries = None  # dropped from the queue; asked again next time they show up
        for n in batch:
            if countries is not None and n in ask:
                mb_cache_set(f"artist_country:{_key(n)}", countries.get(_key(n), ""), days=_CACHE_DAYS)
        if countries is not None:
            await _languages([n for n in batch if _cached_verdict(n) is None])
        for n in batch:
            _pending.pop(n, None)


async def blocked(names: list[str], wait: float = 8.0) -> tuple[set[str], set[str]]:
    """(names from a blocked country, names still unchecked).

    Known names answer at once; unknown ones are looked up in the background
    and waited for up to `wait` seconds; the caller decides what to do with
    names still unchecked then (they are known on a later call)."""
    global _worker, _pending
    if not blocked_set():
        return set(), set()
    names = list(dict.fromkeys(n for n in names if n))
    unknown = [n for n in names if _cached_verdict(n) is None]
    provisional: dict[str, str] = {}
    if unknown:
        # MusicBrainz can take long (it throttles with 503s); meanwhile the
        # language of a Cyrillic name's songs on Deezer, which answers in a
        # second, lets a Ukrainian-singing artist show at once. Not cached:
        # MusicBrainz's country still decides once it answers.
        async def _guess(n: str) -> None:
            try:
                provisional[n] = await asyncio.wait_for(asyncio.to_thread(_deezer_language, n), timeout=max(1.0, wait - 0.5))
            except Exception:
                pass
        guesses = [asyncio.ensure_future(_guess(n)) for n in unknown if _CYRILLIC.search(n)]
        # Ahead of the background backlog (new-release scans queue hundreds
        # of names): someone is waiting for these.
        _pending = {**dict.fromkeys(unknown), **{k: None for k in _pending if k not in unknown}}
        if _worker is None or _worker.done():
            _worker = asyncio.ensure_future(_work())
        # Wait for these names only, not for the whole queue to drain.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while loop.time() < deadline and any(n in _pending and provisional.get(n) != "uk" for n in unknown):
            await asyncio.sleep(0.2)
        for g in guesses:
            g.cancel()
    verdicts = {n: _cached_verdict(n) for n in names}
    verdicts = {n: (False if v is None and provisional.get(n) == "uk" else v) for n, v in verdicts.items()}
    # Not looked up yet: Russian-only letters hide the name meanwhile; once
    # MusicBrainz answers, its country decides.
    if "RU" in blocked_set():
        verdicts = {n: (True if v is None and _RU_ONLY.search(n) else v) for n, v in verdicts.items()}
    return {n for n, v in verdicts.items() if v}, {n for n, v in verdicts.items() if v is None}


async def hidden_names(names: list[str], wait: float = 8.0) -> set[str]:
    """Names to leave out of what is shown: from a blocked country, and also
    Cyrillic ones not checked yet after `wait` (they show up once checked),
    even while MusicBrainz and Wikidata are both away: Russia stays out in
    any case. Ukrainian-singing artists show at once (blocked() asks Deezer).
    Latin names not checked yet stay."""
    hidden, unchecked = await blocked(names, wait=wait)
    return hidden | {n for n in unchecked if re.search(r"[а-яёіїєґ]", n, re.I)}


def split_artists(name: str) -> list[str]:
    """"A feat. B" → the name itself, A and B, so a blocked artist featured
    on a track is caught too. Only explicit "feat." splits: "&", "," and "+"
    are often part of one name (Earth, Wind & Fire), and each word looked up
    on its own would hide innocent artists."""
    parts = re.split(r"\s*\(?\b(?:feat\.?|ft\.|featuring)\s+", name or "", flags=re.I)
    parts = [p.strip(" )") for p in parts]
    return list(dict.fromkeys([(name or "").strip()] + [p for p in parts if p]))


async def any_blocked(*names: str, wait: float = 30.0) -> str | None:
    """The first of these artists (each split into its featured artists)
    from a blocked country, or None. Used on downloads: a name still
    unchecked after `wait` counts as not blocked."""
    found = [a for n in names if n for a in split_artists(n)]
    if not found:
        return None
    hidden, _ = await blocked(found, wait=wait)
    return next((n for n in found if n in hidden), None)


_memo: dict[str, tuple[float, bool | None]] = {}


def _verdict_soon(name: str) -> bool | None:
    """_cached_verdict, kept a minute: a library listing asks about the same
    few hundred names at once."""
    import time
    hit = _memo.get(name)
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    if len(_memo) > 5000:
        _memo.clear()
    v = _cached_verdict(name)
    _memo[name] = (time.monotonic(), v)
    return v


def track_blocked(*names: str | None) -> bool:
    """Is any of these artists (each split into its featured artists) known
    to be from a blocked country? Synchronous, from what's already been looked
    up: for tracks already in the library, which are never played. A name not
    looked up yet passes; the admin page's check looks the library up."""
    try:
        return any(_verdict_soon(p) for n in names if n for p in split_artists(n))
    except Exception:
        logger.debug("Country check failed", exc_info=True)   # no database: nothing known
        return False


def blocked_ids(rows: list[dict]) -> set[int]:
    """Ids of library rows ({id, artist, albumartist}) by a blocked artist."""
    memo: dict[str, bool] = {}
    out = set()
    for r in rows:
        for n in {r.get("artist") or "", r.get("albumartist") or ""}:
            if n and memo.setdefault(n, track_blocked(n)):
                out.add(r["id"])
                break
    return out
