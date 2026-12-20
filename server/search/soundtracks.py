"""Searching the catalog for soundtracks: "supernatural ost".

Deezer takes "ost" for one more word of a title, and the albums themselves are
called "(Original Motion Picture Soundtrack)", "(Original Score)" or "(Music
Inspired by the TV Series)". So the word is taken out of the query, the rest is
asked for in the ways soundtracks are really named, and the answers are put in
order: soundtracks of exactly that first.
"""
from __future__ import annotations

import re

_ASKED = re.compile(
    r"\b(?:the\s+)?(?:original\s+)?(?:(?:motion\s+picture|movie|film|game|video\s+game|television|tv|series)\s+)?"
    r"(?:ost|o\.s\.t\.?|soundtracks?|sound\s+tracks?)(?!\w)"
    r"|\b(?:оригінальн\w+\s+)?(?:саунд\s?-?тр[еэ]к\w*|ост)\b", re.I)
_NAMED = re.compile(
    r"\bost\b|sound\s?track|\bscore\b|саунд\s?-?тр[еэ]к"
    r"|\bmusic\s+(?:from|inspired|of)\b|\bsongs\s+from\b|\binspired\s+by\b", re.I)
_SMALL = frozenset({"the", "a", "an", "of", "and", "from", "to", "in"})
_VARIOUS = frozenset({
    "various", "various artists", "varios artistas", "varios", "artisti vari", "verschiedene interpreten",
    "multi interprètes", "multi interpretes", "різні виконавці", "va", "v a",
})


def _words(s: str | None) -> list[str]:
    return re.findall(r"\w+", (s or "").lower().replace("'", "").replace("’", ""))


def subject(query: str) -> str | None:
    """What the soundtrack is of ("supernatural ost" → "supernatural"); None
    when the query doesn't ask for a soundtrack, or names nothing else."""
    if not _ASKED.search(query):
        return None
    rest = " ".join(_ASKED.sub(" ", query).split()).strip(" -–—:,()[]")
    return rest if _words(rest) else None


def queries(query: str, of: str) -> list[str]:
    return [f"{of} soundtrack", f"{of} original soundtrack", f"{of} original score", query]


def order(of: str, answers: list[list[dict]]) -> list[dict]:
    """The answers (Deezer album rows, one list per query) as one list without
    repeats: soundtracks of `of`, singles after the albums; then the rest."""
    wanted = [w for w in _words(of) if w not in _SMALL] or _words(of)
    rows: dict[int, dict] = {}
    for answer in answers:
        for a in answer:
            if a.get("id") and a.get("title"):
                rows.setdefault(a["id"], a)

    def place(a: dict) -> int:
        title = _words(a["title"])
        if not _NAMED.search(a["title"]):
            return 3
        if all(w in title for w in wanted):
            return 1 if a.get("record_type") == "single" else 0
        everything = title + _words((a.get("artist") or {}).get("name"))
        return 2 if all(w in everything for w in wanted) else 3

    return sorted(rows.values(), key=place)


def is_various(artist: str | None) -> bool:
    """"Various Artists" is nobody's name: people don't file music under it."""
    return " ".join(_words(artist)) in _VARIOUS
