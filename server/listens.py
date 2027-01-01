"""What each person listens to, kept for statistics and, later, learning.

Two tables in music_manager.db:

  listens      one row a play: who, which track, when, how long it sounded,
               how long the track is, skipped or not, heard to the end or
               not, how it came to play (source: "picked" — started by hand,
               "queued" — put in the queue by hand, "auto" — the album or
               playlist went on to it, "radio"), on what (phone, web,
               speaker), offline or not. Phones send theirs (/api/sync, PlayJournal);
               the server writes the ones of browsers and speakers itself.

  track_facts  one row a library track, plain and flat so a model can read
               it: artist (the lead one), album, year, original year,
               genres and styles (the tags and what the sound analysis
               heard), the artist's country, bpm, key, language, label,
               length, MusicBrainz ids. Rebuilt in the background when the
               library or the sound analysis changes.

Both are ordinary SQLite tables with indexes: queried here for each
person's statistics, and readable as they are for training later.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid

logger = logging.getLogger(__name__)

HEARD_S = 30         # a play counts from 30 s, or half of a shorter track
_SCHEMA = """
CREATE TABLE IF NOT EXISTS listens (
    id TEXT PRIMARY KEY,
    user_id INTEGER,
    track_id INTEGER NOT NULL,
    played_at REAL NOT NULL,
    seconds REAL NOT NULL,
    track_seconds REAL,
    skipped INTEGER NOT NULL DEFAULT 0,
    finished INTEGER NOT NULL DEFAULT 0,
    source TEXT,
    device TEXT,
    offline INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS listens_user_time ON listens (user_id, played_at);
CREATE INDEX IF NOT EXISTS listens_track ON listens (track_id);
CREATE TABLE IF NOT EXISTS track_facts (
    track_id INTEGER PRIMARY KEY,
    title TEXT, artist TEXT, lead_artist TEXT, album TEXT, albumtype TEXT,
    year INTEGER, original_year INTEGER,
    genres TEXT,        -- JSON list, from the tags
    styles TEXT,        -- JSON list, what the sound analysis heard ("Hip Hop---Boom Bap")
    country TEXT,       -- the lead artist's, "UA" / "US,GB" / "" unknown
    bpm INTEGER, musical_key TEXT, language TEXT, label TEXT,
    length REAL,
    mb_trackid TEXT, mb_artistid TEXT, mb_albumid TEXT,
    updated_at REAL,
    themes TEXT         -- JSON list, what the lyrics are about (lyrics_sense.py)
);
"""
_ready = False
_lock = threading.Lock()


def _ensure(conn) -> None:
    global _ready
    if _ready:
        return
    conn.executescript(_SCHEMA)
    if "finished" not in {r["name"] for r in conn.execute("PRAGMA table_info(listens)")}:
        conn.execute("ALTER TABLE listens ADD COLUMN finished INTEGER NOT NULL DEFAULT 0")
    if "themes" not in {r["name"] for r in conn.execute("PRAGMA table_info(track_facts)")}:
        conn.execute("ALTER TABLE track_facts ADD COLUMN themes TEXT")
    # The phones' plays from before (synced_plays), once.
    try:
        conn.execute("""INSERT OR IGNORE INTO listens (id, user_id, track_id, played_at, seconds, device)
                        SELECT id, user_id, beets_id, played_at, seconds, 'phone' FROM synced_plays""")
    except sqlite3.OperationalError:
        pass
    _ready = True


def heard(seconds: float, track_seconds: float | None) -> bool:
    """Long enough to count as listened to (else a skip)."""
    if seconds >= HEARD_S:
        return True
    return bool(track_seconds) and seconds >= track_seconds / 2


SOURCES = ("picked", "queued", "auto", "radio")


def finished(seconds: float, track_seconds: float | None) -> bool:
    """Heard to the end: all but the last 10 % (and a fade of 15 s at most)."""
    if not track_seconds:
        return False
    return seconds >= track_seconds - min(15.0, track_seconds * 0.1)


def record(user_id: int | None, track_id: int, played_at: float, seconds: float, *,
           track_seconds: float | None = None, source: str | None = None, device: str | None = None,
           offline: bool = False, listen_id: str | None = None, ended: bool | None = None) -> bool:
    """One play. False when this id was recorded already (a phone sending
    again what it sent before)."""
    from database import get_conn
    with get_conn() as conn:
        _ensure(conn)
        cur = conn.execute(
            """INSERT OR IGNORE INTO listens (id, user_id, track_id, played_at, seconds, track_seconds,
               skipped, finished, source, device, offline) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (listen_id or uuid.uuid4().hex, user_id, int(track_id), float(played_at), round(float(seconds), 1),
             track_seconds, 0 if heard(seconds, track_seconds) else 1,
             int(finished(seconds, track_seconds) if ended is None else ended),
             source if source in SOURCES else None, device, int(offline)))
        return cur.rowcount > 0


