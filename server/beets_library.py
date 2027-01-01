from __future__ import annotations

import json
import logging
import re
import os
import sqlite3
import time
import unicodedata
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from config import config

logger = logging.getLogger(__name__)


def _fold(s: str | None) -> str:
    """Lowercase, no diacritics, punctuation to spaces: "Yoü & I" -> "you and i"."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("&", " and ")
    return " ".join(re.sub(r"[^\w]+", " ", s).split())


def _base_title(s: str | None) -> str:
    """Title without bracketed notes or a " - Remastered 2011" style tail."""
    base = _fold(re.split(r"\s[-–—]\s", re.sub(r"[(\[][^)\]]*[)\]]", " ", s or ""))[0])
    return base or _fold(s)


def _artist_overlap(want: str, have: str | None) -> bool:
    """Whole-word containment either way, so "Muse" doesn't match "Museum"."""
    have = _fold(have)
    return bool(have) and (f" {want} " in f" {have} " or f" {have} " in f" {want} ")


def _high(conn) -> int:
    """The highest track id ever given out. SQLite gives a new row the
    highest id there is + 1, so deleting the newest track handed its id to
    the next one: phones keep covers, likes, plays and saved files by id, and
    showed the deleted track's cover on the new one. Kept in the library's
    own database, set to today's highest the first time."""
    conn.execute("CREATE TABLE IF NOT EXISTS grail_ids (k TEXT PRIMARY KEY, high INTEGER)")
    row = conn.execute("SELECT high FROM grail_ids WHERE k = 'items'").fetchone()
    if row is None:
        top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM items").fetchone()[0]
        conn.execute("INSERT INTO grail_ids VALUES ('items', ?)", (top,))
        conn.commit()
        return top
    return row[0]


def note_ids(db_path: Path | None = None) -> None:
    """Remember today's highest id (at start, before anything is deleted)."""
    conn = sqlite3.connect(str(db_path or config.beets.db_path))
    try:
        top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM items").fetchone()[0]
        if top > _high(conn):
            conn.execute("UPDATE grail_ids SET high = ? WHERE k = 'items'", (top,))
            conn.commit()
    finally:
        conn.close()


def fresh_ids(ids, db_path: Path | None = None) -> dict[int, int]:
    """Tracks just added that got an id given out before: moved to new ones
    (their extra attributes too). {old: new} for those moved."""
    moved: dict[int, int] = {}
    conn = sqlite3.connect(str(db_path or config.beets.db_path))
    try:
        high = _high(conn)
        for old in sorted(i for i in ids if i):
            if old <= high:
                high += 1
                conn.execute("UPDATE items SET id = ? WHERE id = ?", (high, old))
                conn.execute("UPDATE item_attributes SET entity_id = ? WHERE entity_id = ?", (high, old))
                moved[old] = high
            else:
                high = old
        conn.execute("UPDATE grail_ids SET high = ? WHERE k = 'items'", (high,))
        conn.commit()
    finally:
        conn.close()
    if moved:
        logger.info("New tracks given fresh ids (theirs were used before): %s", moved)
    import song_keys
    song_keys.carry([moved.get(i, i) for i in ids if i], db_path)
    return moved


