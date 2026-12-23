"""Lyrics sources that need no Soulseek: the file itself and LRCLIB."""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import aiohttp

from lyrics.lrc import Lyrics, parse

logger = logging.getLogger(__name__)

# Lower = preferred when two candidates fit equally well.
SOURCE_ORDER = {"local": 0, "soulseek_sibling": 1, "soulseek": 2, "lrclib": 3}

LRCLIB_URL = "https://lrclib.net/api"
# LRCLIB asks clients to identify themselves; a generic name, no personal details.
_UA = "Groove/1.0 (self-hosted music player)"


@dataclass
class Candidate:
    source: str                    # local | soulseek_sibling | soulseek | lrclib
    lyrics: Lyrics
    raw: str                       # the text as found (LRC or plain)
    ref_duration: float | None     # duration of the release the lyrics were timed to
    ref: str = ""                  # where it came from: path, "peer:remote path", lrclib id
    instrumental: bool = False


# ── Normalisation shared by the matchers ─────────────────────────────────────

_FEAT_RE = re.compile(r"\s*[\(\[]?\s*(feat\.?|ft\.?|featuring|with)\s+[^\)\]]*[\)\]]?", re.I)
# Bracketed tails that name a version, not the song: "(Remastered 2011)",
# "(версія "боса")", "(Club)", "(2003)", "(1)", "[Bonus Track]".
_VERSION_WORDS = (r"remaster|remastered|mono|stereo|version|edit|mix|remix|live|deluxe|bonus|club|dub|"
                  r"radio|extended|instrumental|acoustic|demo|версія|версия|ремікс|ремикс|наживо")
_VERSION_RE = re.compile(
    r"\s*[\(\[][^\(\[\)\]]*(?:" + _VERSION_WORDS + r")[^\)\]]*[\)\]]\s*$"
    r"|\s*[\-–]\s*(?:" + _VERSION_WORDS + r")[^\-–]*$"
    r"|\s*[\(\[]\s*\d{1,4}\s*[\)\]]\s*$",
    re.I,
)
_TRACKNO_RE = re.compile(r"^\s*\d{1,3}\s*[\-.\)]\s*")


def primary_artist(artist: str) -> str:
    a = re.sub(r"\s+-\s+topic\s*$", "", artist or "", flags=re.I)   # YouTube "Artist - Topic"
    a = _FEAT_RE.sub("", a)
    a = re.split(r"\s*(?:,|&|;| x | × | vs\.? | and )\s*", a, maxsplit=1)[0]
    return a.strip()


def clean_title(title: str, artist: str = "") -> str:
    """Title as it would be listed anywhere: no track number, no "Artist - "
    prefix left over from a file name, no feat., no version tail."""
    t = _TRACKNO_RE.sub("", title or "")
    pa = primary_artist(artist)
    if pa and " - " in t:
        head, tail = t.split(" - ", 1)
        if norm(head).startswith(norm(pa)) or norm(head) == norm(artist):
            t = _TRACKNO_RE.sub("", tail)
    t = _FEAT_RE.sub("", t)
    for _ in range(3):                    # "(Club) (2003)" — peel several
        nt = _VERSION_RE.sub("", t).strip()
        if nt == t or not nt:
            break
        t = nt
    return t.strip().strip('"«»').strip()


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9а-яіїєґёыэъ]+", " ", (s or "").lower()).strip()


# Cyrillic names show up transliterated on LRCLIB and in Soulseek paths
# ("Друга ріка" → "Druha Rika", "Druga Rika", "Druha Rıka"...). skel() reduces
# both spellings to one rough Latin skeleton so they compare equal.
_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "h", "ґ": "g", "д": "d", "е": "e", "є": "ie",
    "ж": "zh", "з": "z", "и": "y", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l",
    "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ь": "",
    "ю": "iu", "я": "ia", "ё": "e", "ы": "y", "э": "e", "ъ": "",
}


def translit(s: str) -> str:
    return "".join(_TRANSLIT.get(ch, ch) for ch in (s or "").lower())


def skel(s: str) -> str:
    t = translit(norm(s))
    for a, b in (("shch", "sch"), ("kh", "h"), ("g", "h"), ("w", "v"), ("x", "ks"),
                 ("j", "i"), ("y", "i"), ("ie", "e"), ("ye", "e")):
        t = t.replace(a, b)
    t = re.sub(r"(.)\1+", r"\1", t)   # doubled letters
    return re.sub(r"[^a-z0-9 ]+", "", t).strip()


def names_match(want: str, got: str) -> bool:
    """Same artist/title, allowing extra words on either side and a
    Cyrillic/Latin spelling difference."""
    a, b = norm(want), norm(got)
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    sa, sb = skel(want).replace(" ", ""), skel(got).replace(" ", "")
    return bool(sa and sb) and (sa in sb or sb in sa)


# ── Local: sidecar .lrc and embedded tags ────────────────────────────────────