def record_with_jam(host_id: int | None, track_id: int, played_at: float, seconds: float, **kw) -> bool:
    """One play for the person whose music it was, and the same play for
    everyone in their jam: a guest hears the host's music (on the host's
    speaker or alongside), and their phone sends nothing for it."""
    new = record(host_id, track_id, played_at, seconds, **kw)
    if not new or host_id is None:
        return new
    try:
        import accounts
        guests = accounts.jam_guest_ids(host_id)
    except Exception:
        guests = []
    lid = kw.pop("listen_id", None)
    for g in guests:
        if g != host_id:
            record(g, track_id, played_at, seconds, listen_id=f"{lid}:jam:{g}" if lid else None, **kw)
    return new


# ── Track facts ───────────────────────────────────────────────────────────

_facts_stamp: tuple | None = None


def refresh_facts(force: bool = False) -> int:
    """Rebuilds track_facts from the library, the sound analysis and the
    known artist countries, when any of them changed. Returns the rows
    written (0 when nothing changed)."""
    global _facts_stamp
    import config
    import lyrics_sense
    import sound
    from database import get_conn, mb_cache_get
    from search import country_block

    beets = sqlite3.connect(str(config.config.beets.db_path), timeout=5)
    beets.row_factory = sqlite3.Row
    try:
        lib_stamp = beets.execute("SELECT COUNT(*), MAX(mtime), MAX(added) FROM items").fetchone()
        stamp = (tuple(lib_stamp), sound.stamp(), lyrics_sense.stamp())
        if not force and stamp == _facts_stamp:
            return 0
        rows = beets.execute(
            """SELECT id, title, artist, albumartist, album, albumtype, year, original_year, genres, style,
                      bpm, initial_key, language, label, length, mb_trackid, mb_artistid, mb_albumid
               FROM items""").fetchall()
    finally:
        beets.close()
    with get_conn() as conn:
        _ensure(conn)
        styles = {r["beets_id"]: r["styles"] for r in
                  conn.execute("SELECT beets_id, styles FROM track_sound WHERE styles IS NOT NULL")} \
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='track_sound'").fetchone() else {}
        themes = lyrics_sense.track_themes()
        now = time.time()
        out = []
        for r in rows:
            lead = country_block.split_artists(r["albumartist"] or r["artist"] or "")
            lead = lead[0] if lead else (r["albumartist"] or r["artist"] or "")
            country = mb_cache_get(f"artist_country:{country_block._key(lead)}") or ""
            tags = [g.strip() for g in str(r["genres"] or "").replace("\\␀", ";").replace("\x00", ";").split(";")
                    if g.strip()]
            if r["style"]:
                tags += [s.strip() for s in str(r["style"]).split(";") if s.strip()]
            out.append((r["id"], r["title"], r["artist"], lead, r["album"], r["albumtype"],
                        r["year"] or None, r["original_year"] or None,
                        json.dumps(list(dict.fromkeys(tags)), ensure_ascii=False),
                        styles.get(r["id"]), country, r["bpm"] or None, r["initial_key"] or None,
                        r["language"] or None, r["label"] or None, r["length"] or None,
                        r["mb_trackid"] or None, r["mb_artistid"] or None, r["mb_albumid"] or None, now,
                        json.dumps(themes[r["id"]]) if r["id"] in themes else None))
        conn.execute("DELETE FROM track_facts")
        conn.executemany("INSERT INTO track_facts VALUES (" + ",".join("?" * 21) + ")", out)
    _facts_stamp = stamp
    return len(out)


# ── A person's statistics ─────────────────────────────────────────────────

_PERIODS = {"week": 7, "month": 30, "year": 365, "all": None}