def add_file_to_db(file_path: Path, db_path: Path | None = None) -> bool:
    """Add a single audio file to the beets SQLite DB using existing tags.

    Tries beets Python API first, falls back to direct SQLite insert.
    Returns True if the file was added, False if it was already present or failed.
    """
    db_path = db_path or config.beets.db_path

    # Try beets Python API
    try:
        from beets.library import Library as _BLib, Item as _BItem
        lib = _BLib(str(db_path))
        # Check if already in library
        existing = list(lib.items(f'path:"{file_path}"'))
        if existing:
            try:
                lib.close()
            except Exception:
                pass
            return False
        note_ids(db_path)
        item = _BItem.from_path(str(file_path))
        lib.add(item)
        try:
            lib.close()
        except Exception:
            pass
        fresh_ids([item.id], db_path)
        return True
    except Exception as e:
        logger.debug("beets API add_file failed for %s: %s", file_path.name, e)

    # Fallback: direct SQLite INSERT
    try:
        from mutagen import File as _MF
        mf = _MF(str(file_path), easy=True)
        tags = dict(mf.tags or {}) if mf else {}

        def _t(key, default=""):
            v = tags.get(key) or tags.get(key.upper()) or tags.get(key.lower())
            if isinstance(v, (list, tuple)):
                v = v[0] if v else default
            return str(v).strip() if v else default

        note_ids(db_path)
        conn = sqlite3.connect(str(db_path))
        # Skip if already present
        existing = conn.execute("SELECT id FROM items WHERE path = ?",
                                (str(file_path).encode("utf-8"),)).fetchone()
        if existing:
            conn.close()
            return False

        now = time.time()
        try:
            year = int((_t("date") or _t("year") or "0")[:4])
        except ValueError:
            year = None
        try:
            track = int((_t("tracknumber") or "0").split("/")[0])
        except ValueError:
            track = None

        conn.execute(
            """INSERT OR IGNORE INTO items
               (path, title, artist, albumartist, album, year, track,
                genre, format, bitrate, length, samplerate, added, mtime)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                str(file_path).encode("utf-8"),
                _t("title") or file_path.stem,
                _t("artist"), _t("albumartist") or _t("artist"),
                _t("album"),
                year, track, _t("genre"),
                file_path.suffix.lstrip(".").upper(),
                int(getattr(mf.info, "bitrate", 0) or 0) if mf else 0,
                float(getattr(mf.info, "length", 0) or 0) if mf else 0,
                int(getattr(mf.info, "sample_rate", 0) or 0) if mf else 0,
                now, file_path.stat().st_mtime,
            ),
        )
        new_id = conn.execute("SELECT id FROM items WHERE path = ?", (str(file_path).encode("utf-8"),)).fetchone()
        conn.commit()
        conn.close()
        if new_id:
            fresh_ids([new_id[0]], db_path)
        return True
    except Exception as e:
        logger.warning("Direct SQLite add_file failed for %s: %s", file_path.name, e)
        return False


def remove_item_by_path(path: Path | str, db_path: Path | None = None) -> bool:
    """Delete any item row for this exact path, plus its flex attributes.

    Used when a file is moved/renamed in place (retagging, reorganizing) —
    without this, the old row (now pointing at a path that no longer
    exists) lingers forever alongside the new row for the file's new
    location, showing up as a duplicate in the library."""
    db_path = db_path or config.beets.db_path
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT id FROM items WHERE path = ?", (str(path).encode("utf-8"),)
    ).fetchone()
    if not row:
        conn.close()
        return False
    item_id = row[0]
    import song_keys
    song_keys.forget(item_id, db_path)
    conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    conn.execute("DELETE FROM item_attributes WHERE entity_id = ?", (item_id,))
    conn.commit()
    conn.close()
    return True


def get_item_id(path: Path | str, db_path: Path | None = None) -> int | None:
    db_path = db_path or config.beets.db_path
    conn = sqlite3.connect(str(db_path))
    row = conn.execute(
        "SELECT id FROM items WHERE path = ?", (str(path).encode("utf-8"),)
    ).fetchone()
    conn.close()
    return row[0] if row else None


def set_item_quality(item_id: int, verdict: str, cutoff_hz: int, db_path: Path | None = None) -> None:
    """Store a spectral-quality verdict for an item in beets' flex-attribute table."""
    db_path = db_path or config.beets.db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO item_attributes (entity_id, key, value) VALUES (?, 'quality_verdict', ?)",
        (item_id, verdict),
    )
    conn.execute(
        "INSERT INTO item_attributes (entity_id, key, value) VALUES (?, 'quality_cutoff_hz', ?)",
        (item_id, str(cutoff_hz)),
    )
    conn.commit()
    conn.close()


def set_item_artist_credit(item_id: int, artists: list[dict], db_path: Path | None = None) -> None:
    """Store the real per-collaborator artist credit (name + MBID each) for
    a track — e.g. [{"name": "Bones", "mbid": "..."}, {"name": "Eddy Baker",
    "mbid": "..."}] for a "Bones & Eddy Baker" recording. Sourced from
    AcoustID/MusicBrainz's own recording artist-credit (fingerprint_identify
    in metadata/postprocess.py), never guessed from splitting a display
    string. Lets the UI render one accurate clickable link per artist
    instead of one link for a blended "Bones & Eddy Baker" string."""
    if not artists:
        return
    db_path = db_path or config.beets.db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO item_attributes (entity_id, key, value) VALUES (?, 'artist_credit_json', ?)",
        (item_id, json.dumps(artists)),
    )
    conn.commit()
    conn.close()


def set_title_locked(item_id: int, db_path: Path | None = None) -> None:
    """Mark an item's title as manually verified — canonical-resolution
    backfills must never re-resolve/overwrite it again. Found necessary
    because AcoustID has been observed to reproducibly (not just
    occasionally) return the wrong recording for a handful of specific
    files — a plain re-run would otherwise silently reintroduce the same
    wrong title every time."""
    db_path = db_path or config.beets.db_path
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO item_attributes (entity_id, key, value) VALUES (?, 'title_locked', '1')",
        (item_id,),
    )
    conn.commit()
    conn.close()


