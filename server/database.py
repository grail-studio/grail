from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Generator

from config import config

# ── Enums ─────────────────────────────────────────────────────────────────────

class DownloadStatus(str, Enum):
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

class DownloadSource(str, Enum):
    SOULSEEK = "soulseek"
    YOUTUBE = "youtube"
    BANDCAMP = "bandcamp"

class QualityRating(int, Enum):
    ONE_STAR = 1    # MP3 128kbps
    TWO_STARS = 2   # MP3 256kbps
    THREE_STARS = 3 # MP3 320kbps
    FOUR_STARS = 4  # FLAC 16bit/44.1kHz
    FIVE_STARS = 5  # FLAC 24bit/96kHz+

# ── Schema ────────────────────────────────────────────────────────────────────

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS search_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    query           TEXT    NOT NULL,
    filters_json    TEXT,
    result_count    INTEGER DEFAULT 0,
    searched_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS download_queue (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    source              TEXT    NOT NULL,
    source_id           TEXT,
    title               TEXT    NOT NULL,
    artist              TEXT,
    album               TEXT,
    year                INTEGER,
    track               INTEGER,
    disc                INTEGER,
    label               TEXT,
    genre               TEXT,
    duration_seconds    INTEGER,
    format              TEXT,
    bitrate_kbps        INTEGER,
    sample_rate_hz      INTEGER,
    bit_depth           INTEGER,
    file_size_bytes     INTEGER,
    quality_rating      INTEGER,
    download_url        TEXT    NOT NULL,
    local_path          TEXT,
    status              TEXT    NOT NULL DEFAULT 'queued',
    priority            INTEGER NOT NULL DEFAULT 50,
    progress_pct        REAL    DEFAULT 0.0,
    error_message       TEXT,
    retry_count         INTEGER DEFAULT 0,
    candidates_json     TEXT,
    navidrome_track_id  TEXT,
    is_transcoded       INTEGER DEFAULT 0,
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    completed_at        TEXT
);

