"""A song outlives its file.

A track leaves the library and comes back as another file: a better copy
replaces a worse one, a retag moves it to another folder, someone deletes
it and gets it again. Each time the library gives it a new id, and
everything kept by id (likes, plays, playlists, who added it) would stay
with the old one. So when a track goes, what song it was is written down
(gone_tracks), with its likes and playlist places; when a track arrives
that is the same song, all of it moves over.

The same song: the same MusicBrainz recording when both have a real one;
else the same lead artist and title once "(Remastered 2017)", "feat. …",
"[Explicit]" and the like are set aside, and lengths within a few seconds
(a live take or an extended mix is another song).
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
import unicodedata
from pathlib import Path

logger = logging.getLogger(__name__)

_LENGTH_SLACK = 4.0           # seconds
_KEEP_DAYS = 365              # a track gone longer than this is forgotten

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gone_tracks (
    old_id INTEGER PRIMARY KEY,
    song TEXT NOT NULL,
    recording TEXT,
    length REAL,
    kept TEXT,          -- JSON {likes: [[user, at]], liked: at, playlists: [[playlist, position, at]]}
    gone_at REAL NOT NULL
)"""
_INDEX = "CREATE INDEX IF NOT EXISTS gone_tracks_song ON gone_tracks(song)"

_NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*\b(remaster(ed)?|explicit|clean|radio edit|single version|album version|mono|stereo|"
    r"deluxe|bonus|\d{4} version|version \d{4})\b[^\)\]]*[\)\]]"
    r"|\s*-\s*(\d{4}\s*)?remaster(ed)?(\s*\d{4})?(\s*version)?\s*$"
    r"|\s*[\(\[]\s*(feat|ft|featuring|with)\.?\s[^\)\]]*[\)\]]"
    r"|\s+(feat|ft|featuring)\.?\s.*$", re.I)
_LEAD = re.compile(r"\s+(?:&|and|x|×|feat\.?|featuring|ft\.?|with|vs\.?)\s+|\s*[,;/]\s*", re.I)


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").casefold()
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", s).strip()


def song_of(artist: str | None, title: str | None) -> str:
    """'steve miller band|fly like an eagle' for "Fly Like An Eagle
    (Remastered 2017)" by Steve Miller Band."""
    lead = _LEAD.split(artist or "", 1)[0]
    t = title or ""
    for _ in range(3):
        t2 = _NOISE.sub("", t)
        if t2 == t:
            break
        t = t2
    return f"{_fold(lead)}|{_fold(t)}"


def _real(recording: str | None) -> str | None:
    """A MusicBrainz recording id, not a stand-in ("12345@deezer")."""
    r = (recording or "").strip()
    return r if len(r) == 36 and "@" not in r else None