def get_locked_paths(db_path: Path | None = None) -> set[str]:
    """Paths whose title must not be re-resolved by a backfill run (see
    `set_title_locked`)."""
    db_path = db_path or config.beets.db_path
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        "SELECT i.path FROM items i JOIN item_attributes a ON a.entity_id = i.id "
        "WHERE a.key = 'title_locked' AND a.value = '1'"
    ).fetchall()
    conn.close()
    return {r[0].decode("utf-8") if isinstance(r[0], bytes) else r[0] for r in rows}


def _get_quality_map(conn: sqlite3.Connection, item_ids: list[int]) -> dict[int, dict[str, Any]]:
    """Despite the name (kept to avoid touching every call site), this now
    batches every flex-attribute this module reads for display, not just
    quality — including 'artist_credit_json' — so every caller gets it for
    free without a second per-item query."""
    if not item_ids:
        return {}
    placeholders = ",".join("?" * len(item_ids))
    rows = conn.execute(
        f"""SELECT entity_id, key, value FROM item_attributes
            WHERE entity_id IN ({placeholders})
            AND key IN ('quality_verdict', 'quality_cutoff_hz', 'artist_credit_json')""",
        item_ids,
    ).fetchall()
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(r["entity_id"], {})[r["key"]] = r["value"]
    return out


def album_artist_in_library(album: str, *artists: str) -> str:
    """The album artist this album is already filed under, when the library
    has the album by an overlapping artist: "Fred again.." for a new track
    tagged "Fred again." or "LATIN MAFIA". One album then stays one card and
    one folder instead of splitting on how a source spelled the artist.
    Empty when the album isn't in the library."""
    want = _base_title(album)
    names = [_fold(a) for a in artists if _fold(a)]
    if not want or not names:
        return ""
    with _conn() as conn:
        rows = conn.execute("SELECT album, albumartist, artist FROM items WHERE album != ''").fetchall()
    count: dict[str, int] = {}
    for r in rows:
        aa = _decode(r["albumartist"])
        if not aa or _base_title(r["album"]) != want:
            continue
        if any(_artist_overlap(n, aa) or _artist_overlap(n, r["artist"]) for n in names):
            count[aa] = count.get(aa, 0) + 1
    return max(count, key=count.get) if count else ""


@contextmanager
def _conn():
    db = config.beets.db_path
    conn = sqlite3.connect(str(db), check_same_thread=False, timeout=5)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _decode(raw) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw or "")


def _cover_cache_key(path: str) -> int:
    try:
        return int(Path(path).stat().st_mtime)
    except OSError:
        return 0