CREATE TABLE IF NOT EXISTS search_results_cache (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key       TEXT    NOT NULL UNIQUE,
    results_json    TEXT    NOT NULL,
    cached_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_download_queue_status   ON download_queue(status);
CREATE INDEX IF NOT EXISTS idx_download_queue_priority ON download_queue(priority DESC, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_cache_key               ON search_results_cache(cache_key);
CREATE INDEX IF NOT EXISTS idx_cache_expires           ON search_results_cache(expires_at);

CREATE TABLE IF NOT EXISTS spotify_playlists (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    spotify_id      TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL,
    snapshot_id     TEXT,
    track_count     INTEGER DEFAULT 0,
    navidrome_id    TEXT,
    last_synced     TEXT
);

CREATE TABLE IF NOT EXISTS spotify_tracks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    spotify_id      TEXT    NOT NULL,
    playlist_id     TEXT    NOT NULL,
    position        INTEGER NOT NULL DEFAULT 0,
    isrc            TEXT,
    title           TEXT    NOT NULL,
    artist          TEXT,
    album           TEXT,
    year            INTEGER,
    duration_ms     INTEGER,
    navidrome_id    TEXT,
    match_status    TEXT    NOT NULL DEFAULT 'pending',
    match_score     REAL,
    download_status TEXT    NOT NULL DEFAULT 'none',
    download_id     INTEGER,
    synced_at       TEXT,
    UNIQUE(spotify_id, playlist_id)
);

CREATE INDEX IF NOT EXISTS idx_spotify_tracks_playlist  ON spotify_tracks(playlist_id);
CREATE INDEX IF NOT EXISTS idx_spotify_tracks_status    ON spotify_tracks(match_status);
CREATE INDEX IF NOT EXISTS idx_spotify_tracks_dl_status ON spotify_tracks(download_status);

CREATE TABLE IF NOT EXISTS kv_store (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mb_cache (
    key         TEXT PRIMARY KEY,
    data_json   TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mb_cache_expires ON mb_cache(expires_at);

CREATE TABLE IF NOT EXISTS peer_stats (
    username            TEXT PRIMARY KEY,
    total_downloads     INTEGER NOT NULL DEFAULT 0,
    failed_downloads    INTEGER NOT NULL DEFAULT 0,
    avg_speed_kbps      REAL    NOT NULL DEFAULT 0,
    last_speed_kbps     REAL    NOT NULL DEFAULT 0,
    best_speed_kbps     REAL    NOT NULL DEFAULT 0,
    formats_seen        TEXT    NOT NULL DEFAULT '[]',
    last_seen_at        TEXT,
    created_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS download_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    queue_id        INTEGER,
    source          TEXT    NOT NULL,
    title           TEXT    NOT NULL,
    artist          TEXT,
    album           TEXT,
    year            INTEGER,
    format          TEXT,
    bitrate_kbps    INTEGER,
    peer_username   TEXT,
    download_url    TEXT,
    local_path      TEXT,
    status          TEXT    NOT NULL,
    error_message   TEXT,
    completed_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_dl_history_peer ON download_history(peer_username);
CREATE INDEX IF NOT EXISTS idx_dl_history_at   ON download_history(completed_at DESC);

CREATE TABLE IF NOT EXISTS playlists (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    playlist_id  INTEGER NOT NULL,
    beets_id     INTEGER NOT NULL,
    position     INTEGER NOT NULL DEFAULT 0,
    added_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_playlist_tracks_playlist ON playlist_tracks(playlist_id);

CREATE TABLE IF NOT EXISTS liked_tracks (
    beets_id  INTEGER PRIMARY KEY,
    liked_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- ── Accounts ────────────────────────────────────────────────────────────────
-- The library itself is shared; what's per-user is playlists, likes, the
-- search-drawer tabs and the player queue. liked_tracks above predates
-- accounts and is only read once, to hand the old likes to the first admin.
CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_hash  TEXT    NOT NULL,
    is_admin       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS user_likes (
    user_id   INTEGER NOT NULL,
    beets_id  INTEGER NOT NULL,
    liked_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (user_id, beets_id)
);

CREATE TABLE IF NOT EXISTS user_kv (
    user_id  INTEGER NOT NULL,
    key      TEXT    NOT NULL,
    value    TEXT    NOT NULL,
    PRIMARY KEY (user_id, key)
);

-- Who downloaded a library track. Keyed by beets_id like playlists; tracks
-- that predate accounts simply have no row.
CREATE TABLE IF NOT EXISTS track_owner (
    beets_id  INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL,
    added_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

-- A shared speaker (e.g. the Raspberry Pi): one player that several users
-- control together. `token` is the cast client's credential.
CREATE TABLE IF NOT EXISTS shared_devices (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    token       TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS shared_device_members (
    device_id  TEXT    NOT NULL,
    user_id    INTEGER NOT NULL,
    PRIMARY KEY (device_id, user_id)
);

-- A jam on someone's own player: the host invites another user, who may
-- accept (status 'joined' — they then drive the host's queue) or decline
-- (the row is deleted). See accounts.jam_*.
CREATE TABLE IF NOT EXISTS jam_members (
    host_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'invited',   -- invited | joined
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (host_id, user_id)
);

-- Tracks tagged while MusicBrainz was down (metadata/mb_pending.py):
-- their year, album and cover came from Deezer for now and are checked
-- again once MusicBrainz answers.
CREATE TABLE IF NOT EXISTS mb_pending (
    path        TEXT PRIMARY KEY,
    added_at    REAL NOT NULL,
    tries       INTEGER NOT NULL DEFAULT 0
);

-- Lyrics per library track (see lyrics/service.py). `raw` is the text as
-- found; sync corrections are stored beside it, never baked into it.
CREATE TABLE IF NOT EXISTS lyrics (
    beets_id        INTEGER PRIMARY KEY,
    path            TEXT,
    source          TEXT    NOT NULL,             -- local|soulseek_sibling|soulseek|lrclib|none
    source_ref      TEXT,
    raw             TEXT,
    sync_status     TEXT    NOT NULL,             -- exact|adjusted|approx|plain|instrumental|none
    ref_duration    REAL,
    local_duration  REAL,
    scale           REAL    NOT NULL DEFAULT 1.0,
    offset_ms       INTEGER NOT NULL DEFAULT 0,   -- automatic correction
    user_offset_ms  INTEGER NOT NULL DEFAULT 0,   -- nudged by a listener
    tried           TEXT,                         -- sources searched, comma-separated
    fetched_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    retry_after     TEXT
);
"""

# ── Connection helper ─────────────────────────────────────────────────────────

def _row_factory(cursor: sqlite3.Cursor, row: tuple) -> dict:
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


@contextmanager
def get_conn(db_path: Path | None = None) -> Generator[sqlite3.Connection, None, None]:
    path = db_path or config.db_path if hasattr(config, "db_path") else config.data_dir / "music_manager.db"
    conn = sqlite3.connect(str(path))
    conn.row_factory = _row_factory
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    path = db_path or config.data_dir / "music_manager.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(SCHEMA)
        # Migrations for columns added after a table's first CREATE TABLE
        # shipped (executescript's IF NOT EXISTS won't add columns to an
        # existing table).
        for ddl in (
            "ALTER TABLE download_queue ADD COLUMN track INTEGER",
            "ALTER TABLE download_queue ADD COLUMN disc INTEGER",
            "ALTER TABLE download_queue ADD COLUMN user_id INTEGER",
            # What was asked for, before the chosen file's own name and tags:
            # another copy is looked for by this.
            "ALTER TABLE download_queue ADD COLUMN wanted_title TEXT",
            "ALTER TABLE download_queue ADD COLUMN wanted_artist TEXT",
            "ALTER TABLE playlists ADD COLUMN user_id INTEGER",
        ):
            try:
                conn.execute(ddl)
            except sqlite3.OperationalError:
                pass  # column already exists
        conn.commit()
    finally:
        conn.close()

# ── Search history ────────────────────────────────────────────────────────────

def record_search(query: str, filters: dict | None = None, result_count: int = 0) -> int:
    import json
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO search_history (query, filters_json, result_count) VALUES (?, ?, ?)",
            (query, json.dumps(filters) if filters else None, result_count),
        )
        return cur.lastrowid


def get_recent_searches(limit: int = 20) -> list[dict]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM search_history ORDER BY searched_at DESC LIMIT ?", (limit,)
        ).fetchall()

# ── Download queue ────────────────────────────────────────────────────────────

def enqueue_download(
    *,
    source: str,
    title: str,
    download_url: str,
    source_id: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    year: int | None = None,
    track: int | None = None,
    disc: int | None = None,
    label: str | None = None,
    genre: str | None = None,
    duration_seconds: int | None = None,
    fmt: str | None = None,
    bitrate_kbps: int | None = None,
    sample_rate_hz: int | None = None,
    bit_depth: int | None = None,
    file_size_bytes: int | None = None,
    quality_rating: int | None = None,
    priority: int = 50,
    candidates_json: str | None = None,
    user_id: int | None = None,
    wanted_title: str | None = None,
    wanted_artist: str | None = None,
) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO download_queue
               (source, source_id, title, artist, album, year, track, disc, label, genre,
                duration_seconds, format, bitrate_kbps, sample_rate_hz, bit_depth,
                file_size_bytes, quality_rating, download_url, priority, candidates_json, user_id,
                wanted_title, wanted_artist)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                source, source_id, title, artist, album, year, track, disc, label, genre,
                duration_seconds, fmt, bitrate_kbps, sample_rate_hz, bit_depth,
                file_size_bytes, quality_rating, download_url, priority, candidates_json, user_id,
                wanted_title, wanted_artist,
            ),
        )
        return cur.lastrowid


def get_queue(status: str | None = None, limit: int = 100) -> list[dict]:
    # `added_by` is the requesting user's name, shown next to each download.
    sql = ("SELECT q.*, u.username AS added_by FROM download_queue q "
           "LEFT JOIN users u ON u.id = q.user_id ")
    with get_conn() as conn:
        if status:
            return conn.execute(
                sql + "WHERE q.status=? ORDER BY q.priority DESC, q.created_at ASC LIMIT ?",
                (status, limit),
            ).fetchall()
        return conn.execute(
            sql + "ORDER BY q.priority DESC, q.created_at ASC LIMIT ?",
            (limit,),
        ).fetchall()


def update_download_status(
    download_id: int,
    status: str,
    *,
    progress_pct: float | None = None,
    local_path: str | None = None,
    error_message: str | None = None,
    navidrome_track_id: str | None = None,
    is_transcoded: bool | None = None,
) -> None:
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    fields: list[str] = ["status=?", "updated_at=?"]
    values: list[Any] = [status, now]

    if progress_pct is not None:
        fields.append("progress_pct=?")
        values.append(progress_pct)
    if local_path is not None:
        fields.append("local_path=?")
        values.append(local_path)
    if error_message is not None:
        fields.append("error_message=?")
        values.append(error_message)
    if navidrome_track_id is not None:
        fields.append("navidrome_track_id=?")
        values.append(navidrome_track_id)
    if is_transcoded is not None:
        fields.append("is_transcoded=?")
        values.append(int(is_transcoded))
    if status == DownloadStatus.COMPLETED:
        fields.append("completed_at=?")
        values.append(now)
    if status == DownloadStatus.FAILED:
        fields.append("retry_count=retry_count+1")

    values.append(download_id)
    # Progress of a transfer still running never undoes a cancel: the person
    # chose another copy, the old one must not come back as "downloading".
    keep = " AND status != 'cancelled'" if status == DownloadStatus.DOWNLOADING else ""
    with get_conn() as conn:
        conn.execute(
            f"UPDATE download_queue SET {', '.join(fields)} WHERE id=?{keep}",
            values,
        )


def cancel_download(download_id: int) -> None:
    update_download_status(download_id, DownloadStatus.CANCELLED)


def get_download(download_id: int) -> dict | None:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM download_queue WHERE id=?", (download_id,)
        ).fetchone()


def reset_stuck_downloads() -> int:
    """Reset items stuck in 'downloading' state (e.g. after a crash) back to 'queued'."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE download_queue SET status='queued', progress_pct=0 WHERE status='downloading'"
        )
        return cur.rowcount


def clear_finished_downloads() -> int:
    """Delete completed, failed, and cancelled entries. Returns number of rows deleted."""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM download_queue WHERE status IN ('completed', 'failed', 'cancelled')"
        )
        return cur.rowcount


def prune_old_downloads(done_days: int = 2, failed_days: int = 7) -> int:
    """Keep the download list short: finished downloads go after `done_days`,
    failed and cancelled ones after `failed_days` (the files stay in the
    library; only the list entry goes)."""
    with get_conn() as conn:
        cur = conn.execute(
            """DELETE FROM download_queue
               WHERE (status = 'completed' AND updated_at < strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))
                  OR (status IN ('failed', 'cancelled') AND updated_at < strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))""",
            (f"-{done_days} days", f"-{failed_days} days"),
        )
        return cur.rowcount


def delete_download_entry(download_id: int) -> bool:
    """Remove one finished, failed or cancelled entry from the list."""
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM download_queue WHERE id=? AND status IN ('completed', 'failed', 'cancelled')",
            (download_id,),
        )
        return cur.rowcount > 0


def get_next_queued() -> dict | None:
    """Return the highest-priority queued item."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM download_queue WHERE status='queued' ORDER BY priority DESC, created_at ASC LIMIT 1"
        ).fetchone()

# ── Search result cache ────────────────────────────────────────────────────────

def cache_search_results(cache_key: str, results_json: str, ttl_seconds: int = 300) -> None:
    from datetime import timedelta
    expires = (datetime.utcnow() + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO search_results_cache (cache_key, results_json, expires_at)
               VALUES (?,?,?)
               ON CONFLICT(cache_key) DO UPDATE SET results_json=excluded.results_json,
               cached_at=strftime('%Y-%m-%dT%H:%M:%SZ','now'), expires_at=excluded.expires_at""",
            (cache_key, results_json, expires),
        )


def get_cached_results(cache_key: str) -> str | None:
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT results_json FROM search_results_cache WHERE cache_key=? AND expires_at>?",
            (cache_key, now),
        ).fetchone()
    return row["results_json"] if row else None


def evict_expired_cache() -> int:
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM search_results_cache WHERE expires_at<=?", (now,)
        )
        return cur.rowcount

# ── MusicBrainz cache ────────────────────────────────────────────────────────

def mb_cache_get(key: str) -> str | None:
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT data_json FROM mb_cache WHERE key=? AND expires_at>?", (key, now)
        ).fetchone()
    return row["data_json"] if row else None


def mb_cache_prune() -> int:
    """Drops what has run out (kept answers nobody asked for again)."""
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        return conn.execute("DELETE FROM mb_cache WHERE expires_at<=?", (now,)).rowcount


def mb_cache_set(key: str, data_json: str, days: int = 7) -> None:
    from datetime import timedelta
    expires = (datetime.utcnow() + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO mb_cache (key, data_json, expires_at) VALUES (?,?,?)
               ON CONFLICT(key) DO UPDATE SET data_json=excluded.data_json,
               created_at=strftime('%Y-%m-%dT%H:%M:%SZ','now'), expires_at=excluded.expires_at""",
            (key, data_json, expires),
        )


# ── Key-value store ───────────────────────────────────────────────────────────

def kv_set(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO kv_store(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def kv_get(key: str) -> str | None:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM kv_store WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None


def kv_delete(key: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM kv_store WHERE key=?", (key,))


# ── Peer stats ────────────────────────────────────────────────────────────────

def record_peer_download(
    username: str,
    speed_kbps: float,
    *,
    success: bool = True,
    fmt: str = "",
) -> None:
    """Upsert peer download record; maintains rolling average speed."""
    now = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM peer_stats WHERE username=?", (username,)).fetchone()
        if row is None:
            formats = json.dumps([fmt] if fmt else [])
            conn.execute(
                """INSERT INTO peer_stats
                   (username, total_downloads, failed_downloads,
                    avg_speed_kbps, last_speed_kbps, best_speed_kbps,
                    formats_seen, last_seen_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    username,
                    1 if success else 0,
                    0 if success else 1,
                    speed_kbps if success else 0.0,
                    speed_kbps if success else 0.0,
                    speed_kbps if success else 0.0,
                    formats,
                    now,
                ),
            )
        else:
            total = row["total_downloads"] + (1 if success else 0)
            failed = row["failed_downloads"] + (0 if success else 1)
            if success and speed_kbps > 0:
                prev_count = row["total_downloads"]
                prev_avg = row["avg_speed_kbps"]
                new_avg = (prev_avg * prev_count + speed_kbps) / (prev_count + 1) if prev_count > 0 else speed_kbps
                best = max(row["best_speed_kbps"], speed_kbps)
                last_s = speed_kbps
            else:
                new_avg = row["avg_speed_kbps"]
                best = row["best_speed_kbps"]
                last_s = row["last_speed_kbps"]
            try:
                formats_list: list = json.loads(row["formats_seen"] or "[]")
            except Exception:
                formats_list = []
            if fmt and fmt not in formats_list:
                formats_list.append(fmt)
            conn.execute(
                """UPDATE peer_stats SET
                   total_downloads=?, failed_downloads=?,
                   avg_speed_kbps=?, last_speed_kbps=?, best_speed_kbps=?,
                   formats_seen=?, last_seen_at=?
                   WHERE username=?""",
                (total, failed, new_avg, last_s, best, json.dumps(formats_list), now, username),
            )


def get_peer_stats(username: str) -> dict | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM peer_stats WHERE username=?", (username,)).fetchone()


def list_peer_stats(limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        return conn.execute(
            """SELECT * FROM peer_stats
               ORDER BY avg_speed_kbps DESC, total_downloads DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()


def record_download_history(
    *,
    queue_id: int,
    source: str,
    title: str,
    artist: str | None = None,
    album: str | None = None,
    year: int | None = None,
    fmt: str | None = None,
    bitrate_kbps: int | None = None,
    peer_username: str | None = None,
    download_url: str | None = None,
    local_path: str | None = None,
    status: str,
    error_message: str | None = None,
) -> None:
    with get_conn() as conn:
        conn.execute(
            """INSERT OR IGNORE INTO download_history
               (queue_id, source, title, artist, album, year, format, bitrate_kbps,
                peer_username, download_url, local_path, status, error_message)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (queue_id, source, title, artist, album, year, fmt, bitrate_kbps,
             peer_username, download_url, local_path, status, error_message),
        )


def retry_download(download_id: int) -> bool:
    """Reset a failed/cancelled download back to queued so the worker picks it up."""
    with get_conn() as conn:
        result = conn.execute(
            """UPDATE download_queue
               SET status='queued', error_message=NULL, retry_count=0,
                   progress_pct=0.0, updated_at=(strftime('%Y-%m-%dT%H:%M:%SZ','now'))
               WHERE id=? AND status IN ('failed','cancelled')""",
            (download_id,),
        )
        return result.rowcount > 0


def repoint_download(download_id: int, *, download_url: str, source_id: str, fmt: str | None,
                     bitrate_kbps: int | None, sample_rate_hz: int | None, bit_depth: int | None,
                     file_size_bytes: int | None, quality_rating: int, candidates_json: str | None) -> bool:
    """Send a failed download to another copy of the same track and queue it again."""
    with get_conn() as conn:
        return conn.execute(
            """UPDATE download_queue
               SET download_url=?, source_id=?, format=?, bitrate_kbps=?, sample_rate_hz=?, bit_depth=?,
                   file_size_bytes=?, quality_rating=?, candidates_json=?, source='soulseek',
                   status='queued', error_message=NULL, retry_count=0, progress_pct=0.0,
                   updated_at=(strftime('%Y-%m-%dT%H:%M:%SZ','now'))
               WHERE id=? AND status IN ('failed','cancelled')""",
            (download_url, source_id, fmt, bitrate_kbps, sample_rate_hz, bit_depth, file_size_bytes,
             quality_rating, candidates_json, download_id)).rowcount > 0


def get_downloads_by_peer(username: str) -> list[dict]:
    """Return all downloads for a Soulseek peer, combining history + active queue."""
    prefix = f"soulseek://{username}/"
    with get_conn() as conn:
        # Permanent history (survives queue clears)
        history = conn.execute(
            """SELECT id, queue_id, title, artist, album, year, format, bitrate_kbps,
                      local_path, download_url, status, completed_at, error_message
               FROM download_history
               WHERE peer_username=?
               ORDER BY completed_at DESC""",
            (username,),
        ).fetchall()
        # Active queue items not yet in history (queued / downloading)
        active = conn.execute(
            """SELECT id, id AS queue_id, title, artist, album, year, format, bitrate_kbps,
                      local_path, download_url, status, completed_at, error_message
               FROM download_queue
               WHERE download_url LIKE ?
                 AND status NOT IN ('complete','failed','cancelled')
               ORDER BY created_at DESC""",
            (prefix + "%",),
        ).fetchall()
        # Deduplicate by queue_id (history wins over active)
        seen_queue_ids = {r["queue_id"] for r in history if r["queue_id"]}
        merged = list(history) + [r for r in active if r["id"] not in seen_queue_ids]
        return merged

# ── Playlists ─────────────────────────────────────────────────────────────────
# Playlists reference tracks by beets_id (the beets `items` table's row id,
# a separate SQLite database) rather than an FK; nothing in this file uses
# real foreign keys.

def create_playlist(name: str, user_id: int | None = None) -> int:
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO playlists (name, user_id) VALUES (?, ?)", (name, user_id))
        return cur.lastrowid


def playlist_owner(playlist_id: int) -> int | None:
    with get_conn() as conn:
        row = conn.execute("SELECT user_id FROM playlists WHERE id=?", (playlist_id,)).fetchone()
        return row["user_id"] if row else None


def list_playlists(user_id: int | None = None) -> list[dict]:
    with get_conn() as conn:
        return conn.execute(
            """SELECT p.id, p.name, p.created_at, p.updated_at,
                      COUNT(pt.id) AS songCount
               FROM playlists p
               LEFT JOIN playlist_tracks pt ON pt.playlist_id = p.id
               WHERE p.user_id IS ?
               GROUP BY p.id
               ORDER BY p.name COLLATE NOCASE""",
            (user_id,),
        ).fetchall()


def rename_playlist(playlist_id: int, name: str) -> bool:
    with get_conn() as conn:
        result = conn.execute(
            "UPDATE playlists SET name=?, updated_at=(strftime('%Y-%m-%dT%H:%M:%SZ','now')) WHERE id=?",
            (name, playlist_id),
        )
        return result.rowcount > 0


def delete_playlist(playlist_id: int) -> bool:
    with get_conn() as conn:
        conn.execute("DELETE FROM playlist_tracks WHERE playlist_id=?", (playlist_id,))
        result = conn.execute("DELETE FROM playlists WHERE id=?", (playlist_id,))
        return result.rowcount > 0


def get_playlist_tracks(playlist_id: int) -> list[dict]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT beets_id, position FROM playlist_tracks WHERE playlist_id=? ORDER BY position",
            (playlist_id,),
        ).fetchall()


def add_to_playlist(playlist_id: int, beets_id: int) -> None:
    """Add a track at the end; one already in the playlist stays where it is
    (a second copy would be removed together with the first, and reordering
    can't tell them apart)."""
    with get_conn() as conn:
        if conn.execute("SELECT 1 FROM playlist_tracks WHERE playlist_id=? AND beets_id=?",
                        (playlist_id, beets_id)).fetchone():
            return
        row = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS next_pos FROM playlist_tracks WHERE playlist_id=?",
            (playlist_id,),
        ).fetchone()
        conn.execute(
            "INSERT INTO playlist_tracks (playlist_id, beets_id, position) VALUES (?, ?, ?)",
            (playlist_id, beets_id, row["next_pos"]),
        )
        conn.execute(
            "UPDATE playlists SET updated_at=(strftime('%Y-%m-%dT%H:%M:%SZ','now')) WHERE id=?",
            (playlist_id,),
        )


def remove_from_playlist(playlist_id: int, beets_id: int) -> bool:
    with get_conn() as conn:
        result = conn.execute(
            "DELETE FROM playlist_tracks WHERE playlist_id=? AND beets_id=?",
            (playlist_id, beets_id),
        )
        return result.rowcount > 0


def reorder_playlist(playlist_id: int, ordered_beets_ids: list[int]) -> None:
    with get_conn() as conn:
        for pos, beets_id in enumerate(ordered_beets_ids):
            conn.execute(
                "UPDATE playlist_tracks SET position=? WHERE playlist_id=? AND beets_id=?",
                (pos, playlist_id, beets_id),
            )

# ── Liked tracks ─────────────────────────────────────────────────────────────

def toggle_liked(user_id: int, beets_id: int) -> bool:
    """Returns the new liked state (True = now liked, False = now unliked)."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM user_likes WHERE user_id=? AND beets_id=?", (user_id, beets_id)
        ).fetchone()
        if row:
            conn.execute("DELETE FROM user_likes WHERE user_id=? AND beets_id=?", (user_id, beets_id))
            return False
        conn.execute("INSERT INTO user_likes (user_id, beets_id) VALUES (?, ?)", (user_id, beets_id))
        return True


def get_liked_ids(user_id: int) -> set[int]:
    with get_conn() as conn:
        rows = conn.execute("SELECT beets_id FROM user_likes WHERE user_id=?", (user_id,)).fetchall()
        return {r["beets_id"] for r in rows}


def list_liked_track_ids(user_id: int) -> list[int]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT beets_id FROM user_likes WHERE user_id=? ORDER BY liked_at DESC", (user_id,)
        ).fetchall()
        return [r["beets_id"] for r in rows]


# ── Radio sources ────────────────────────────────────────────────────────────

RADIO_SOURCES = ("library", "liked", "mine")


def radio_track_ids(user_id: int | None, source: str) -> set[int] | None:
    """Track ids the radio may pick from, or None for no restriction.

    library — the whole library (None)
    liked   — this user's likes
    mine    — this user's likes plus every track in any of their playlists
    """
    if source not in ("liked", "mine") or user_id is None:
        return None
    with get_conn() as conn:
        ids = {r["beets_id"] for r in conn.execute(
            "SELECT beets_id FROM user_likes WHERE user_id=?", (user_id,))}
        if source == "mine":
            ids |= {r["beets_id"] for r in conn.execute(
                """SELECT pt.beets_id FROM playlist_tracks pt
                   JOIN playlists p ON p.id = pt.playlist_id
                   WHERE p.user_id = ?""", (user_id,))}
    return ids