def _read_text(p: Path) -> str:
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp1251", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def local_candidates(path: str, duration: float | None) -> list[Candidate]:
    out: list[Candidate] = []
    p = Path(path)

    sidecar = p.with_suffix(".lrc")
    if sidecar.is_file():
        try:
            txt = _read_text(sidecar)
            lyr = parse(txt)
            if lyr.has_text:
                out.append(Candidate("local", lyr, txt, duration, str(sidecar)))
        except OSError as exc:
            logger.debug("sidecar read failed %s: %s", sidecar, exc)

    try:
        from mutagen import File as MFile
        f = MFile(str(p))
    except Exception as exc:
        logger.debug("mutagen failed %s: %s", p, exc)
        f = None
    tags = getattr(f, "tags", None) if f is not None else None
    if not tags:
        return out

    texts: list[str] = []
    try:
        if hasattr(tags, "getall"):                      # ID3
            for fr in tags.getall("SYLT"):
                # format 2 = absolute milliseconds
                if getattr(fr, "format", 2) == 2 and fr.text:
                    lines = []
                    for txt, ms in fr.text:
                        m, s = divmod(ms / 1000, 60)
                        lines.append(f"[{int(m):02d}:{s:05.2f}]{txt.strip()}")
                    texts.append("\n".join(lines))
            for fr in tags.getall("USLT"):
                if fr.text:
                    texts.append(str(fr.text))
        elif "\xa9lyr" in tags:                          # MP4
            texts.extend(str(v) for v in tags["\xa9lyr"])
        else:                                            # Vorbis comments (FLAC/OGG/Opus)
            for key in ("syncedlyrics", "lyrics", "unsyncedlyrics"):
                for k in (key, key.upper()):
                    try:
                        vals = tags.get(k)
                    except Exception:
                        vals = None
                    if vals:
                        texts.extend(str(v) for v in vals)
                        break
    except Exception as exc:
        logger.debug("embedded lyrics read failed %s: %s", p, exc)

    for txt in texts:
        lyr = parse(txt)
        if lyr.has_text:
            out.append(Candidate("local", lyr, txt, duration, f"tag:{p.name}"))
    return out


# ── LRCLIB ───────────────────────────────────────────────────────────────────

def _lrclib_candidate(rec: dict) -> Candidate | None:
    synced = rec.get("syncedLyrics") or ""
    plain = rec.get("plainLyrics") or ""
    raw = synced or plain
    ref = f"lrclib:{rec.get('id')}"
    dur = rec.get("duration")
    if rec.get("instrumental"):
        return Candidate("lrclib", Lyrics(), "", dur, ref, instrumental=True)
    if not raw:
        return None
    lyr = parse(raw)
    if not lyr.has_text:
        return None
    return Candidate("lrclib", lyr, raw, float(dur) if dur else None, ref)


def _latin(name: str) -> bool:
    """Written in Latin letters (no Cyrillic, Greek, CJK…)."""
    letters = [c for c in name if c.isalpha()]
    return bool(letters) and all(c.isascii() or "LATIN" in unicodedata.name(c, "") for c in letters)


async def lrclib_candidates(
    session: aiohttp.ClientSession, artist: str, title: str, album: str, duration: float | None,
) -> list[Candidate]:
    """Exact signature lookup first, then a search; every result that names our
    artist and title becomes a candidate (sync.fit picks by duration later)."""
    headers = {"User-Agent": _UA}
    pa, ct = primary_artist(artist), clean_title(title, artist)
    recs: list[dict] = []
    seen: set = set()

    async def _get(url: str, params: dict) -> object:
        try:
            async with session.get(url, params=params, headers=headers,
                                   timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 404:
                    return None
                r.raise_for_status()
                return await r.json()
        except (aiohttp.ClientError, TimeoutError) as exc:
            logger.info("LRCLIB %s failed: %s", url.rsplit("/", 1)[-1], exc)
            return None

    if duration:
        d = await _get(f"{LRCLIB_URL}/get", {
            "artist_name": artist, "track_name": title, "album_name": album or "",
            "duration": int(round(duration)),
        })
        if isinstance(d, dict):
            recs.append(d)

    # Artist + title first; then the title alone, which also finds entries
    # whose artist is spelled differently (transliterated, "The", etc.).
    queries = [{"artist_name": pa, "track_name": ct}, {"q": f"{pa} {ct}"}, {"track_name": ct}]
    if translit(pa) != pa.lower():
        queries.insert(2, {"artist_name": translit(pa), "track_name": ct})

    def _keep(rec: dict) -> bool:
        rt = clean_title(rec.get("trackName", ""))
        if not names_match(ct, rt):
            return False
        if names_match(pa, rec.get("artistName", "")):
            return True
        # The artist written in another alphabet ("Сметана band" / "Smetana
        # band"), same title and the same length to the second: that is it.
        # Two different Latin names are two artists, even at the same length
        # (wes mills's "nintendo 64" got Alex G's words).
        dur = rec.get("duration")
        other = rec.get("artistName", "")
        return bool(duration and dur and abs(dur - duration) <= 1.5 and len(norm(ct)) >= 8
                    and _latin(pa) != _latin(other))

    out: list[Candidate] = []

    def _take(batch: list[dict]) -> None:
        for rec in batch:
            if rec.get("id") in seen:
                continue
            seen.add(rec.get("id"))
            if not _keep(rec):
                continue
            c = _lrclib_candidate(rec)
            if c:
                out.append(c)

    _take(recs)
    for params in queries:
        res = await _get(f"{LRCLIB_URL}/search", params)
        if isinstance(res, list) and res:
            _take(res)
            if out:
                break
    return out