def _parse_artist_credit(raw) -> list[dict]:
    """Decode the 'artist_credit_json' flex attribute — a real per-collaborator
    [{"name", "mbid"}, ...] list, see set_item_artist_credit(). Additive:
    the scalar "artist" string is untouched, this just gives the frontend
    the option to render one clickable link per artist when present."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return data if isinstance(data, list) else []


_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:,|&|\bfeat\.?\b|\bfeaturing\b|\bft\.?\b|\bwith\b|\bx\b)\s*",
    re.IGNORECASE,
)


_FEAT_SPLIT_RE = re.compile(r"\s*(?:\bfeat\.?|\bfeaturing\b|\bft\.?)\s*", re.IGNORECASE)


def _split_artist_names(raw: str) -> list[str]:
    """Best-effort split of a collab albumartist string ("Bicep & Hammer",
    "Курган feat Agregat") into individual names — used only as a fallback
    in get_artists()/get_albums_by_artist() for tracks with no per-track
    MusicBrainz artist_credit_json (the real, unambiguous per-collaborator
    data — see _parse_artist_credit). Risks incorrectly splitting a duo/band
    whose own name happens to contain one of these connectors (e.g. "Simon &
    Garfunkel"); accepted since these separators overwhelmingly mark real
    collabs in practice, and this path is only reached when no better data
    is available."""
    if not raw:
        return []
    import artist_acts
    if artist_acts.is_act(raw):
        return [raw.strip()]
    out: list[str] = []
    # "feat." first: "Курган & Agregat feat. X" keeps the band whole when it is one.
    for piece in _FEAT_SPLIT_RE.split(raw):
        piece = piece.strip()
        if not piece:
            continue
        parts = [p.strip() for p in _ARTIST_SPLIT_RE.split(piece) if p.strip()]
        # "Hayes & Y" is one duo: a part of one or two letters isn't an artist.
        if artist_acts.is_act(piece) or (len(parts) > 1 and any(len(re.sub(r"\W", "", p)) < 3 for p in parts)):
            out.append(piece)
        else:
            out += parts
    return out or [raw.strip()]


def _maybe_acts(raw: str) -> list[str]:
    """The parts of a credit that could be a band's own name ("A & B"), to
    ask about (artist_acts.check_later)."""
    pieces = [p.strip() for p in _FEAT_SPLIT_RE.split(raw or "") if p.strip()]
    return [p for p in pieces if len(_ARTIST_SPLIT_RE.split(p)) > 1]


def _blocked(*names: str | None) -> bool:
    from search import country_block
    return country_block.track_blocked(*names)


def _item_to_dict(row: sqlite3.Row, quality: dict[str, Any] | None = None) -> dict[str, Any]:
    d = dict(row)
    path = _decode(d.get("path", ""))
    artpath = _decode(d.get("artpath", ""))
    item_id = d["id"]
    fmt = (d.get("format") or "").upper()
    bitrate_bps = d.get("bitrate") or 0
    quality = quality or {}
    cutoff_hz = quality.get("quality_cutoff_hz")
    from loudness import gain_for_player
    gain_db, peak = gain_for_player(d.get("rg_track_gain"), d.get("rg_track_peak"))
    return {
        "id": item_id,
        "title": d.get("title") or "",
        "artist": d.get("artist") or d.get("albumartist") or "",
        "artists": _parse_artist_credit(quality.get("artist_credit_json")),
        "albumartist": d.get("albumartist") or "",
        "album": d.get("album") or "",
        "year": d.get("year"),
        "added": d.get("added"),
        "track": d.get("track"),
        "disc": d.get("disc"),
        "genre": d.get("genre") or "",
        "label": d.get("label") or "",
        "duration": int(d.get("length") or 0),
        "bitrate": bitrate_bps,
        "bitRate": round(bitrate_bps / 1000) if bitrate_bps else None,
        "format": fmt,
        "suffix": fmt.lower(),
        "samplerate": d.get("samplerate"),
        "bitdepth": d.get("bitdepth"),
        "channels": d.get("channels"),
        "path": path,
        "artpath": artpath,
        # Live filesystem mtime (not the DB's mtime column, which is only
        # set at insert time and goes stale the moment a cover gets embedded
        # later without a re-insert) as a cache-buster: /api/cover has a 24h
        # Cache-Control, so a file whose art changes after the browser
        # already cached a placeholder/old response needs a new URL to ever
        # be re-fetched — a plain reload won't do it.
        "cover_url": f"/api/cover/{item_id}?v={_cover_cache_key(path)}",
        "mb_trackid": d.get("mb_trackid") or "",
        "mb_albumid": d.get("mb_albumid") or "",
        # By an artist from a blocked country: shown with a sign, never played.
        "blocked": _blocked(d.get("artist"), d.get("albumartist")),
        "album_id": d.get("album_id"),
        "quality_verdict": quality.get("quality_verdict"),
        "quality_cutoff_hz": int(cutoff_hz) if cutoff_hz is not None else None,
        # Loudness levelling (loudness.py): add gain_db to reach the same loudness; peak keeps it from clipping.
        "gain_db": gain_db,
        "peak": peak,
    }


def _album_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    artpath = _decode(d.get("artpath", ""))
    album_id = d["id"]
    return {
        "id": album_id,
        "title": d.get("album") or "",
        "name": d.get("album") or "",
        "artist": d.get("albumartist") or d.get("artist") or "",
        "year": d.get("year"),
        "genre": d.get("genre") or "",
        "label": d.get("label") or "",
        "songCount": d.get("_song_count", 0),
        "artpath": artpath,
        "cover_url": f"/api/cover/album/{album_id}?v={_cover_cache_key(artpath)}",
        "mb_albumid": d.get("mb_albumid") or "",
    }


def _virtual_album_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Album derived from items table grouping (no albums table entry)."""
    d = dict(row)
    album_id = d["id"]  # MIN(id) of tracks in this album
    track_path = _decode(d.get("path", ""))
    return {
        "id": album_id,
        "title": d.get("album") or "",
        "name": d.get("album") or "",
        "artist": d.get("albumartist") or "",
        "year": d.get("year"),
        "genre": "",
        "label": "",
        "songCount": d.get("_song_count", 0),
        "artpath": None,
        "cover_url": f"/api/cover/{album_id}?v={_cover_cache_key(track_path)}",  # use first track's embedded cover
        "mb_albumid": "",
    }


class BeetsLibrary:
    def is_available(self) -> bool:
        try:
            db = config.beets.db_path
            if not db.exists():
                return False
            with _conn() as conn:
                conn.execute("SELECT 1 FROM items LIMIT 1")
            return True
        except Exception:
            return False

    def get_song(self, item_id: int) -> dict | None:
        with _conn() as conn:
            row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return None
            quality = _get_quality_map(conn, [item_id]).get(item_id, {})
            return _item_to_dict(row, quality)

    def remove_item(self, item_id: int) -> bool:
        import song_keys
        song_keys.forget(item_id)
        with _conn() as conn:
            cur = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_path(self, item_id: int) -> str | None:
        with _conn() as conn:
            row = conn.execute("SELECT path FROM items WHERE id = ?", (item_id,)).fetchone()
            return _decode(row["path"]) if row else None

    def get_artpath(self, item_id: int) -> str | None:
        try:
            with _conn() as conn:
                row = conn.execute("SELECT artpath FROM items WHERE id = ?", (item_id,)).fetchone()
                if not row:
                    return None
                return _decode(row["artpath"]) or None
        except Exception:
            return None

    def album_mates(self, item_id: int, limit: int = 12) -> list[dict]:
        """Other tracks of the same album: in the same folder, or by name
        with an artist in common (not every "Greatest Hits"). Where a track
        with no cover of its own borrows one; the same folder first."""
        try:
            with _conn() as conn:
                row = conn.execute("SELECT album, path, artist, albumartist FROM items WHERE id = ?", (item_id,)).fetchone()
                album = (row["album"] or "").strip() if row else ""
                if not album:
                    return []
                rows = conn.execute(
                    "SELECT i.id, i.path, i.artist, i.albumartist, a.artpath FROM items i"
                    " LEFT JOIN albums a ON a.id = i.album_id"
                    " WHERE i.id != ? AND lower(trim(i.album)) = lower(?) LIMIT 200",
                    (item_id, album)).fetchall()
        except Exception:
            return []
        folder = os.path.dirname(_decode(row["path"]) or "")
        mine = [_fold(x) for x in (row["albumartist"], row["artist"]) if x]
        mates = []
        for r in rows:
            path = _decode(r["path"]) or ""
            same_folder = os.path.dirname(path) == folder
            if not same_folder and not any(_artist_overlap(m, x) for m in mine for x in (r["albumartist"], r["artist"])):
                continue
            mates.append({"id": r["id"], "path": path, "artpath": _decode(r["artpath"]) or "", "near": same_folder})
        mates.sort(key=lambda m: not m["near"])
        return mates[:limit]

    def get_album_artpath(self, album_id: int) -> str | None:
        try:
            with _conn() as conn:
                row = conn.execute("SELECT artpath FROM albums WHERE id = ?", (album_id,)).fetchone()
                if not row:
                    return None
                return _decode(row["artpath"]) or None
        except Exception:
            return None

    def get_all_songs(self, limit: int = 200, offset: int = 0, sort: str = "artist") -> list[dict]:
        # id DESC breaks ties: a bulk import gives many items the same `added`.
        order = {
            "newest": "added DESC, id DESC",
        }.get(sort, "albumartist, year, album, disc, track, id")
        with _conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM items ORDER BY {order} LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])
            return [_item_to_dict(r, qmap.get(r["id"], {})) for r in rows]

    def get_albums(self, sort: str = "alphabeticalByName") -> list[dict]:
        order_albums = {
            "alphabeticalByName": "a.album COLLATE NOCASE",
            "newest": "a.added DESC",
            "byYear": "a.year DESC",
        }.get(sort, "a.album COLLATE NOCASE")
        order_items = {
            "alphabeticalByName": "album COLLATE NOCASE",
            "newest": "added DESC",
            "byYear": "year DESC",
        }.get(sort, "album COLLATE NOCASE")

        with _conn() as conn:
            album_count = conn.execute("SELECT COUNT(*) FROM albums").fetchone()[0]

            if album_count > 0:
                # Beet properly imported — use albums table
                rows = conn.execute(f"""
                    SELECT a.*, COUNT(i.id) AS _song_count
                    FROM albums a
                    LEFT JOIN items i ON i.album_id = a.id
                    GROUP BY a.id
                    ORDER BY {order_albums}
                """).fetchall()
                return [_album_to_dict(r) for r in rows]

            # Fallback: derive albums from items (scanner path). `path` is a
            # bare (non-aggregated) column alongside MIN(id) — SQLite
            # resolves it from the same row that produced that MIN, so it's
            # the path of the representative track used for the cover.
            rows = conn.execute(f"""
                SELECT MIN(id) AS id,
                       albumartist, album, year, path,
                       COUNT(*) AS _song_count,
                       MIN(added) AS added
                FROM items
                WHERE album IS NOT NULL AND album != ''
                GROUP BY albumartist COLLATE NOCASE, album COLLATE NOCASE
                ORDER BY {order_items}
            """).fetchall()
            return [_virtual_album_to_dict(r) for r in rows]

    def get_album_tracks(self, album_id: int) -> list[dict]:
        with _conn() as conn:
            # Try real beets album_id first
            rows = conn.execute(
                "SELECT * FROM items WHERE album_id = ? ORDER BY disc, track",
                (album_id,),
            ).fetchall()
            if not rows:
                # Fallback: album_id is MIN(id) from virtual album grouping
                ref = conn.execute(
                    "SELECT albumartist, album FROM items WHERE id = ?", (album_id,)
                ).fetchone()
                if ref:
                    rows = conn.execute(
                        """SELECT * FROM items
                           WHERE albumartist = ? AND album = ?
                           ORDER BY disc, track""",
                        (ref["albumartist"], ref["album"]),
                    ).fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])
            return [_item_to_dict(r, qmap.get(r["id"], {})) for r in rows]

    def get_artists(self) -> list[dict]:
        """Groups by real per-collaborator identity (the same 'artist_credit_json'
        MBID data set_item_artist_credit() stores, see _parse_artist_credit)
        rather than the raw albumartist string — otherwise a collaboration
        like "Bicep & Eliza" or "BDB, Bicep, Benjamin Damage" shows up as an
        entirely separate "artist" from a plain "Bicep" album, even though
        it's the same person. Falls back to the raw string (case-insensitive)
        for the items that haven't been fingerprint-identified yet."""
        with _conn() as conn:
            rows = conn.execute("""
                SELECT id, albumartist, artist, album
                FROM items
                WHERE album IS NOT NULL AND album != ''
            """).fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])

        import artist_acts
        artist_acts.check_later({p for r in rows for p in _maybe_acts(r["albumartist"] or r["artist"] or "")})

        mbid_buckets: dict[str, dict] = {}
        name_to_mbid: dict[str, str] = {}
        noid_entries: list[tuple[str, str]] = []

        for r in rows:
            credits = _parse_artist_credit(qmap.get(r["id"], {}).get("artist_credit_json"))
            if credits:
                entries = [(c.get("name") or "", c.get("mbid") or None) for c in credits if c.get("name")]
            else:
                raw = r["albumartist"] or r["artist"] or ""
                entries = [(name, None) for name in _split_artist_names(raw)]

            for name, mbid in entries:
                if mbid:
                    b = mbid_buckets.setdefault(mbid, {"names": Counter(), "albums": set()})
                    b["names"][name] += 1
                    b["albums"].add(r["album"])
                    name_to_mbid[name.strip().lower()] = mbid
                else:
                    noid_entries.append((name, r["album"]))

        noid_buckets: dict[str, dict] = {}
        for name, album in noid_entries:
            key = name.strip().lower()
            mbid = name_to_mbid.get(key)
            if mbid:
                b = mbid_buckets[mbid]
            else:
                b = noid_buckets.setdefault(key, {"names": Counter(), "albums": set()})
            b["names"][name] += 1
            b["albums"].add(album)

        result = []
        for mbid, b in mbid_buckets.items():
            result.append({"name": b["names"].most_common(1)[0][0], "mbid": mbid, "albumCount": len(b["albums"])})
        for b in noid_buckets.values():
            result.append({"name": b["names"].most_common(1)[0][0], "mbid": None, "albumCount": len(b["albums"])})

        result.sort(key=lambda a: a["name"].lower())
        return result

    def _artist_item_ids(self, conn, name: str, mbid: str | None) -> list[int]:
        """Ids of items featuring this artist as primary OR as one of several
        per-track credited collaborators (matched by mbid when known, else
        by case-insensitive name)."""
        name_lower = name.strip().lower()
        rows = conn.execute("""
            SELECT id, albumartist, artist FROM items
            WHERE album IS NOT NULL AND album != ''
        """).fetchall()
        qmap = _get_quality_map(conn, [r["id"] for r in rows])
        matched_ids = []
        for r in rows:
            credits = _parse_artist_credit(qmap.get(r["id"], {}).get("artist_credit_json"))
            if credits:
                hit = (
                    any(c.get("mbid") == mbid for c in credits) if mbid
                    else any((c.get("name") or "").strip().lower() == name_lower for c in credits)
                )
            else:
                raw = r["albumartist"] or r["artist"] or ""
                hit = name_lower in [p.lower() for p in _split_artist_names(raw)]
            if hit:
                matched_ids.append(r["id"])
        return matched_ids

    def get_tracks_by_artist(self, name: str, mbid: str | None = None) -> list[dict]:
        """Every library track featuring this artist, in album order (newest
        album first is the UI's job — here it's year, album, disc, track)."""
        with _conn() as conn:
            ids = self._artist_item_ids(conn, name, mbid)
            if not ids:
                return []
            ph = ",".join("?" * len(ids))
            rows = conn.execute(
                f"SELECT * FROM items WHERE id IN ({ph}) ORDER BY year, album COLLATE NOCASE, disc, track",
                ids,
            ).fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])
            return [_item_to_dict(r, qmap.get(r["id"], {})) for r in rows]

    def get_albums_by_artist(self, name: str, mbid: str | None = None) -> list[dict]:
        """Albums featuring this artist — the drill-down counterpart to the
        identity-aware grouping in get_artists(). Newest release first."""
        with _conn() as conn:
            matched_ids = self._artist_item_ids(conn, name, mbid)

            if not matched_ids:
                return []

            placeholders = ",".join("?" * len(matched_ids))
            album_count = conn.execute("SELECT COUNT(*) FROM albums").fetchone()[0]

            if album_count > 0:
                album_rows = conn.execute(f"""
                    SELECT a.*, COUNT(i.id) AS _song_count
                    FROM albums a JOIN items i ON i.album_id = a.id
                    WHERE i.id IN ({placeholders})
                    GROUP BY a.id
                    ORDER BY a.year DESC, a.album COLLATE NOCASE
                """, matched_ids).fetchall()
                return [_album_to_dict(r) for r in album_rows]

            album_rows = conn.execute(f"""
                SELECT MIN(id) AS id, albumartist, album, year, path,
                       COUNT(*) AS _song_count, MIN(added) AS added
                FROM items
                WHERE id IN ({placeholders})
                GROUP BY albumartist COLLATE NOCASE, album COLLATE NOCASE
                ORDER BY year DESC, album COLLATE NOCASE
            """, matched_ids).fetchall()
            return [_virtual_album_to_dict(r) for r in album_rows]

    def search(self, q: str, limit: int = 50) -> dict:
        from rapidfuzz import fuzz

        q = q.strip()
        if not q:
            return {"songs": [], "albums": []}
        q_lower = q.lower()

        with _conn() as conn:
            rows = conn.execute("SELECT * FROM items").fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])

        scored: list[tuple[float, sqlite3.Row]] = []
        for r in rows:
            title = (r["title"] or "").lower()
            artist = (r["artist"] or r["albumartist"] or "").lower()
            album = (r["album"] or "").lower()
            score = max(
                fuzz.WRatio(q_lower, title),
                fuzz.WRatio(q_lower, artist) * 0.9,
                fuzz.WRatio(q_lower, album) * 0.7,
            )
            # Substring hits are a strong relevance signal fuzzy scoring
            # alone can underrate — make sure they always float to the top.
            if q_lower in title:
                score = max(score, 96)
            if q_lower in artist:
                score = max(score, 92)
            if q_lower in album:
                score = max(score, 85)
            if score >= 60:
                scored.append((score, r))

        scored.sort(key=lambda pair: -pair[0])
        songs = [r for _, r in scored[:limit]]
        return {
            "songs": [_item_to_dict(r, qmap.get(r["id"], {})) for r in songs],
            "albums": [],
        }

    def get_track_index(self) -> list[tuple[int, str, float]]:
        """(id, artist, added) for every track — cheap even for a big library;
        the radio reads it fresh on every refill (so newly downloaded tracks are
        seen straight away) and only loads full details for its few picks."""
        with _conn() as conn:
            rows = conn.execute("SELECT id, albumartist, artist, added FROM items").fetchall()
        return [(r["id"], (r["albumartist"] or r["artist"] or "").strip().lower(), r["added"] or 0.0)
                for r in rows]

    def get_similarity_index(self) -> list[dict]:
        """{id, albumartist, artist, title, genres, year} for every track ("Play similar")."""
        with _conn() as conn:
            rows = conn.execute("SELECT id, albumartist, artist, title, genres, year, mb_albumartistid, mb_artistid"
                                " FROM items").fetchall()
        return [{"id": r["id"], "albumartist": _decode(r["albumartist"]), "artist": _decode(r["artist"]),
                 "title": _decode(r["title"]), "genres": _decode(r["genres"]), "year": r["year"] or 0,
                 "mbid": _decode(r["mb_albumartistid"]) or _decode(r["mb_artistid"])} for r in rows]

    def get_random_songs(self, count: int = 30) -> list[dict]:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM items ORDER BY RANDOM() LIMIT ?", (count,)
            ).fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])
            return [_item_to_dict(r, qmap.get(r["id"], {})) for r in rows]

    def _match_items(self, conn, wanted: list[tuple]) -> list[int | None]:
        """Item id for each (title, artist[, album, duration_s]), or None.

        Titles compare without case, diacritics and bracketed version notes
        ("(radio edit)", "[Remastered]"), so "Yoü And I" finds "Yoü and I
        (radio edit)" while "Hair" no longer matches "Hairspray". Artists
        match when one name contains the other ("Eminem" vs "Eminem, DMX &
        Obie Trice"), by whole words.

        With an album (album downloads) the match must also be the same
        recording: on that album, or within 10 s of the given duration — so
        a generic "Intro" from another record isn't taken for this one."""
        rows = conn.execute("SELECT id, title, artist, albumartist, album, length FROM items").fetchall()
        by_title: dict[str, list] = {}
        for r in rows:
            by_title.setdefault(_base_title(r["title"]), []).append(r)
        out: list[int | None] = []
        for title, artist, *rest in wanted:
            album, duration = (rest + [None, None])[:2]
            a = _fold(artist)

            def same(r) -> bool:
                if a and not (_artist_overlap(a, r["artist"]) or _artist_overlap(a, r["albumartist"])):
                    return False
                if not album:
                    return True
                if _base_title(r["album"]) == _base_title(album):
                    return True
                return bool(duration and r["length"]) and abs(r["length"] - duration) <= 10

            hit = next((r for r in by_title.get(_base_title(title), []) if same(r)), None)
            out.append(hit["id"] if hit else None)
        return out

    def find_tracks(self, wanted: list[tuple[str, str]]) -> list[dict | None]:
        """Full song dict (for play/queue) per (title, artist), or None."""
        with _conn() as conn:
            ids = self._match_items(conn, wanted)
            found = [i for i in ids if i is not None]
            if not found:
                return [None] * len(ids)
            marks = ",".join("?" * len(found))
            rows = {r["id"]: r for r in conn.execute(f"SELECT * FROM items WHERE id IN ({marks})", found)}
            quality = _get_quality_map(conn, found)
        return [_item_to_dict(rows[i], quality.get(i, {})) if i is not None else None for i in ids]

    def find_track(self, title: str, artist: str = "") -> dict | None:
        return self.find_tracks([(title, artist)])[0]

    def tracks_exist(self, wanted: list[tuple]) -> list[bool]:
        with _conn() as conn:
            return [i is not None for i in self._match_items(conn, wanted)]

    def track_exists(self, title: str, artist: str = "") -> bool:
        return self.tracks_exist([(title, artist)])[0]

    def album_exists(self, album: str, artist: str = "") -> bool:
        want, a = _base_title(album), _fold(artist)
        with _conn() as conn:
            rows = conn.execute("SELECT DISTINCT album, albumartist, artist FROM items").fetchall()
        return any(_base_title(r["album"]) == want
                   and (not a or _artist_overlap(a, r["albumartist"]) or _artist_overlap(a, r["artist"]))
                   for r in rows)

    def get_stats(self) -> dict:
        with _conn() as conn:
            song_count = conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            real_album_count = conn.execute("SELECT COUNT(*) FROM albums").fetchone()[0]
            if real_album_count > 0:
                album_count = real_album_count
            else:
                album_count = conn.execute(
                    "SELECT COUNT(DISTINCT albumartist || '|' || album) FROM items WHERE album != ''"
                ).fetchone()[0]
            artist_count = conn.execute(
                "SELECT COUNT(DISTINCT albumartist) FROM items WHERE albumartist != ''"
            ).fetchone()[0]
        return {"songCount": song_count, "albumCount": album_count, "artistCount": artist_count}

    def now_playing(self) -> list[dict]:
        with _conn() as conn:
            rows = conn.execute(
                "SELECT * FROM items ORDER BY added DESC LIMIT 20"
            ).fetchall()
            qmap = _get_quality_map(conn, [r["id"] for r in rows])
            return [_item_to_dict(r, qmap.get(r["id"], {})) for r in rows]