def _clock(heard: list, tz_minutes: int) -> list[int]:
    """Plays in each hour of the day, the person's own time: 24 numbers."""
    out = [0] * 24
    for r in heard:
        out[int((r["at"] + tz_minutes * 60) % 86400 // 3600)] += 1
    return out


def _timeline(heard: list, period: str, tz_minutes: int) -> list[dict]:
    """[{at: "2026-12-28" | "2026-12" | "2026", minutes}]: listening by day
    (a week, a month), by month (a year) or by year (all), oldest first,
    the empty ones too."""
    import datetime as dt
    tz = dt.timezone(dt.timedelta(minutes=tz_minutes))
    today = dt.datetime.now(tz).date()
    if period in ("week", "month") or period not in _PERIODS:
        days = _PERIODS.get(period) or 30
        keys = [(today - dt.timedelta(days=d)).isoformat() for d in range(days - 1, -1, -1)]
        key = lambda d: d.isoformat()                                   # noqa: E731
    elif period == "year":
        keys, y, m = [], today.year, today.month
        for _ in range(12):
            keys.insert(0, f"{y:04d}-{m:02d}")
            y, m = (y, m - 1) if m > 1 else (y - 1, 12)
        key = lambda d: f"{d.year:04d}-{d.month:02d}"                   # noqa: E731
    else:
        first = min((dt.datetime.fromtimestamp(r["at"], tz).year for r in heard), default=today.year)
        keys = [str(y) for y in range(first, today.year + 1)]
        key = lambda d: str(d.year)                                     # noqa: E731
    sums = dict.fromkeys(keys, 0.0)
    for r in heard:
        k = key(dt.datetime.fromtimestamp(r["at"], tz).date())
        if k in sums:
            sums[k] += (r["s"] or 0) / 60
    return [{"at": k, "minutes": round(v)} for k, v in sums.items()]


def span(user_id: int, at: str, tz_minutes: int = 0, limit: int = 100) -> dict:
    """What this person heard on one bar of the timeline: at is a day
    ("2026-12-28"), a month ("2026-12") or a year ("2026"), their own clock.
    {at, minutes, plays: [{id, at, plays, seconds}]}: a day's plays one by one
    as they came (at is when), a month's or a year's by track, most played
    first (at is the last time)."""
    import datetime as dt
    from database import get_conn
    tz = dt.timezone(dt.timedelta(minutes=tz_minutes))
    try:
        if len(at) == 10:
            start = dt.datetime.fromisoformat(at).replace(tzinfo=tz)
            end = start + dt.timedelta(days=1)
        elif len(at) == 7:
            y, m = int(at[:4]), int(at[5:])
            start = dt.datetime(y, m, 1, tzinfo=tz)
            end = dt.datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=tz)
        else:
            start = dt.datetime(int(at), 1, 1, tzinfo=tz)
            end = dt.datetime(int(at) + 1, 1, 1, tzinfo=tz)
    except (ValueError, IndexError):
        return {"at": at, "minutes": 0, "plays": []}
    args = (user_id, start.timestamp(), end.timestamp())
    where = "FROM listens WHERE user_id = ? AND played_at >= ? AND played_at < ? AND skipped = 0"
    with get_conn() as conn:
        _ensure(conn)
        secs = conn.execute(f"SELECT SUM(seconds) AS s {where}", args).fetchone()["s"] or 0
        if len(at) == 10:
            rows = conn.execute(f"SELECT track_id AS id, played_at AS at, 1 AS plays, seconds {where} "
                                f"ORDER BY played_at LIMIT ?", (*args, limit)).fetchall()
        else:
            rows = conn.execute(f"SELECT track_id AS id, MAX(played_at) AS at, COUNT(*) AS plays, "
                                f"SUM(seconds) AS seconds {where} GROUP BY track_id "
                                f"ORDER BY plays DESC, seconds DESC LIMIT ?", (*args, limit)).fetchall()
    return {"at": at, "minutes": round(secs / 60),
            "plays": [{"id": r["id"], "at": r["at"], "plays": r["plays"], "seconds": round(r["seconds"] or 0)}
                      for r in rows]}


# What a stats row is, as track_facts has it: (column, a JSON list?).
_KINDS = {"genre": ("genres", True), "style": ("styles", True), "theme": ("themes", True),
          "artist": ("lead_artist", False), "country": ("country", False), "decade": (None, False)}


def heard_of(user_id: int, kind: str, value: str, period: str = "month", limit: int = 200) -> dict:
    """The tracks behind one stats row (a genre, a theme, a decade…) in the
    period, most played first: {minutes, plays: [{id, at, plays, seconds}]},
    the shape of span()."""
    from database import get_conn
    if kind not in _KINDS:
        return {"at": value, "minutes": 0, "plays": []}
    col, listed = _KINDS[kind]
    days = _PERIODS.get(period, 30)
    since = time.time() - days * 86400 if days else 0
    base = ("FROM listens l JOIN track_facts f ON f.track_id = l.track_id "
            "WHERE l.user_id = ? AND l.played_at >= ? AND l.skipped = 0")
    args: tuple = (user_id, since)
    if kind == "decade":
        try:
            base += " AND (COALESCE(f.original_year, f.year) / 10) * 10 = ?"
            args += (int(value),)
        except ValueError:
            return {"at": value, "minutes": 0, "plays": []}
    elif listed:
        base += f" AND f.{col} LIKE ?"       # a rough cut; the exact check below
        args += ("%" + json.dumps(value)[1:-1] + "%",)
    else:
        base += f" AND f.{col} = ?"
        args += (value,)
    with get_conn() as conn:
        _ensure(conn)
        rows = conn.execute(f"SELECT l.track_id AS id, MAX(l.played_at) AS at, COUNT(*) AS plays, "
                            f"SUM(l.seconds) AS seconds, MAX(f.{col or 'year'}) AS v {base} "
                            f"GROUP BY l.track_id ORDER BY plays DESC, seconds DESC", args).fetchall()
    out = []
    for r in rows:
        if listed:
            try:
                if value not in json.loads(r["v"] or "[]"):
                    continue
            except ValueError:
                continue
        out.append({"id": r["id"], "at": r["at"], "plays": r["plays"], "seconds": round(r["seconds"] or 0)})
    # "at" too: the apps read this as a day's span, which has one.
    return {"at": value, "minutes": round(sum(p["seconds"] for p in out) / 60), "plays": out[:limit]}


def stats(user_id: int, period: str = "month", limit: int = 10, tz_minutes: int = 0) -> dict:
    """{period, hours, plays, skips, tracks, artists, genres, styles, decades,
    countries}: what this person listened to most in the period (plays that
    counted, skips aside)."""
    from database import get_conn
    try:
        refresh_facts()
    except Exception:
        logger.warning("Track facts refresh failed", exc_info=True)
    days = _PERIODS.get(period, 30)
    since = time.time() - days * 86400 if days else 0
    with get_conn() as conn:
        _ensure(conn)
        base = "FROM listens l LEFT JOIN track_facts f ON f.track_id = l.track_id WHERE l.user_id = ? AND l.played_at >= ?"
        args = (user_id, since)
        total = conn.execute(f"SELECT COUNT(*) AS n, SUM(l.skipped) AS s, SUM(l.finished) AS f, "
                             f"SUM(l.seconds) AS secs {base}", args).fetchone()
        how = {r["source"]: r["n"] for r in conn.execute(
            f"SELECT l.source AS source, COUNT(*) AS n {base} AND l.source IS NOT NULL GROUP BY 1", args)}

        def top(expr: str, key: str) -> list[dict]:
            # track_id: one of theirs, for a picture (its cover).
            return conn.execute(
                f"SELECT {expr} AS {key}, COUNT(*) AS plays, SUM(l.seconds) AS seconds, MAX(l.track_id) AS track_id "
                f"{base} AND l.skipped = 0 "
                f"AND {expr} IS NOT NULL AND {expr} != '' GROUP BY 1 ORDER BY plays DESC, seconds DESC LIMIT ?",
                (*args, limit)).fetchall()

        def top_json(col: str, key: str) -> list[dict]:
            rows = conn.execute(f"SELECT f.{col} AS v, l.seconds AS s {base} AND l.skipped = 0", args).fetchall()
            count: dict[str, list] = {}
            for r in rows:
                try:
                    items = json.loads(r["v"] or "[]")
                except ValueError:
                    continue
                for it in dict.fromkeys(items):
                    c = count.setdefault(it, [0, 0.0])
                    c[0] += 1
                    c[1] += r["s"] or 0
            best = sorted(count.items(), key=lambda kv: (-kv[1][0], -kv[1][1]))[:limit]
            return [{key: k, "plays": v[0], "seconds": round(v[1])} for k, v in best]

        tracks = conn.execute(
            f"SELECT l.track_id AS id, f.title AS title, f.artist AS artist, COUNT(*) AS plays {base} "
            f"AND l.skipped = 0 GROUP BY l.track_id ORDER BY plays DESC LIMIT ?", (*args, limit)).fetchall()
        heard = conn.execute(f"SELECT l.played_at AS at, l.seconds AS s {base} AND l.skipped = 0", args).fetchall()
        return {
            "clock": _clock(heard, tz_minutes),
            "timeline": _timeline(heard, period, tz_minutes),
            "period": period if period in _PERIODS else "month",
            "plays": (total["n"] or 0) - (total["s"] or 0),
            "skips": total["s"] or 0,
            "finished": total["f"] or 0,
            "how": how,
            "hours": round((total["secs"] or 0) / 3600, 1),
            "tracks": tracks,
            "artists": top("f.lead_artist", "artist"),
            "genres": top_json("genres", "genre"),
            "styles": top_json("styles", "style"),
            "themes": top_json("themes", "theme"),
            "decades": top("(COALESCE(f.original_year, f.year) / 10) * 10", "decade"),
            "countries": top("f.country", "country"),
        }
