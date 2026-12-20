"""Releases of a namesake on a Ukrainian artist's Deezer page.

Deezer files releases by the artist's name, so a stranger who calls themselves
the same lands on the same page: "Курган" (Selyuki, Kharkiv) got "Экспонат" and
"Пустырь" from a Russian-language namesake, and they showed up among new
releases. Ukrainian artists do have Russian titles of their own ("Слабость"),
so a title only raises the question. A release is dropped when all of it holds:

  - the artist has titles with letters only Ukrainian uses, and this title has
    letters only Russian uses;
  - no release known to be theirs came out on its label;
  - iTunes, which keeps namesakes apart, knows several artists of exactly this
    name, and the one with this artist's releases doesn't have this one.
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger(__name__)

_RU_ONLY = re.compile(r"[ыэъё]", re.I)
_UA_ONLY = re.compile(r"[іїєґ]", re.I)
_KIND = re.compile(r"\s+-\s+(single|ep)$", re.I)


def norm(s: str | None) -> str:
    return re.sub(r"\W+", " ", _KIND.sub("", s or "").lower()).strip()


def is_russian(title: str | None) -> bool:
    return bool(_RU_ONLY.search(title or "")) and not _UA_ONLY.search(title or "")


def suspects(releases: list[dict]) -> list[dict]:
    """Deezer album rows worth checking; none on a page without Ukrainian titles."""
    if not any(_UA_ONLY.search(r.get("title") or "") for r in releases):
        return []
    return [r for r in releases if is_russian(r.get("title"))]


async def foreign(name: str, releases: list[dict], label_of, itunes) -> set[int]:
    """Ids of the releases that are a namesake's.

    label_of(album_id) → label; itunes(path, params) → result rows. Both raise
    on failure, and the caller decides what an unfinished check means."""
    odd = suspects(releases)
    if not odd:
        return set()
    own = [r for r in releases if _UA_ONLY.search(r.get("title") or "")]
    labels = {norm(await label_of(r["id"])) for r in own[:8]}
    odd = [r for r in odd if norm(await label_of(r["id"])) not in labels]
    if not odd:
        return set()
    rows = await itunes("search", {"term": name, "entity": "musicArtist", "limit": 25})
    same = [r["artistId"] for r in rows if norm(r.get("artistName")) == norm(name) and r.get("artistId")]
    if len(same) < 2:
        return set()
    odd_titles = {norm(r["title"]) for r in odd}
    known = {norm(r["title"]) for r in releases} - odd_titles
    best, best_titles = 0, set()
    for artist_id in same[:5]:
        rows = await itunes("lookup", {"id": artist_id, "entity": "album", "limit": 200})
        titles = {norm(r.get("collectionName")) for r in rows if r.get("collectionName")}
        if len(titles & known) > best:
            best, best_titles = len(titles & known), titles
    if not best:
        return set()     # can't tell which of them this page is about
    out = [r for r in odd if norm(r["title"]) not in best_titles]
    if out:
        # Their labels again, now with every release iTunes confirms: plenty of
        # Ukrainian titles have none of the telling letters ("Чорнодення").
        sure = [r for r in releases if norm(r["title"]) in best_titles]
        labels |= {norm(await label_of(r["id"])) for r in sure[:12]}
        out = [r for r in out if norm(await label_of(r["id"])) not in labels]
    if out:
        logger.info("%s: a namesake's releases left out: %s", name, ", ".join(r["title"] for r in out))
    return {r["id"] for r in out}