def _beets(db_path=None) -> sqlite3.Connection:
    import config
    conn = sqlite3.connect(str(db_path or config.config.beets.db_path), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def forget(item_id: int, db_path=None) -> None:
    """Before a track leaves the library: write down what song it was, and
    the likes and playlist places that would otherwise go with it."""
    from database import get_conn
    try:
        conn = _beets(db_path)
        try:
            r = conn.execute("SELECT artist, albumartist, title, length, mb_trackid FROM items WHERE id = ?",
                             (item_id,)).fetchone()
        finally:
            conn.close()
        if not r or not (r["title"] or "").strip():
            return
        with get_conn() as mm:
            mm.execute(_SCHEMA)
            mm.execute(_INDEX)
            kept = {
                "likes": [[x["user_id"], x["liked_at"]] for x in mm.execute(
                    "SELECT user_id, liked_at FROM user_likes WHERE beets_id = ?", (item_id,))],
                "liked": next((x["liked_at"] for x in mm.execute(
                    "SELECT liked_at FROM liked_tracks WHERE beets_id = ?", (item_id,))), None),
                "playlists": [[x["playlist_id"], x["position"], x["added_at"]] for x in mm.execute(
                    "SELECT playlist_id, position, added_at FROM playlist_tracks WHERE beets_id = ?", (item_id,))],
            }
            mm.execute("INSERT OR REPLACE INTO gone_tracks VALUES (?,?,?,?,?,?)",
                       (item_id, song_of(r["artist"] or r["albumartist"], r["title"]), _real(r["mb_trackid"]),
                        r["length"] or None, json.dumps(kept), time.time()))
    except Exception:
        logger.warning("Couldn't note what song track %s was", item_id, exc_info=True)


def carry(ids, db_path=None) -> dict[int, int]:
    """Tracks just added: when one is a song that left the library, its
    likes, plays, playlist places and owner move to it. {old: new}."""
    from database import get_conn
    moved: dict[int, int] = {}
    ids = [i for i in ids if i]
    if not ids:
        return moved
    try:
        conn = _beets(db_path)
        try:
            rows = conn.execute(f"SELECT id, artist, albumartist, title, length, mb_trackid FROM items "
                                f"WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
        finally:
            conn.close()
        with get_conn() as mm:
            mm.execute(_SCHEMA)
            mm.execute(_INDEX)
            mm.execute("DELETE FROM gone_tracks WHERE gone_at < ?", (time.time() - _KEEP_DAYS * 86400,))
            for r in rows:
                new = r["id"]
                song = song_of(r["artist"] or r["albumartist"], r["title"])
                rec = _real(r["mb_trackid"])
                old = None
                for g in mm.execute("SELECT old_id, recording, length, kept FROM gone_tracks WHERE song = ? "
                                    "AND old_id != ? ORDER BY gone_at DESC", (song, new)).fetchall():
                    if rec and g["recording"]:
                        if rec != g["recording"]:
                            continue
                    elif r["length"] and g["length"] and abs(r["length"] - g["length"]) > _LENGTH_SLACK:
                        continue
                    old = g
                    break
                if old is None:
                    continue
                _move(mm, old["old_id"], new, json.loads(old["kept"] or "{}"))
                mm.execute("DELETE FROM gone_tracks WHERE old_id = ?", (old["old_id"],))
                moved[old["old_id"]] = new
    except Exception:
        logger.warning("Couldn't carry likes and plays over to new tracks", exc_info=True)
    if moved:
        logger.info("Same songs as before, likes and plays carried over: %s", moved)
    return moved


def _move(mm, old: int, new: int, kept: dict) -> None:
    tables = {r["name"] for r in mm.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "listens" in tables:
        mm.execute("UPDATE listens SET track_id = ? WHERE track_id = ?", (new, old))
    if "synced_plays" in tables:
        mm.execute("UPDATE synced_plays SET beets_id = ? WHERE beets_id = ?", (new, old))
    # Likes and playlist places: those still under the old id (a move that
    # deleted nothing) and those written down when it went.
    for x in mm.execute("SELECT user_id, liked_at FROM user_likes WHERE beets_id = ?", (old,)).fetchall():
        kept.setdefault("likes", []).append([x["user_id"], x["liked_at"]])
    mm.execute("DELETE FROM user_likes WHERE beets_id = ?", (old,))
    for user, at in kept.get("likes") or []:
        mm.execute("INSERT OR IGNORE INTO user_likes (user_id, beets_id, liked_at) VALUES (?,?,?)", (user, new, at))
    if kept.get("liked"):
        mm.execute("INSERT OR IGNORE INTO liked_tracks (beets_id, liked_at) VALUES (?,?)", (new, kept["liked"]))
    mm.execute("UPDATE OR IGNORE liked_tracks SET beets_id = ? WHERE beets_id = ?", (new, old))
    mm.execute("UPDATE playlist_tracks SET beets_id = ? WHERE beets_id = ?", (new, old))
    have = {x["playlist_id"] for x in mm.execute("SELECT playlist_id FROM playlist_tracks WHERE beets_id = ?", (new,))}
    alive = {x["id"] for x in mm.execute("SELECT id FROM playlists")}
    for pl, pos, at in kept.get("playlists") or []:
        if pl in alive and pl not in have:
            mm.execute("UPDATE playlist_tracks SET position = position + 1 WHERE playlist_id = ? AND position >= ?",
                       (pl, pos))
            mm.execute("INSERT INTO playlist_tracks (playlist_id, beets_id, position, added_at) VALUES (?,?,?,?)",
                       (pl, new, pos, at))
            have.add(pl)
    if not mm.execute("SELECT 1 FROM track_owner WHERE beets_id = ?", (new,)).fetchone():
        mm.execute("UPDATE track_owner SET beets_id = ? WHERE beets_id = ?", (new, old))
    if "track_facts" in tables:
        mm.execute("DELETE FROM track_facts WHERE track_id IN (?, ?)", (old, new))
