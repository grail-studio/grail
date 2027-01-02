from __future__ import annotations

import asyncio
import json
import os
import logging
import queue as _queue_mod
import re
import unicodedata
import signal
import re
import sys
import threading
import time as _time
from pathlib import Path
from typing import Any


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s: %(message)s",
)
logging.getLogger("musicbrainzngs").setLevel(logging.WARNING)

from flask import Flask, Response, g, jsonify, redirect, render_template, request, send_file, session, stream_with_context

from config import config
import settings
from database import (
    clear_finished_downloads,
    delete_download_entry,
    prune_old_downloads,
    get_download,
    get_queue,
    init_db,
    list_peer_stats,
    get_peer_stats,
    get_downloads_by_peer,
    retry_download,
    reset_stuck_downloads,
    kv_get,
    kv_set,
    create_playlist,
    list_playlists,
    rename_playlist,
    delete_playlist,
    get_playlist_tracks,
    add_to_playlist,
    remove_from_playlist,
    reorder_playlist,
    toggle_liked,
    get_liked_ids,
    list_liked_track_ids,
    playlist_owner,
)
import accounts
from downloader.manager import DownloadManager
from beets_library import BeetsLibrary
from player import found as found_speakers
from player import speakers as player_speakers
from player.devices import devices_bp, init_devices
from player.routes import init_player_routes, player_bp
from player.state import PlayerHub
from lyrics.routes import init_lyrics_routes, lyrics_bp
from lyrics.service import LyricsService
from search.engine import SearchEngine, SearchFilters
from search.models import rate_quality
from search.enricher import SearchEnricher
from search.musicbrainz import MBSearchClient
from search.catalog import Catalog
import sharing

logger = logging.getLogger(__name__)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = config.web.secret_key
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # disable static file caching

@app.context_processor
def _inject_version():
    try:
        import os
        js_files = ("i18n.js", "app.js", "recommendations.js", "library.js", "style.css", "artist-links.js", "lyrics.js")
        mtime = max(
            int(os.path.getmtime(os.path.join(app.static_folder, f)))
            for f in js_files
        )
    except OSError:
        mtime = 0
    return {"app_version": mtime}

import i18n


@app.context_processor
def _inject_lang():
    return {"lang": i18n.request_lang(), "languages": i18n.languages(),
            "i18n_v": i18n.catalog_version()}


app.jinja_env.globals["_"] = i18n.tr


@app.route("/i18n/<code>.js")
def i18n_words(code):
    """The words of one language for the web's scripts (see static/i18n.js)."""
    code = code if code in i18n.codes() else i18n.DEFAULT
    body = ("window.GRAIL_LANG=" + json.dumps(code) + ";window.GRAIL_WORDS="
            + json.dumps(i18n.catalog(code), ensure_ascii=False) + ";")
    resp = app.response_class(body, mimetype="application/javascript")
    resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


@app.template_filter("from_json")
def _from_json_filter(s: str) -> list:
    try:
        return json.loads(s or "[]")
    except Exception:
        return []

# ── Singletons (created once at startup) ─────────────────────────────────────

_search_engine: SearchEngine | None = None
_download_manager: DownloadManager | None = None
_catalog_inst: Catalog | None = None
_mb_client: MBSearchClient | None = None
_enricher_inst: SearchEnricher | None = None
_beets_library: BeetsLibrary | None = None
# Server-side PKCE store: {state: verifier} — avoids cross-origin cookie issues
_pkce_store: dict[str, str] = {}

# Single persistent event loop in a background thread so aiohttp sessions stay valid
_loop: asyncio.AbstractEventLoop = asyncio.new_event_loop()
threading.Thread(target=_loop.run_forever, daemon=True).start()

# Lyrics (lyrics/service.py). _beets is defined further down; looked up lazily.
_lyrics_service = LyricsService(lambda: _beets())

init_db()
app.secret_key = accounts.stable_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 90,
)

# Remember the highest track id before anything can be deleted: it is never
# given out again (beets_library.fresh_ids).
try:
    from beets_library import note_ids as _note_ids
    _note_ids()
except Exception:
    logger.warning("Could not note the highest track id", exc_info=True)

# On startup: reset any downloads that were mid-flight when the process last died
_stuck = reset_stuck_downloads()
if _stuck:
    logger.info("Reset %d stuck downloads back to queued", _stuck)

# Always start the download manager on startup so queued items from previous
# session are picked up immediately without waiting for a user request.
def _start_manager_bg():
    import time as _t; _t.sleep(1)  # let event loop settle
    _manager()
threading.Thread(target=_start_manager_bg, daemon=True).start()


# The Soulseek login from settings.yml goes to slskd if slskd lost it (a new
# slskd volume) — settings.yml is the one place it is kept.
def _soulseek_login_bg():
    from downloader import slskd_admin
    slskd_admin.sync_on_start()
threading.Thread(target=_soulseek_login_bg, daemon=True).start()

# Clear cached MusicBrainz search results on every startup so artist-credit
# parser fixes take effect immediately (rebuilt on the next search). Artist
# and area countries (search/country_block.py) are facts kept for weeks:
# re-checking hundreds of names at ~1 request/s after every restart left
# artist pages waiting and similar artists hidden.
with __import__("database").get_conn() as _c:
    _deleted = _c.execute("DELETE FROM mb_cache WHERE key NOT LIKE 'artist_country:%' "
                          "AND key NOT LIKE 'area_country:%'").rowcount
if _deleted:
    logger.info("Cleared %d stale MB cache entries on startup", _deleted)

# Once: Wikidata's artist countries next to what MusicBrainz said before.
threading.Thread(target=lambda: __import__("search.country_block", fromlist=["x"]).wikidata_sweep(),
                 daemon=True, name="wikidata-sweep").start()


def _auto_scan_library() -> None:
    """On startup, scan /music into beets DB if the library is empty."""
    import time as _t
    _t.sleep(3)  # let the rest of startup finish first
    try:
        b = _beets()
        if b and not b.is_available():
            # A fresh install: let beets make its tables, so the library
            # answers "empty" instead of failing until the first track lands.
            from beets.library import Library
            config.beets.db_path.parent.mkdir(parents=True, exist_ok=True)
            Library(str(config.beets.db_path), str(config.music_library_dir))
        if b and b.is_available():
            stats = b.get_stats()
            if stats.get("songCount", 0) == 0:
                lib_dir = Path(config.music_library_dir)
                logger.info("Beets DB empty on startup — auto-scanning %s", lib_dir)
                n = _scan_files_into_beets_db(lib_dir, config.beets.db_path)
                logger.info("Auto-scan complete: %d tracks added", n)
    except Exception as exc:
        logger.warning("Auto-scan on startup failed: %s", exc)


threading.Thread(target=_auto_scan_library, daemon=True).start()

import updates
updates.start_background()

# Tracks tagged from Deezer while MusicBrainz was down are finished once
# it answers again (metadata/mb_pending.py).
from metadata import mb_pending as _mb_pending
_mb_pending.start()

# Inbox: music dropped into the inbox folder or uploaded is filed like a
# download (inbox.py).
from inbox import inbox as _inbox, safe_relative as _inbox_rel, is_audio as _inbox_audio
_inbox.on_track_added = lambda beets_id: _lyrics_service.after_download(beets_id, "")
_inbox.start(_loop)

# Listen to every track once, in the background (sound.py): "Similar tracks"
# and the radio go by how tracks sound and their mood.
import sound as _sound
if __import__("os").environ.get("SOUND_ANALYSIS", "1") != "0":
    _sound.start()

# Read each track's lyrics (lyrics_sense.py): what the songs are about.
import lyrics_sense as _lyrics_sense
if __import__("os").environ.get("LYRICS_ANALYSIS", "1") != "0":
    _lyrics_sense.start()

# Write down each track's tune (hum.py): find a song by humming it.
import hum as _hum
if __import__("os").environ.get("HUM_ANALYSIS", "1") != "0":
    _hum.start()

# Measure how loud each track is (loudness.py): players even the tracks out.
import loudness as _loudness
_loudness.start()


def _run(coro, timeout: int = 60) -> Any:
    future = asyncio.run_coroutine_threadsafe(coro, _loop)
    return future.result(timeout=timeout)


def _engine() -> SearchEngine:
    global _search_engine
    if _search_engine is None:
        _search_engine = SearchEngine()
    return _search_engine


def _manager() -> DownloadManager:
    global _download_manager
    if _download_manager is None:
        _download_manager = DownloadManager()
        _download_manager.on_track_added = (
            lambda beets_id, item: _lyrics_service.after_download(beets_id, item.get("download_url") or "")
        )
        _download_manager.start(loop=_loop)
    return _download_manager






def _catalog() -> Catalog:
    global _catalog_inst
    if _catalog_inst is None:
        _catalog_inst = Catalog()
    return _catalog_inst


def _deezer():
    return _catalog().deezer


def _mb() -> MBSearchClient:
    global _mb_client
    if _mb_client is None:
        _mb_client = MBSearchClient()
    return _mb_client


def _enricher() -> SearchEnricher:
    global _enricher_inst
    if _enricher_inst is None:
        _enricher_inst = SearchEnricher(_mb())
    return _enricher_inst


def _beets() -> BeetsLibrary:
    global _beets_library
    if _beets_library is None:
        _beets_library = BeetsLibrary()
    return _beets_library


# ── Error helper ──────────────────────────────────────────────────────────────

def _err(message: str, code: int = 400) -> tuple[Response, int]:
    return jsonify({"error": i18n.tr_any(message)}), code


def _search_sources() -> list[str]:
    """Sources asked for (all by default), without YouTube when it is off."""
    asked = request.args.getlist("sources") or ["soulseek", "bandcamp", "youtube"]
    return [x for x in asked if x != "youtube" or config.ytdlp.enabled]


def _search_arg(name: str) -> str:
    """request.args.get(name, "") with one guard: a JS caller that builds
    `new URLSearchParams({..., album})` with album === undefined sends the
    literal text "undefined" as the value, not an absent param — found this
    riding along inside the actual Soulseek query text (search/engine.py
    joins every non-empty part into one string), silently zeroing out real
    results ("Курган — Запах железа" had 350 real hits, 0 through this bug).
    Fixed at the one vulnerable frontend call site too; this is the backend
    backstop so the same mistake can't reintroduce it from anywhere else."""
    val = request.args.get(name, "").strip()
    return "" if val.lower() in ("undefined", "null") else val


# ── Accounts & auth ───────────────────────────────────────────────────────────
# One shared library, many people. A browser signs in with a username and
# password (signed session cookie); a shared speaker's cast client instead
# presents its device token and can reach only the player endpoints.

_lb_client = None


def _listenbrainz():
    """One ListenBrainz client (similar artists by MusicBrainz id)."""
    global _lb_client
    if _lb_client is None:
        from search.listenbrainz import ListenBrainzClient
        _lb_client = ListenBrainzClient()
    return _lb_client


_PUBLIC_PATHS = ("/login", "/api/auth/login", "/api/auth/setup", "/api/auth/status",
                 "/sw.js", "/static/", "/favicon.ico", "/i18n/",
                 # Protocol v2: "is the server there?" with no database work, and
                 # a new speaker asking to be linked (an admin still has to add it).
                 "/api/health", "/api/speakers/pair",
                 # player/finder.py: has its own key (player/found.py)
                 "/api/finder/")
# What a speaker's token may touch — nothing else.
_DEVICE_PATHS = ("/api/player/stream", "/api/player/command", "/api/player/heartbeat",
                 "/api/player/state", "/api/stream/")


@app.before_request
def _require_login():
    g.user = None
    g.device = None
    path = request.path
    if path.startswith(_PUBLIC_PATHS):
        return None

    token = request.headers.get("X-Device-Token")
    if token:
        dev = accounts.device_by_token(token)
        if dev and path.startswith(_DEVICE_PATHS):
            g.device = dev
            return None
        return _err("Invalid device token", 401)

    uid = session.get("uid")
    user = accounts.get_user(uid) if uid else None
    if user:
        g.user = user
        return None

    if path.startswith("/api/"):
        return _err("Not signed in", 401)
    return redirect("/login" if accounts.user_count() else "/login?setup=1")


def _admin_only(fn):
    from functools import wraps

    @wraps(fn)
    def wrapper(*a, **kw):
        if not (g.user and g.user["is_admin"]):
            return _err("Admin only", 403)
        return fn(*a, **kw)
    return wrapper


def _uid() -> int:
    return g.user["id"]


@app.context_processor
def _inject_user():
    return {"current_user": getattr(g, "user", None)}


@app.context_processor
def _inject_grail_version():
    """About shows it: the release the image was built for (none from source)."""
    import os
    v = os.environ.get("GRAIL_VERSION", "")
    return {"grail_version": v if v not in ("", "dev") else ""}


@app.route("/login")
def login_page():
    if session.get("uid") and accounts.get_user(session["uid"]):
        return redirect("/")
    return render_template("login.html", setup=not accounts.user_count())


@app.route("/api/auth/status")
def api_auth_status():
    return jsonify({"needs_setup": not accounts.user_count()})


def _sign_in(user: dict) -> None:
    session.clear()
    session["uid"] = user["id"]
    session.permanent = True


@app.route("/api/auth/setup", methods=["POST"])
def api_auth_setup():
    """First-run only: creates the admin account. Closed once any user exists."""
    if accounts.user_count():
        return _err("Already set up", 403)
    data = request.get_json(silent=True) or {}
    try:
        user = accounts.create_user(data.get("username", ""), data.get("password", ""), is_admin=True)
    except accounts.AccountError as exc:
        return _err(str(exc))
    _sign_in(user)
    return jsonify(user)


_login_failures: dict[str, list[float]] = {}


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    import time as _t
    data = request.get_json(silent=True) or {}
    # Crude brute-force brake: 8 failures per 5 minutes per client address.
    ip = request.remote_addr or "?"
    recent = [t for t in _login_failures.get(ip, []) if _t.time() - t < 300]
    if len(recent) >= 8:
        return _err("Too many attempts, try again in a few minutes", 429)
    user = accounts.authenticate(data.get("username", ""), data.get("password", ""))
    if not user:
        _login_failures[ip] = recent + [_t.time()]
        return _err("Wrong username or password", 401)
    _login_failures.pop(ip, None)
    _sign_in(user)
    return jsonify(user)


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/auth/me")
def api_auth_me():
    return jsonify(g.user)


@app.route("/api/auth/password", methods=["POST"])
def api_auth_password():
    data = request.get_json(silent=True) or {}
    if not accounts.authenticate(g.user["username"], data.get("current", "")):
        return _err("Current password is wrong", 403)
    try:
        accounts.set_password(_uid(), data.get("new", ""))
    except accounts.AccountError as exc:
        return _err(str(exc))
    return jsonify({"ok": True})


@app.route("/api/users")
def api_users():
    """Names only — used for the 'added by' filter and tags."""
    return jsonify([{"id": u["id"], "username": u["username"]} for u in accounts.list_users()])


@app.route("/api/client_log", methods=["POST"])
def api_client_log():
    """Playback-log lines from a person's own device, written to the server log.
    Playback problems that happen only on a phone (iOS suspending the page, audio
    interruptions) leave no trace anywhere else; this makes them readable with
    `docker logs` without anyone having to copy text off the phone."""
    data = request.get_json(silent=True) or {}
    lines = data.get("lines") or []
    who = f"{g.user['username']}/{str(data.get('device', '?'))[-8:]}"
    for line in lines[:100]:
        logger.info("client[%s] %s", who, str(line)[:300])
    return jsonify({"ok": True})


@app.route("/api/me/drawer_tabs", methods=["GET", "PUT"])
def api_drawer_tabs():
    """The search drawer's open tabs, kept per account so every device of the
    same person shows the same searches (they used to live in each browser's
    localStorage, which is why devices disagreed)."""
    if request.method == "PUT":
        tabs = (request.get_json(silent=True) or {}).get("tabs")
        if not isinstance(tabs, list):
            return _err("tabs must be a list")
        accounts.user_kv_set(_uid(), "drawer_tabs", json.dumps(tabs[:30]))
        return jsonify({"ok": True})
    raw = accounts.user_kv_get(_uid(), "drawer_tabs")
    return jsonify({"tabs": json.loads(raw) if raw else []})


# ── Admin ────────────────────────────────────────────────────────────────────

@app.route("/admin")
def admin_page():
    if not g.user["is_admin"]:
        return redirect("/")
    return render_template("admin.html")


@app.route("/api/admin/users", methods=["GET", "POST"])
@_admin_only
def api_admin_users():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        try:
            user = accounts.create_user(data.get("username", ""), data.get("password", ""),
                                        is_admin=bool(data.get("is_admin")))
        except accounts.AccountError as exc:
            return _err(str(exc))
        return jsonify(user), 201
    return jsonify(accounts.list_users())


@app.route("/api/admin/users/<int:user_id>", methods=["PUT", "DELETE"])
@_admin_only
def api_admin_user(user_id: int):
    try:
        if request.method == "DELETE":
            if user_id == _uid():
                return _err("You can't delete yourself")
            accounts.delete_user(user_id)
            _hub.drop(f"u:{user_id}")
            return jsonify({"ok": True})
        data = request.get_json(silent=True) or {}
        if data.get("password"):
            accounts.set_password(user_id, data["password"])
        if "is_admin" in data:
            accounts.set_admin(user_id, bool(data["is_admin"]))
    except accounts.AccountError as exc:
        return _err(str(exc))
    return jsonify({"ok": True})


# ── Phone app: one-tap "get it", offline listens ────────────────────────────

@app.route("/api/get", methods=["POST"])
def api_get_best():
    """Download a track ({kind: "track", artist, title, album?}) or an album
    ({kind: "album", artist, album, year?}), taking the best search result
    (downloader/best.py). Answers at once with a job to poll."""
    from downloader import best
    data = request.get_json(silent=True) or {}
    kind = data.get("kind", "track")
    artist = (data.get("artist") or "").strip()
    if kind == "album":
        name = (data.get("album") or "").strip()
        if not name:
            return _err("album required")
        year = data.get("year")
        year = int(year) if str(year or "").isdigit() else None
        job = best.start(_loop, lambda jid: best.album(jid, _engine(), _manager(), _beets(), artist, name, year),
                         {"kind": "album", "artist": artist, "album": name})
    else:
        title = (data.get("title") or "").strip()
        if not title:
            return _err("title required")
        album = (data.get("album") or "").strip()
        youtube = bool(data.get("youtube"))
        if youtube and not config.ytdlp.enabled:
            return _err("YouTube is turned off in Settings")
        job = best.start(_loop, lambda jid: best.track(jid, _engine(), _manager(), _beets(), artist, title, album,
                                                       youtube=youtube),
                         {"kind": "track", "artist": artist, "title": title, "youtube": youtube})
    return jsonify(best.get(job)), 202


@app.route("/api/get/<job_id>")
def api_get_best_status(job_id: str):
    from downloader import best
    job = best.get(job_id)
    return jsonify(job) if job else _err("Not found", 404)


def _synced_plays_table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS synced_plays (
        id TEXT PRIMARY KEY, user_id INTEGER, beets_id INTEGER,
        played_at REAL, seconds REAL)""")


@app.route("/api/sync", methods=["POST"])
def api_sync():
    """Protocol v2, V8: what a phone collected without the server.
    {plays: [{id, track_id, played_at (unix s), seconds, and from newer apps
    track_seconds, finished, source (picked/queued/auto/radio), offline}]}. Each play counts
    once however often it is sent (`id`); answers the ids it has, so the
    phone can forget them. A play updates the radio's "last heard" order."""
    data = request.get_json(silent=True) or {}
    plays = data.get("plays") or []
    if not isinstance(plays, list):
        return _err("plays must be a list")
    uid = _uid()
    room = _hub.get(f"u:{uid}")
    accepted, fresh = [], []
    from database import get_conn
    with get_conn() as conn:
        _synced_plays_table(conn)
        for p in plays[:2000]:
            try:
                pid = str(p["id"])[:64]
                tid = int(p["track_id"])
                at = float(p["played_at"])
                secs = float(p.get("seconds") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            cur = conn.execute("INSERT OR IGNORE INTO synced_plays (id, user_id, beets_id, played_at, seconds) "
                               "VALUES (?,?,?,?,?)", (pid, uid, tid, at, secs))
            accepted.append(pid)
            if cur.rowcount:
                fresh.append((tid, at, secs, p))
    import listens
    for tid, at, secs, p in fresh:
        length = p.get("track_seconds")
        length = float(length) if isinstance(length, (int, float)) and length > 0 else None
        if listens.heard(secs, length):      # a skip doesn't count as heard for the radio
            room.note_played(tid, at)
        # The statistics: newer apps also send skips, how long the track is,
        # whether it was heard to the end and how it came to play.
        try:
            src = p.get("source") if isinstance(p.get("source"), str) else None
            ended = p.get("finished")
            listens.record_with_jam(uid, tid, at, secs, track_seconds=length, source=src, device="phone",
                           offline=bool(p.get("offline")), listen_id=str(p["id"])[:64],
                           ended=ended if isinstance(ended, bool) else None)
        except Exception:
            logger.warning("Listen not kept", exc_info=True)
    return jsonify({"accepted": accepted, "new": len(fresh)})


@app.route("/api/hum", methods=["POST"])
def api_hum():
    """Find a library track by its tune: the body is a recording (any format
    ffmpeg reads, up to 30 s) of someone humming, singing or whistling.
    {id, heard (seconds of tune heard), tracks: [track…, each with "fit" 0..1]}.
    Off (HUM_SEARCH=1 turns it on) while the matching is tuned: the tunes are
    still written down in the background meanwhile."""
    if __import__("os").environ.get("HUM_SEARCH") != "1":
        return _err("Hum a song isn't ready yet", 503)
    data = request.get_data(cache=False)
    if not data:
        return _err("No recording")
    if len(data) > 8 * 1024 * 1024:
        return _err("The recording is too long", 413)
    try:
        found = _hum.find(data, _uid())
    except Exception:
        logger.warning("Hum search failed", exc_info=True)
        return _err("Couldn't hear the recording")
    tracks = []
    for tid, dist in found["tracks"]:
        song = _beets().get_song(tid)
        if song:
            song["fit"] = round(max(0.0, 1.0 - dist / 3.0), 2)
            tracks.append(song)
    return jsonify({"id": found["id"], "heard": found["heard"], "tracks": tracks})


@app.route("/api/hum/<qid>/picked", methods=["POST"])
def api_hum_picked(qid):
    """The track the person took from a hum's answer: kept to learn from."""
    tid = (request.get_json(silent=True) or {}).get("track_id")
    if not isinstance(tid, int):
        return _err("track_id must be a number")
    return jsonify({"ok": _hum.picked(qid, tid, _uid())})


@app.route("/api/stats")
def api_stats():
    """What the signed-in person listened to most: ?period=week|month|year|all,
    &tz=minutes east of UTC (their clock, for the hours and the days)."""
    import listens
    tz = max(-900, min(900, request.args.get("tz", 0, type=int)))
    return jsonify(listens.stats(_uid(), request.args.get("period", "month"), tz_minutes=tz))


@app.route("/api/stats/span")
def api_stats_span():
    """What the signed-in person heard on one bar of the timeline:
    ?at=2026-12-28 | 2026-12 | 2026, &tz=minutes east of UTC."""
    import listens
    tz = max(-900, min(900, request.args.get("tz", 0, type=int)))
    return jsonify(listens.span(_uid(), request.args.get("at", ""), tz_minutes=tz))


@app.route("/api/stats/tracks")
def api_stats_tracks():
    """The tracks behind one stats row: ?kind=genre|style|theme|artist|country|decade
    &value=…&period=week|month|year|all."""
    import listens
    return jsonify(listens.heard_of(_uid(), request.args.get("kind", ""), request.args.get("value", ""),
                                    request.args.get("period", "month")))


@app.route("/api/artists/hidden")
def api_artists_hidden():
    """The artists this person hid, and (for the admin) the ones blocked for
    everyone."""
    import artist_blocks
    admin = bool(g.user and g.user["is_admin"])
    return jsonify({"hidden": artist_blocks.hidden(_uid()), "admin": admin,
                    "blocked": artist_blocks.blocked() if admin else []})


@app.route("/api/artists/hide", methods=["POST"])
def api_artists_hide():
    """{name, hidden: true|false}: out of (or back in) everything this person sees."""
    import artist_blocks
    if not g.user:
        return _err("Not signed in", 401)
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _err("name is required")
    return jsonify({"hidden": artist_blocks.hide(g.user["id"], name, bool(data.get("hidden", True)))})


@app.route("/api/artists/block", methods=["POST"])
@_admin_only
def api_artists_block():
    """{name, blocked: true|false}: the admin's block, for everyone: never
    downloaded, shown or played, like an artist from a blocked country."""
    import artist_blocks
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _err("name is required")
    return jsonify({"blocked": artist_blocks.block(name, bool(data.get("blocked", True)))})


@app.after_request
def _leave_out_hidden_artists(resp):
    """What this person hid is left out of every answer (library, search,
    Discover, moods, similar…), except the list of them itself and the
    player's own state (the queue stays as it was)."""
    try:
        if (not g.get("user") or resp.mimetype != "application/json" or resp.direct_passthrough
                or not request.path.startswith("/api/") or request.path.startswith(("/api/artists/", "/api/player/"))):
            return resp
        import artist_blocks
        folded = artist_blocks.hidden_set(g.user["id"])
        if not folded:
            return resp
        resp.set_data(json.dumps(artist_blocks.strip(resp.get_json(), folded), ensure_ascii=False))
    except Exception:
        logger.warning("Leaving out hidden artists failed", exc_info=True)
    return resp


@app.route("/api/health")
def api_health():
    """Answers instantly, signed in or not: clients check reachability
    (VPN on?) with a short timeout before anything else."""
    return jsonify({"ok": True, "time": _time.time()})


@app.route("/api/admin/devices", methods=["GET", "POST"])
@_admin_only
def api_admin_devices():
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        try:
            dev = accounts.create_shared_device(data.get("name", ""))
        except accounts.AccountError as exc:
            return _err(str(exc))
        return jsonify(dev), 201
    return jsonify(accounts.list_shared_devices(with_token=True))


@app.route("/api/admin/devices/<dev_id>", methods=["PUT", "DELETE"])
@_admin_only
def api_admin_device(dev_id: str):
    if not accounts.get_shared_device(dev_id):
        return _err("Not found", 404)
    if request.method == "DELETE":
        accounts.delete_shared_device(dev_id)
        _hub.drop(f"d:{dev_id}")
        player_speakers.forget(dev_id)
        found_speakers.forget(dev_id)
        return jsonify({"ok": True})
    data = request.get_json(silent=True) or {}
    if "members" in data:
        accounts.set_shared_device_members(dev_id, [int(i) for i in data["members"]])
    if data.get("rotate_token"):
        return jsonify({"token": accounts.rotate_shared_device_token(dev_id)})
    return jsonify({"ok": True})


# ── Pages ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return redirect("/recommendations")


@app.route("/library")
def library():
    return render_template("library.html")


@app.route("/api/settings/sources", methods=["GET"])
def api_sources_get():
    """Which download sources are on, and whether Soulseek is connected."""
    import urllib.request
    from search.engine import TOGGLED_SOURCES, disabled_sources
    off = disabled_sources()
    soulseek = {"connected": False, "user": None}
    try:
        req = urllib.request.Request(config.slskd.url + config.slskd.endpoint("/server"),
                                     headers={"X-API-Key": config.slskd.api_key})
        with urllib.request.urlopen(req, timeout=4) as r:
            st = json.load(r)
        soulseek = {"connected": bool(st.get("isLoggedIn") or st.get("isConnected")),
                    "user": st.get("username")}
    except Exception:
        pass
    return jsonify({"sources": {s: s not in off for s in TOGGLED_SOURCES}, "soulseek": soulseek})


@app.route("/api/settings/sources", methods=["PUT"])
@_admin_only
def api_sources_put():
    from search.engine import TOGGLED_SOURCES, disabled_sources
    data = request.get_json(silent=True) or {}
    off = disabled_sources()
    for src, on in (data.get("sources") or {}).items():
        if src in TOGGLED_SOURCES:
            (off.discard if on else off.add)(src)
    kv_set("sources_off", json.dumps(sorted(off)))
    return api_sources_get()


@app.route("/downloads")
def downloads_page():
    """Searches still open and the server's downloads, on one page (as in the app)."""
    return render_template("downloads.html")


@app.route("/recommendations")
def recommendations_page():
    return render_template("recommendations.html")


# ── Search API ────────────────────────────────────────────────────────────────

@app.route("/api/cover")
def api_cover():
    item_id = request.args.get("id", "")
    size = int(request.args.get("size", 300))
    if not item_id:
        return _err("Missing id", 400)
    return _cover_placeholder()


def _search_leave_out():
    """For file searches (Soulseek, YouTube): a cleaner for result lists that
    drops what this person hid, what the admin blocked and what is by an
    artist from a blocked country (as far as already known: no waiting)."""
    import artist_blocks
    from search import country_block
    folded = artist_blocks.hidden_set(g.user["id"] if g.get("user") else None) | {artist_blocks._fold(n) for n in artist_blocks.blocked()}

    def clean(results: list[dict]) -> list[dict]:
        names = list({p for r in results for p in country_block.split_artists(r.get("artist") or "")})
        try:
            known, _ = _run(country_block.blocked(names, wait=0), timeout=3) if names else (set(), set())
        except Exception:
            known = set()
        out = folded | {artist_blocks._fold(n) for n in known}
        return artist_blocks.strip(results, out) if out else results
    return clean


@app.route("/api/search")
def api_search():
    artist = _search_arg("artist")
    album = _search_arg("album")
    track = _search_arg("track")
    label = request.args.get("label", "")
    year_str = request.args.get("year", "")
    year = int(year_str) if year_str.isdigit() else None

    filters = SearchFilters(
        min_quality=int(request.args.get("min_quality", 1)),
        flac_only=request.args.get("flac_only", "false").lower() == "true",
        sources=_search_sources(),
        year_from=int(y) if (y := request.args.get("year_from", "")).isdigit() else None,
        year_to=int(y) if (y := request.args.get("year_to", "")).isdigit() else None,
        genre=request.args.get("genre") or None,
        duration_type=request.args.get("duration_type") or None,
    )

    if not any([artist, album, track, label, year]):
        return _err("Provide at least one search term")
    if _artist_blocked(artist):
        return jsonify([])
    clean = _search_leave_out()

    try:
        results, reference = _run(_engine().search(
            artist=artist, album=album, track=track,
            label=label, year=year, filters=filters,
        ), timeout=100)
    except Exception as exc:
        logger.exception("Search error")
        return _err(str(exc), 500)

    scorer = _enricher()
    if track:
        # The order a one-tap Get would try them in: best sound of the right
        # song first (downloader/best.py).
        from downloader import best
        results = [r for yt in (False, True) for _, r in best.rank(
            _engine(), [r for r in results if (r.source == "youtube") == yt], reference, artist, track, youtube=yt)]
    output = []
    for r in results:
        d = r.to_dict()
        d["precise_score"] = scorer.score(
            r, reference=reference, title=track, artist=artist
        ).to_dict()
        if reference:
            d["mb_reference"] = {
                "mbid": reference.mbid,
                "title": reference.title,
                "artist": reference.artist,
                "album": reference.album,
                "year": reference.year,
                "duration_ms": reference.duration_ms,
                "label": reference.label,
                "isrc": reference.isrc,
                "score": reference.score,
                "cover_art_url": reference.cover_art_url,
            }
        output.append(d)
    return jsonify(clean(output))


@app.route("/api/search/stream")
def api_search_stream():
    """SSE endpoint — yields search results as they arrive (Soulseek updates every ~2.5s)."""
    artist = _search_arg("artist")
    album  = _search_arg("album")
    track  = _search_arg("track")
    label  = request.args.get("label", "")
    year_str = request.args.get("year", "")
    year = int(year_str) if year_str.isdigit() else None

    filters = SearchFilters(
        min_quality=int(request.args.get("min_quality", 1)),
        flac_only=request.args.get("flac_only", "false").lower() == "true",
        sources=_search_sources(),
        year_from=int(y) if (y := request.args.get("year_from", "")).isdigit() else None,
        year_to=int(y)   if (y := request.args.get("year_to",   "")).isdigit() else None,
        genre=request.args.get("genre") or None,
        duration_type=request.args.get("duration_type") or None,
    )

    if not any([artist, album, track, label, year]):
        return _err("Provide at least one search term")

    result_q: _queue_mod.Queue = _queue_mod.Queue()
    scorer = _enricher()
    clean = _search_leave_out()

    def _enrich_batch(results, reference):
        out = []
        for r in results:
            d = r.to_dict()
            d["precise_score"] = scorer.score(r, reference=reference, title=track, artist=artist).to_dict()
            if reference:
                d["mb_reference"] = {
                    "mbid": reference.mbid, "title": reference.title,
                    "artist": reference.artist, "album": reference.album,
                    "year": reference.year, "duration_ms": reference.duration_ms,
                    "label": reference.label, "isrc": reference.isrc,
                    "score": reference.score, "cover_art_url": reference.cover_art_url,
                }
            out.append(d)
        return out

    async def _run_stream_impl(cancel_event: threading.Event) -> None:
        try:
            engine = _engine()
            reference = None
            if artist:
                try:
                    reference = await engine.enricher.find_reference(artist=artist, title=track, album=album)
                    if reference:
                        logger.info("MB reference (stream): '%s - %s' score=%d", reference.artist, reference.title, reference.score)
                except Exception as exc:
                    logger.warning("MB lookup failed (stream): %s", exc)

            mb_ok = reference and reference.score >= 80
            search_artist = (reference.artist if mb_ok and artist else None) or artist
            search_track  = (reference.title  if mb_ok and track  else None) or track
            expected_duration_s = (reference.duration_ms // 1000) if (reference and reference.duration_ms) else None

            active_sources = [s for s in config.search.source_priority if s in filters.sources]

            # Non-soulseek sources run in background tasks and post their
            # results the moment they arrive. They used to be collected only
            # after the Soulseek poll loop ended (up to 30s), so the drawer
            # looked like "only YouTube" or "nothing" depending on timing.
            async def _other_source(src: str) -> None:
                extra = {"expected_duration_s": expected_duration_s} if src == "youtube" else {}
                try:
                    results = await asyncio.wait_for(
                        engine._source_map[src].search(
                            artist=artist, album=album, track=track, label=label, year=year, **extra
                        ),
                        timeout=40,
                    ) or []
                    if cancel_event.is_set():
                        return
                    for r in results:
                        if r.quality_rating == 0:
                            r.quality_rating = rate_quality(r.format, r.bitrate_kbps, r.sample_rate_hz, r.bit_depth)
                    filtered = engine._apply_filters(results, filters)
                    filtered.sort(key=lambda r: r.sort_key)
                    if filtered:
                        result_q.put({"type": "results", "source": src,
                                      "replace": False,
                                      "results": _enrich_batch(filtered, reference)})
                except Exception as exc:
                    logger.warning("Stream source %s error: %s", src, exc)

            other_tasks = [
                asyncio.create_task(_other_source(src))
                for src in active_sources
                if src != "soulseek" and src in engine._source_map
            ]

            # Soulseek: stream incremental results via async generator.
            # Break as soon as the client disconnects (cancel_event set by _generate finally).
            if "soulseek" in active_sources and "soulseek" in engine._source_map:
                sl = engine._source_map["soulseek"]
                async for batch in sl.search_polling(
                    artist=search_artist, album=album, track=search_track,
                    expected_duration_s=expected_duration_s,
                ):
                    if cancel_event.is_set():
                        logger.debug("Search cancelled — client disconnected")
                        for t in other_tasks:
                            t.cancel()
                        return  # triggers search_polling finally → deletes slskd search
                    filtered = engine._apply_filters(batch, filters)
                    filtered.sort(key=lambda r: r.sort_key)
                    if filtered:
                        result_q.put({"type": "results", "source": "soulseek",
                                      "replace": True,
                                      "results": _enrich_batch(filtered, reference)})

            if other_tasks:
                await asyncio.gather(*other_tasks, return_exceptions=True)
            if cancel_event.is_set():
                return

            result_q.put({"type": "done"})
        except Exception as exc:
            logger.exception("Stream search error: %s", exc)
            try:
                result_q.put_nowait({"type": "error", "message": str(exc)})
            except Exception:
                pass

    # cancel_event is set by _generate()'s finally block when the client
    # disconnects.  _run_stream() checks it between each polling batch and
    # breaks out of search_polling early, releasing _search_sem promptly.
    cancel_event = threading.Event()

    async def _run_stream_cancellable():
        try:
            await _run_stream_impl(cancel_event)
        except asyncio.CancelledError:
            logger.debug("Search coroutine cancelled")

    asyncio.run_coroutine_threadsafe(_run_stream_cancellable(), _loop)

    def _generate():
        import time as _time
        deadline = _time.time() + 75
        # Immediate ping so client/proxy knows the stream is alive
        yield ": ping\n\n"
        try:
            if _artist_blocked(artist):
                yield f"data: {json.dumps({'type': 'done'})}\n\n"
                return
            while _time.time() < deadline:
                try:
                    msg = result_q.get(timeout=5)
                except _queue_mod.Empty:
                    yield ": keepalive\n\n"
                    continue
                if msg.get("type") == "results":
                    msg["results"] = clean(msg.get("results") or [])
                yield f"data: {json.dumps(msg)}\n\n"
                if msg.get("type") in ("done", "error"):
                    break
        finally:
            # Client disconnected or stream ended — tell the async task to stop
            cancel_event.set()

    return Response(
        stream_with_context(_generate()),
        mimetype="text/event-stream",
        # "Connection" is hop-by-hop and PEP 3333 forbids a WSGI app from
        # setting it — waitress rejects the whole response if we do (the dev
        # server didn't). Same fix as the player SSE feed in player/routes.py.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.route("/api/search/album")
def api_search_album():
    artist = request.args.get("artist", "").strip()
    album = request.args.get("album", "").strip()
    if not album and not artist:
        return _err("Provide artist or album")
    from search.album_match import album_reference, annotate_results
    from search.engine import disabled_sources
    if "soulseek" in disabled_sources():
        return jsonify([])

    async def _search_with_reference():
        # The tracklist is fetched while Soulseek searches, so it costs no time.
        ref_task = asyncio.ensure_future(album_reference(artist, album))
        results = await _engine()._soulseek.search_album(artist=artist, album=album)
        try:
            reference = await ref_task
        except Exception:
            reference = None
        return annotate_results(results, reference, artist=artist, album=album), reference

    try:
        results, reference = _run(_search_with_reference(), timeout=75)
        # A bare list, as before; the tracklist rides along in each folder's "match".
        return jsonify(results)
    except Exception as exc:
        logger.exception("Album search error")
        return _err(str(exc), 500)


@app.route("/api/download/album", methods=["POST"])
def api_download_album():
    data = request.json or {}
    username = data.get("username", "").strip()
    files = data.get("files", [])
    artist = data.get("artist", "")
    album = data.get("album", "")
    year_raw = data.get("year")
    year = int(year_raw) if str(year_raw or "").isdigit() else None
    if not username or not files:
        return _err("username and files required")
    # Tracks already in the library (same album, or same length) are
    # skipped, so getting an album you have one song of doesn't download
    # that song twice.
    have = _beets().tracks_exist([(_album_file_title(f, artist), artist, album, f.get("duration_seconds"))
                                  for f in files])
    skipped = [_album_file_title(f, artist) for f, h in zip(files, have) if h]
    files = [f for f, h in zip(files, have) if not h]
    # Canonical title/track resolution happens once, uniformly, in the
    # post-download pipeline (PostProcessor._resolve_gaps) — no need to
    # pre-resolve here.
    ids = _manager().enqueue_album(
        username=username, files=files, artist=artist, album=album, year=year
    ) if files else []
    return jsonify({"enqueued": len(ids), "ids": ids, "skipped": skipped})


def _album_file_title(f: dict, artist: str) -> str:
    """The song a file of an album folder holds: its tracklist match when the
    folder was matched (search/album_match.py), else the file name without
    track number and a leading "Artist - "."""
    if f.get("album_track"):
        return f["album_track"]
    name = (f.get("filename") or "").replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    name = re.sub(r"^\s*(?:\d{1,3}|[A-Za-z]\d{1,2})[\s._-]+", "", name)
    if artist and name.lower().startswith(artist.lower()):
        name = re.sub(r"^\s*[-–—:]\s*", "", name[len(artist):])
    return name.strip()


@app.route("/api/browse/find_album")
def api_browse_find_album():
    """Browse a user then find the best-matching folder for an album (fuzzy)."""
    username = request.args.get("username", "").strip()
    artist = request.args.get("artist", "").strip()
    album = request.args.get("album", "").strip()
    if not username or not album:
        return _err("username and album required")
    from search.soulseek import SoulseekSearcher
    try:
        from search.album_match import album_reference, annotate_results
        dirs = _run(_engine()._soulseek.browse_user(username, timeout=60), timeout=75)
        match = SoulseekSearcher.find_album_dir(dirs, album=album, artist=artist)
        if match:
            try:
                reference = _run(album_reference(artist, album), timeout=30)
            except Exception:
                reference = None
            annotate_results([match], reference, artist=artist, album=album)
        return jsonify({"match": match, "all_dirs": dirs})
    except Exception as exc:
        logger.exception("Browse find album error")
        return _err(str(exc), 500)


@app.route("/api/peers")
def api_peers():
    limit = int(request.args.get("limit", 50))
    rows = list_peer_stats(limit)
    return jsonify([dict(r) for r in rows])


@app.route("/peers")
def peers_page():
    rows = list_peer_stats(100)
    return render_template("peers.html", peers=[dict(r) for r in rows])


@app.route("/peers/<username>")
def peer_browse_page(username: str):
    stats = get_peer_stats(username)
    downloads = get_downloads_by_peer(username)
    return render_template(
        "peer_browse.html",
        username=username,
        stats=dict(stats) if stats else None,
        downloads=[dict(d) for d in downloads],
    )


@app.route("/api/peers/<username>/browse")
def api_peer_browse(username: str):
    """Browse a specific peer's shared files (used by the peer browse page)."""
    timeout = float(request.args.get("timeout", 90))
    try:
        dirs = _run(
            _engine()._soulseek.browse_user(username, timeout=timeout),
            timeout=timeout + 15,
        )
        logger.info("Browse %s returned %d directories", username, len(dirs) if dirs else 0)
        return jsonify(dirs)
    except Exception as exc:
        logger.exception("Peer browse error for %s", username)
        return _err(str(exc), 500)

@app.route("/api/downloads/<int:download_id>/retry", methods=["POST"])
def api_retry_download(download_id: int):
    ok = retry_download(download_id)
    return jsonify({"ok": ok})


@app.route("/api/downloads/<int:download_id>/elsewhere", methods=["POST"])
def api_download_elsewhere(download_id: int):
    """A failed Soulseek download from somebody else (downloader/best.py).
    Answers with a job to poll at /api/get/<id>."""
    from downloader import best
    item = get_download(download_id)
    if not item:
        return _err("Not found", 404)
    waiting = item["status"] in ("queued", "downloading") and _download_manager is not None \
        and _download_manager.waiting(download_id)
    if item["status"] not in ("failed", "cancelled") and not waiting:
        return _err("This download hasn't failed", 409)
    if waiting:
        # Still in someone's queue: stop asking them; the search below waits
        # until the worker has let go of it before pointing it elsewhere.
        _manager().cancel(download_id)
    item = dict(get_download(download_id) or item)
    job = best.start(_loop, lambda jid: best.elsewhere(jid, _engine(), _manager(), item),
                     {"kind": "track", "artist": item.get("wanted_artist") or item.get("artist"),
                      "title": item.get("wanted_title") or item.get("title")})
    return jsonify(best.get(job)), 202


@app.route("/api/peers/<username>/download_folder", methods=["POST"])
def api_peer_download_folder(username: str):
    """Download all audio files in a specific folder from a peer."""
    data = request.get_json(silent=True) or {}
    files = data.get("files", [])   # list of {filename, size, format, bitrate_kbps, ...}
    artist = data.get("artist", "")
    album = data.get("album", "")
    year = data.get("year")

    if not files:
        return _err("No files provided")

    # Canonical title/track resolution happens once, uniformly, in the
    # post-download pipeline (PostProcessor._resolve_gaps) — no need to
    # pre-resolve here.
    queued = []
    for f in files:
        filename: str = f.get("filename", "")
        if not filename:
            continue
        stem = filename.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
        inferred_title = f.get("title") or stem

        url = f"soulseek://{username}/{filename}"
        _manager().enqueue(
            source="soulseek",
            title=inferred_title,
            artist=artist,
            album=album,
            year=int(year) if year else None,
            track=f.get("track"),
            format=f.get("format", ""),
            bitrate_kbps=f.get("bitrate_kbps"),
            sample_rate_hz=f.get("sample_rate_hz"),
            bit_depth=f.get("bit_depth"),
            file_size_bytes=f.get("size"),
            quality_rating=f.get("quality_rating", 0),
            download_url=url,
        )
        queued.append({"title": inferred_title, "url": url})

    return jsonify({"queued": len(queued), "items": queued})


# ── MusicBrainz API ──────────────────────────────────────────────────────────

@app.route("/api/mb/artist")
def api_mb_artist_search():
    q = request.args.get("q", "").strip()
    if not q:
        return _err("q is required")
    try:
        artists = _run(_mb().search_artists(q, limit=int(request.args.get("limit", 10))), timeout=15)
        return jsonify([a.to_dict() for a in artists])
    except Exception as exc:
        # Best-effort enrichment: artist-links.js fires one of these per
        # multi-artist credit while rendering a list, so a burst easily trips
        # MusicBrainz's 1 req/sec limit. A 500 made those render as failures;
        # an empty list just means "couldn't verify this split", which every
        # caller already handles.
        logger.warning("MB artist search failed for %r: %s", q, exc)
        return jsonify([])


# ── Suggestions & Artist pages ────────────────────────────────────────────────
# All catalog data here comes from Deezer (see search/deezer.py for why).

@app.route("/api/suggest")
def api_suggest():
    """Dropdown suggestions. type: all | artist | track."""
    q = request.args.get("q", "").strip()
    suggest_type = request.args.get("type", "all")
    artists: list[dict] = []
    tracks: list[dict] = []
    if len(q) < 2:
        return jsonify({"artists": artists, "tracks": tracks})

    async def _fetch():
        dz = _deezer()
        want_a = suggest_type in ("all", "artist")
        want_t = suggest_type in ("all", "track")
        a, t = await asyncio.gather(
            dz.search("artists", q, 0, 8) if want_a else asyncio.sleep(0, {"items": []}),
            dz.search("tracks", q, 0, 8) if want_t else asyncio.sleep(0, {"items": []}),
        )
        return a["items"], t["items"]

    try:
        found_a, found_t = _run(_fetch(), timeout=10)
        artists = [{"name": a["name"], "image_url": a["image_url"], "fans": a["fans"]} for a in found_a]
        tracks = [{"title": t["title"], "artist": t["artist"]} for t in found_t]
    except Exception as exc:
        logger.warning("Suggest error: %s", exc)
    # Blocked-country artists out; suggestions come per keystroke, so the
    # wait is short and names not checked by then are left out too.
    try:
        from search import country_block
        hidden = _run(country_block.hidden_names([a["name"] for a in artists] +
                                                 [t["artist"] for t in tracks], wait=1.5), timeout=3)
        artists = [a for a in artists if a["name"] not in hidden]
        tracks = [t for t in tracks if t["artist"] not in hidden]
    except Exception:
        pass
    return jsonify({"artists": artists, "tracks": tracks})


_BY_QUERY = re.compile(r"^(.{2,}?)\s+by\s+(.{2,})$", re.I)


def _fold_name(s: str) -> str:
    return re.sub(r"\W+", "", unicodedata.normalize("NFKD", s).casefold())


@app.route("/api/search/catalog")
def api_search_catalog():
    """Full results for the Discover search page — one kind per call
    (artists / tracks / albums) so each tab loads and pages on its own."""
    q = request.args.get("q", "").strip()
    kind = request.args.get("type", "tracks")
    if kind not in ("artists", "tracks", "albums"):
        return _err("type must be artists, tracks or albums")
    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = int(request.args.get("limit", 50))
    except ValueError:
        return _err("offset and limit must be numbers")
    if len(q) < 2:
        return jsonify({"items": [], "total": 0})
    # The first page of tracks also asks YouTube, for songs no catalogue
    # carries (search/youtube.py catalog_videos).
    also_yt = kind == "tracks" and offset == 0 and len(q) >= 3

    from search import country_block

    async def _by_first(page_task):
        """"Let it Happen by Ares Wraich": Deezer reads it as words and misses
        the song. The first page also asks "<artist> <title>" and puts that
        artist's results first; "Stand by Me" finds no artist "Me" and stays."""
        m = _BY_QUERY.match(q) if kind in ("tracks", "albums") and offset == 0 else None
        if not m:
            return await page_task
        title, artist = m.group(1).strip(), m.group(2).strip()
        alt_task = asyncio.ensure_future(_deezer().search(kind, f"{artist} {title}", 0, 10))
        page = await page_task
        try:
            alt = await alt_task
        except Exception:
            return page
        want = _fold_name(artist)
        first = [i for i in alt.get("items") or [] if want and want in _fold_name(i.get("artist") or "")]
        if first:
            seen = {(i.get("artist"), i.get("title")) for i in first}
            page["items"] = first + [i for i in page.get("items") or [] if (i.get("artist"), i.get("title")) not in seen]
        return page

    async def _both():
        dz = _by_first(asyncio.ensure_future(_deezer().search(kind, q, offset, limit)))
        if not also_yt:
            return await dz, []
        from search import youtube as yt
        yt_task = asyncio.ensure_future(asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, yt.catalog_videos, q), 6))
        page = await dz
        # Deezer's artists start being checked while YouTube answers.
        await country_block.blocked([i.get("artist") or "" for i in page.get("items") or []], wait=0)
        try:
            return page, await yt_task
        except Exception as exc:
            logger.info("YouTube search for %r: %s", q, exc)
            return page, []

    try:
        page, yt_items = _run(_both(), timeout=14)
    except Exception as exc:
        logger.warning("Catalog search failed for %r: %s", q, exc)
        return _err("Search is unavailable right now", 502)
    items = page.get("items") or []
    page["next_offset"] = offset + len(items)   # paging goes by what Deezer gave
    if yt_items:
        items = _with_youtube_songs(q, items, yt_items)
    # Artists from a blocked country are left out of search too. One not
    # checked yet after the wait is left out only when the result is in
    # Cyrillic (it shows on a later search once checked); Latin results of
    # unchecked artists stay, or a plain English search comes back empty.
    names = [(i.get("name") if kind == "artists" else i.get("artist")) or "" for i in items]
    parts_all = list({p for n in names for p in country_block.split_artists(n)})
    # Every artist is checked, Latin names too (Russian ones often are).
    # Up to 2 s here; whatever is still unchecked then is left out and the
    # reply says "checking": the app asks again a moment later and gets them
    # once known. With final=1 (its last ask) unchecked Latin ones show, so
    # a MusicBrainz that does not answer doesn't empty the search.
    final = request.args.get("final") == "1"
    try:
        blocked, unchecked = _run(country_block.blocked(parts_all, wait=2), timeout=5)
    except Exception:
        # Not even the check answered: Cyrillic results wait for a later
        # search rather than let Russian ones through.
        blocked, unchecked = set(), set(parts_all)

    def _waits(item: dict, name: str) -> bool:
        """Not checked yet, and not shown until it is."""
        parts = country_block.split_artists(name)
        if not any(p in unchecked for p in parts):
            return False
        text = " ".join(str(item.get(k) or "") for k in ("name", "artist", "title", "album"))
        return not final or re.search(r"[а-яё]", text, re.I) is not None

    def _hide(item: dict, name: str) -> bool:
        return any(p in blocked for p in country_block.split_artists(name)) or _waits(item, name)

    page["items"] = [i for i, n in zip(items, names) if not _hide(i, n)]
    if not final and any(_waits(i, n) for i, n in zip(items, names)):
        page["checking"] = True
    # What was asked for is blocked: everything was hidden, or a hidden
    # artist's name is in what was typed. A few hidden among many say nothing.
    hidden = [n for i, n in zip(items, names) if any(p in blocked for p in country_block.split_artists(n))]
    def _ws(t: str) -> set[str]:
        return {w for w in re.findall(r"\w+", t.casefold()) if len(w) > 2} - {"the", "and", "feat", "band"}
    typed = _ws(q)
    if hidden and offset == 0 and (not page["items"] or any(_ws(h) & typed for h in hidden)):
        page["blocked"] = True
    return jsonify(page)


def _with_youtube_songs(q: str, items: list[dict], yt_items: list[dict]) -> list[dict]:
    """Deezer's tracks plus up to three YouTube videos that Deezer doesn't
    have and whose artist and title cover every typed word (each the start of
    one of theirs, і/и and ь aside: "піздуй" fits "пиздуй", "уходиш"
    "Уходишь"). They go after Deezer's first two; videos that don't fit are
    left out, YouTube pads its answer with whatever."""
    import re as _re
    fold = str.maketrans({"і": "и", "ї": "и", "ы": "и", "є": "е", "ё": "е", "ґ": "г", "ь": None, "ъ": None, "'": None, "’": None})

    def words(s: str) -> list[str]:
        return _re.sub(r"[^\w]+", " ", (s or "").casefold().translate(fold)).split()

    def core(t: dict) -> tuple[str, str]:
        return (" ".join(words(t.get("artist"))),
                " ".join(words(_re.sub(r"\s*[(\[].*$", "", t.get("title") or ""))))

    have = {core(t) for t in items}
    typed = [w for w in words(q) if len(w) > 1]
    top = []
    for t in yt_items:
        k = core(t)
        if k in have or not typed:
            continue
        theirs = words(t.get("artist")) + words(t.get("title"))
        if all(any(w2.startswith(w) for w2 in theirs) for w in typed):
            have.add(k)
            top.append(t)
        if len(top) == 3:
            break
    at = min(2, len(items))
    return items[:at] + top + items[at:]


def _artist_blocked(*names: str) -> bool:
    """From a blocked country (search/country_block.py)? Pages of such
    artists are not shown at all, nor of one not checked yet after the wait
    (unless MusicBrainz is failing)."""
    from search import country_block
    names = [n for n in names if n]
    if not names:
        return False
    try:
        return bool(_run(country_block.hidden_names(names, wait=6), timeout=9))
    except Exception:
        return False


@app.route("/api/artist/<path:artist_name>")
def api_artist_page(artist_name: str):
    if _artist_blocked(artist_name):
        return jsonify({"blocked": True, "message": settings.get("blocked_message"),
                        "info": {"name": artist_name}, "top_tracks": [], "top_albums": []})
    try:
        page = _run(_catalog().artist_page(artist_name), timeout=20)
    except Exception as exc:
        # Deezer unreachable: an error, not an empty page that looks like
        # "this artist has nothing" (the frontend shows "Failed to load").
        logger.warning("Artist page failed for %r: %s", artist_name, exc)
        return _err("Artist page is unavailable right now", 502)
    # Mark similar artists that are already in the library (a copy: the
    # catalog's cached page must not carry one request's flags).
    try:
        have = {re.sub(r"\W+", " ", a["name"].lower()).strip() for a in _beets().get_artists()}
        page = {**page, "info": {**page["info"], "similar": [
            {**a, "in_library": re.sub(r"\W+", " ", a["name"].lower()).strip() in have}
            for a in page["info"].get("similar") or []]}}
    except Exception as exc:
        logger.debug("library check for similar artists failed: %s", exc)
    return jsonify(page)


# "Show all" on the artist page. The whole list is fetched once per artist
# and cached inside Catalog, so paging costs no extra upstream calls.

def _artist_list_page(fetch, artist_name: str):
    if _artist_blocked(artist_name):
        return jsonify({"items": [], "total": 0, "offset": 0, "limit": 0, "blocked": True,
                        "message": settings.get("blocked_message")})
    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = min(100, max(1, int(request.args.get("limit", 30))))
    except ValueError:
        return _err("offset and limit must be numbers")
    try:
        full = _run(fetch(artist_name), timeout=20)
    except Exception as exc:
        logger.warning("Artist list failed for %r: %s", artist_name, exc)
        return _err("Unavailable right now", 502)
    return jsonify({"items": full[offset:offset + limit], "total": len(full),
                    "offset": offset, "limit": limit})


@app.route("/api/artist/<path:artist_name>/tracks")
def api_artist_all_tracks(artist_name: str):
    return _artist_list_page(_catalog().artist_tracks, artist_name)


@app.route("/api/artist/<path:artist_name>/albums")
def api_artist_all_albums(artist_name: str):
    return _artist_list_page(_catalog().artist_albums, artist_name)


@app.route("/api/track/info")
def api_track_info():
    artist = request.args.get("artist", "").strip()
    title = request.args.get("title", "").strip()
    if not artist or not title:
        return _err("artist and title required")
    try:
        data = _run(_catalog().track(artist, title), timeout=10)
    except Exception as exc:
        logger.warning("Track info failed for %r / %r: %s", artist, title, exc)
        return _err("Track info is unavailable right now", 502)
    return jsonify(data or {"name": title, "artist": artist})


@app.route("/api/preview")
def api_preview():
    """30-second preview URL. Not found is a normal outcome — always 200,
    the frontend just shows "no preview available"."""
    artist = request.args.get("artist", "").strip()
    title = request.args.get("title", "").strip()
    if not artist or not title:
        return _err("artist and title required")
    try:
        track = _run(_catalog().track(artist, title), timeout=10)
    except Exception as exc:
        logger.warning("Preview lookup failed for %s - %s: %s", artist, title, exc)
        track = None
    return jsonify({"preview_url": (track or {}).get("preview_url")})


@app.route("/api/album/tracks")
def api_album_tracks():
    """Tracklist by Deezer id (`dz`) or by artist + album name."""
    artist = request.args.get("artist", "").strip()
    album = request.args.get("album", "").strip()
    deezer_id = request.args.get("dz", "").strip()
    if not deezer_id.isdigit() and not (artist and album):
        return _err("dz, or artist and album, required")
    try:
        data = _run(_catalog().album(artist, album, int(deezer_id) if deezer_id.isdigit() else None), timeout=15)
    except Exception as exc:
        logger.warning("Album tracks failed for %r / %r: %s", artist, album, exc)
        return _err("Album is unavailable right now", 502)
    data = data or {"name": album, "artist": artist, "image_url": None, "tracks": []}
    if _artist_blocked(data.get("artist") or artist):
        return jsonify({"blocked": True, "message": settings.get("blocked_message"),
                        "name": data.get("name") or album,
                        "artist": data.get("artist") or artist, "image_url": None, "tracks": []})
    return jsonify(data)


# ── Download API ──────────────────────────────────────────────────────────────

@app.route("/api/download", methods=["POST"])
def api_download():
    data = request.get_json(silent=True) or {}

    required = ("source", "title", "download_url")
    missing = [f for f in required if not data.get(f)]
    if missing:
        return _err(f"Missing fields: {', '.join(missing)}")

    # Check if track already in library
    if data.get("title"):
        if _beets().track_exists(data["title"], data.get("artist", "")):
            return jsonify({"status": "already_in_library"})

    import json as _json
    candidates = data.get("candidates")
    candidates_json = _json.dumps(candidates) if candidates else None
    download_id = _manager().enqueue(
        source=data["source"],
        title=data["title"],
        download_url=data["download_url"],
        source_id=data.get("source_id"),
        artist=data.get("artist"),
        album=data.get("album"),
        year=data.get("year"),
        label=data.get("label"),
        genre=data.get("genre"),
        duration_seconds=data.get("duration_seconds"),
        fmt=data.get("format"),
        bitrate_kbps=data.get("bitrate_kbps"),
        sample_rate_hz=data.get("sample_rate_hz"),
        bit_depth=data.get("bit_depth"),
        file_size_bytes=data.get("file_size_bytes"),
        quality_rating=data.get("quality_rating"),
        candidates_json=candidates_json,
    )
    return jsonify({"download_id": download_id, "status": "queued"})


@app.route("/api/download/<int:download_id>")
def api_download_status(download_id: int):
    item = get_download(download_id)
    if item is None:
        return _err("Not found", 404)
    return jsonify(item)


@app.route("/api/download/<int:download_id>/cancel", methods=["POST"])
def api_cancel_download(download_id: int):
    _manager().cancel(download_id)
    return jsonify({"status": "cancelled"})


_peer_cache: dict[str, tuple[float, dict]] = {}


def _peer(user: str) -> dict | None:
    """What slskd knows of a person we download from: upload speed (bytes/s),
    a free upload slot, how many wait in their queue. Kept two minutes; None
    when slskd doesn't answer quickly."""
    import urllib.parse
    import urllib.request
    now = _time.time()
    hit = _peer_cache.get(user)
    if hit and now - hit[0] < 120:
        return hit[1]
    info = None
    try:
        req = urllib.request.Request(
            config.slskd.url + config.slskd.endpoint(f"/users/{urllib.parse.quote(user, safe='')}/info"),
            headers={"X-API-Key": config.slskd.api_key})
        with urllib.request.urlopen(req, timeout=3) as resp:
            d = json.loads(resp.read())
        info = {"speed": d.get("uploadSpeed") or 0, "free_slot": bool(d.get("hasFreeUploadSlot")),
                "queue_length": d.get("queueLength") or 0, "slots": d.get("uploadSlots") or 0}
    except Exception:
        pass
    _peer_cache[user] = (now, info)
    if len(_peer_cache) > 200:
        _peer_cache.clear()
    return info


@app.route("/api/queue")
def api_queue():
    status = request.args.get("status")
    prune_old_downloads()
    items = get_queue(status=status, limit=200)
    # Waiting in someone's upload queue: say whose, so the person can pick
    # another copy instead of waiting (the server gives up after 15 minutes).
    if _download_manager is not None:
        for it in items:
            w = _download_manager.waiting(it["id"])
            if w:
                it["waiting_on"] = w["user"]
                if w.get("place"):
                    it["queue_place"] = w["place"]
    # Who it comes from, for what is still on its way: how fast they send and
    # how busy they are (one lookup a person, kept two minutes).
    for it in items:
        url = it.get("download_url") or ""
        if it.get("status") in ("queued", "downloading") and url.startswith("soulseek://"):
            info = _peer(url[len("soulseek://"):].split("/", 1)[0])
            if info:
                it["peer"] = info
        # Listening while it comes (downloader/live.py): ready now, or in how
        # many seconds if the peer keeps its speed.
        if it.get("status") == "downloading":
            from downloader import live
            now = live.info(it["id"])
            if now:
                it["listen"] = {"ready": now["ready"], "wait": now["wait"], "speed": now["speed"]}
    return jsonify(items)


@app.route("/api/queue/<int:download_id>/listen")
def api_listen_while_downloading(download_id: int):
    # Lives with the player's stream (a speaker plays it by /api/stream/-id).
    from player.routes import listen_while_downloading
    return listen_while_downloading(download_id)


@app.route("/api/downloads/<int:download_id>", methods=["DELETE"])
def api_delete_download_entry(download_id: int):
    """Take one finished or failed download off the list (not the file)."""
    return jsonify({"ok": delete_download_entry(download_id)})


@app.route("/api/queue/clear_done", methods=["POST"])
def api_queue_clear_done():
    deleted = clear_finished_downloads()
    return jsonify({"deleted": deleted})


# ── Library API (beets-backed) ────────────────────────────────────────────────

@app.route("/api/library/search")
def api_library_search():
    query = request.args.get("q", "")
    if not query:
        return _err("Missing query")
    return jsonify(_beets().search(query))


@app.route("/api/library/playlists")
def api_playlists():
    return jsonify(list_playlists(_uid()))


def _own_playlist(playlist_id: int):
    """Playlists are private: None if the caller owns it, else a 404 (not a
    403, so another person's playlist ids aren't even confirmed to exist)."""
    if playlist_owner(playlist_id) != _uid():
        return _err("Not found", 404)
    return None


@app.route("/api/library/playlists", methods=["POST"])
def api_create_playlist():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _err("name required")
    playlist_id = create_playlist(name, _uid())
    return jsonify({"id": playlist_id, "name": name}), 201


@app.route("/api/library/playlists/<int:playlist_id>", methods=["PUT"])
def api_rename_playlist(playlist_id: int):
    if (denied := _own_playlist(playlist_id)):
        return denied
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _err("name required")
    ok = rename_playlist(playlist_id, name)
    return jsonify({"success": ok})


@app.route("/api/library/playlists/<int:playlist_id>", methods=["DELETE"])
def api_delete_playlist(playlist_id: int):
    if (denied := _own_playlist(playlist_id)):
        return denied
    ok = delete_playlist(playlist_id)
    return jsonify({"success": ok})


@app.route("/api/library/playlist/<int:playlist_id>/songs")
def api_playlist_songs(playlist_id: int):
    if (denied := _own_playlist(playlist_id)):
        return denied
    beets = _beets()
    songs = []
    for row in get_playlist_tracks(playlist_id):
        song = beets.get_song(row["beets_id"])
        if song:
            songs.append(song)
    return jsonify(accounts.attach_owners(songs))


@app.route("/api/library/playlists/<int:playlist_id>/tracks", methods=["POST"])
def api_add_to_playlist(playlist_id: int):
    if (denied := _own_playlist(playlist_id)):
        return denied
    data = request.get_json(silent=True) or {}
    song_ids = data.get("song_ids", [])
    added = 0
    for sid in song_ids:
        try:
            add_to_playlist(playlist_id, int(sid))
            added += 1
        except (TypeError, ValueError):
            continue
    if added:
        _resync_sharing_if_needed(playlist_id)
    return jsonify({"success": added > 0, "added": added})


@app.route("/api/library/playlists/<int:playlist_id>/tracks/<int:beets_id>", methods=["DELETE"])
def api_remove_from_playlist(playlist_id: int, beets_id: int):
    if (denied := _own_playlist(playlist_id)):
        return denied
    ok = remove_from_playlist(playlist_id, beets_id)
    if ok:
        _resync_sharing_if_needed(playlist_id)
    return jsonify({"success": ok})


def _resync_sharing_if_needed(playlist_id: int) -> None:
    """Keep what's exposed to Soulseek in step with the Shared playlist —
    removing a track from that playlist must un-share it immediately, not at
    some later manual sync."""
    if not sharing.is_enabled() or playlist_id != sharing.get_playlist_id():
        return
    try:
        sharing.sync_shared_playlist(_beets())
        _run(sharing.rescan_slskd_shares(), timeout=35)
    except Exception:
        logger.exception("Sharing re-sync failed")


@app.route("/api/library/playlists/<int:playlist_id>/order", methods=["PUT"])
def api_reorder_playlist(playlist_id: int):
    if (denied := _own_playlist(playlist_id)):
        return denied
    data = request.get_json(silent=True) or {}
    ordered_ids = data.get("beets_ids", [])
    try:
        ordered_ids = [int(i) for i in ordered_ids]
    except (TypeError, ValueError):
        return _err("beets_ids must be a list of integers")
    reorder_playlist(playlist_id, ordered_ids)
    return jsonify({"success": True})


@app.route("/favicon.ico")
def favicon():
    """The cassette, where browsers look first (Safari keeps a site's icon for
    a long time; without this it kept an old one)."""
    resp = send_file(str(Path(app.static_folder) / "grail" / "icon-64.png"), mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


@app.route("/sw.js")
def service_worker():
    """Served from the root, not /static/, because a worker's scope is capped
    at the directory it's served from — from /static/ it could never intercept
    /api/stream/<id>, which is the whole point of it. Service-Worker-Allowed
    additionally permits the '/' scope the page registers with."""
    resp = send_file(str(Path(app.static_folder) / "sw.js"), mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"   # pick up worker updates promptly
    return resp


# ── Soulseek sharing ─────────────────────────────────────────────────────────
# Only the dedicated "Shared" playlist is ever exposed — see sharing.py.

@app.route("/api/sharing/status")
def api_sharing_status():
    return jsonify(sharing.get_status())


@app.route("/api/sharing/toggle", methods=["POST"])
@_admin_only
def api_sharing_toggle():
    data = request.get_json(silent=True) or {}
    enabled = bool(data.get("enabled"))
    sharing.set_enabled(enabled)
    if enabled:
        sharing.ensure_playlist()
        result = sharing.sync_shared_playlist(_beets())
    else:
        result = {"removed": sharing.clear_shared()}
    try:
        _run(sharing.rescan_slskd_shares(), timeout=35)
    except Exception:
        logger.warning("slskd rescan after sharing toggle failed", exc_info=True)
    return jsonify({**sharing.get_status(), "result": result})


@app.route("/api/sharing/sync", methods=["POST"])
@_admin_only
def api_sharing_sync():
    if not sharing.is_enabled():
        return _err("Sharing is disabled")
    result = sharing.sync_shared_playlist(_beets())
    try:
        _run(sharing.rescan_slskd_shares(), timeout=35)
    except Exception:
        logger.warning("slskd rescan after sharing sync failed", exc_info=True)
    return jsonify({**sharing.get_status(), "result": result})


@app.route("/api/library/liked/<int:beets_id>/toggle", methods=["POST"])
def api_toggle_liked(beets_id: int):
    liked = toggle_liked(_uid(), beets_id)
    return jsonify({"liked": liked})


@app.route("/api/library/liked")
def api_liked_tracks():
    beets = _beets()
    songs = []
    for beets_id in list_liked_track_ids(_uid()):
        song = beets.get_song(beets_id)
        if song:
            songs.append(song)
    return jsonify(accounts.attach_owners(songs))


@app.route("/api/library/liked/ids")
def api_liked_ids():
    return jsonify(list(get_liked_ids(_uid())))


@app.route("/api/library/artists")
def api_artists():
    return jsonify(_beets().get_artists())


@app.route("/api/library/artist_albums")
def api_artist_albums():
    name = request.args.get("name", "").strip()
    mbid = request.args.get("mbid", "").strip() or None
    if not name:
        return _err("name required")
    return jsonify(_beets().get_albums_by_artist(name, mbid))


@app.route("/api/library/artist_tracks")
def api_artist_tracks():
    name = request.args.get("name", "").strip()
    mbid = request.args.get("mbid", "").strip() or None
    if not name:
        return _err("name required")
    return jsonify(accounts.attach_owners(_beets().get_tracks_by_artist(name, mbid)))


@app.route("/api/library/exists")
def api_library_exists():
    artist = request.args.get("artist", "").strip()
    title  = request.args.get("title", "").strip()
    album  = request.args.get("album", "").strip()
    beets = _beets()
    if title:
        exists = beets.track_exists(title, artist)
    elif album:
        exists = beets.album_exists(album, artist)
    else:
        return _err("title or album required")
    return jsonify({"exists": bool(exists)})


@app.route("/api/library/exists_bulk", methods=["POST"])
def api_library_exists_bulk():
    tracks = request.get_json(silent=True) or []
    if not isinstance(tracks, list):
        return _err("expected a list")
    return jsonify(_beets().tracks_exist([(t.get("title", ""), t.get("artist", "")) for t in tracks[:100]]))


@app.route("/api/library/lookup_bulk", methods=["POST"])
def api_library_lookup_bulk():
    """Like exists_bulk, but returns full song objects (or null) so the
    frontend can wire up play/queue buttons for tracks already in the library."""
    tracks = request.get_json(silent=True) or []
    if not isinstance(tracks, list):
        return _err("expected a list")
    return jsonify(_beets().find_tracks([(t.get("title", ""), t.get("artist", "")) for t in tracks[:100]]))


_scan_state = {"running": False, "added": None, "at": None}


@app.route("/api/library/scan", methods=["GET", "POST"])
def api_scan_library():
    """Add music files put into the library folder by hand (admin). Files
    already in the library are left alone; nothing is moved or renamed."""
    if request.method == "POST":
        if not g.user["is_admin"]:
            return _err("Admin only", 403)
        if not _scan_state["running"]:
            def _bg():
                _scan_state["running"] = True
                try:
                    _scan_state["added"] = _scan_files_into_beets_db(Path(config.music_library_dir),
                                                                     config.beets.db_path)
                except Exception:
                    logger.exception("Library scan failed")
                    _scan_state["added"] = None
                finally:
                    _scan_state["running"] = False
                    _scan_state["at"] = _time.time()
            threading.Thread(target=_bg, daemon=True).start()
            _scan_state["running"] = True
        return jsonify(_scan_state), 202
    return jsonify(_scan_state)


@app.route("/api/library/albums")
def api_library_albums():
    sort = request.args.get("sort", "alphabeticalByName")
    return jsonify(_beets().get_albums(sort))


@app.route("/api/library/album/<album_id>/tracks")
def api_library_album_tracks(album_id: str):
    return jsonify(_beets().get_album_tracks(int(album_id)))


@app.route("/api/library/songs/all")
def api_library_all_songs():
    count = int(request.args.get("count", 200))
    offset = int(request.args.get("offset", 0))
    return jsonify(_beets().get_all_songs(count, offset))


@app.route("/api/library/songs/random")
def api_library_random_songs():
    count = int(request.args.get("count", 30))
    return jsonify(_beets().get_random_songs(count))


_similar_cache: dict[tuple[int, int], tuple[int, list[int]]] = {}


@app.route("/api/library/songs/<int:track_id>/info")
def api_library_song_info(track_id: int):
    """Everything known about one library track, for the app's Track info:
    the file (format, quality, size), its tags, where it came from, who added
    it, and how it sounds (mood and styles, once heard)."""
    import json as _json
    import os
    from database import get_conn
    song = _beets().get_song(track_id)
    if not song:
        return _err("Not found", 404)
    path = song.get("path") or ""
    try:
        size = os.path.getsize(path)
    except OSError:
        size = None
    info = {k: song.get(k) for k in (
        "id", "title", "artist", "albumartist", "album", "year", "track", "disc", "genre", "label",
        "duration", "format", "bitRate", "samplerate", "bitdepth", "channels", "added",
        "quality_verdict", "quality_cutoff_hz", "mb_trackid", "mb_albumid")}
    info["size"] = size
    info["file"] = os.path.basename(path)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT source, completed_at FROM download_history WHERE status = 'complete' AND local_path = ? "
            "ORDER BY id DESC LIMIT 1", (path,)).fetchone()
        info["source"] = row["source"] if row else None
        info["downloaded_at"] = row["completed_at"] if row else None
        row = conn.execute(
            "SELECT u.username FROM track_owner t JOIN users u ON u.id = t.user_id WHERE t.beets_id = ?",
            (track_id,)).fetchone()
        info["added_by"] = row["username"] if row else None
        try:
            row = conn.execute("SELECT moods, styles FROM track_sound WHERE beets_id = ?", (track_id,)).fetchone()
        except Exception:
            row = None
    sound_info = None
    if row and row["moods"]:
        m = _json.loads(row["moods"])
        def unit(v, lo=0.0, hi=1.0):
            return None if v is None else round(min(1.0, max(0.0, (v - lo) / (hi - lo))), 2)
        sound_info = {
            # valence and arousal come on a 1..9 scale
            "energy": unit(m.get("arousal"), 1, 9),
            "brightness": unit(m.get("valence"), 1, 9),
            "aggressive": unit(m.get("aggressive")),
            "happy": unit(m.get("happy")),
            "sad": unit(m.get("sad")),
            "relaxed": unit(m.get("relaxed")),
            "danceable": unit(m.get("danceable")),
            "styles": [s.split("---")[-1] for s in _json.loads(row["styles"] or "[]")],
        }
    info["sound"] = sound_info
    return jsonify(info)


@app.route("/api/library/songs/<int:track_id>/similar")
def api_library_similar(track_id: int):
    """Tracks in the library like this one, best first, without it."""
    import library_similar as ls
    try:
        limit = min(100, max(1, int(request.args.get("limit", 40))))
    except ValueError:
        return _err("limit must be a number")
    beets = _beets()
    rows = beets.get_similarity_index()
    # Kept until the library changes: the same list each time it's opened.
    import sound
    stamp = hash((tuple(tuple(r.values()) for r in rows), sound.stamp()))
    hit = _similar_cache.get((track_id, limit))
    if hit and hit[0] == stamp:
        songs = [beets.get_song(i) for i in hit[1]]
        return jsonify([s for s in songs if s])
    items = [{**r, "artist": ls.artist_key(r)} for r in rows]
    seed = next((i for i in items if i["id"] == track_id), None)
    if not seed:
        return _err("No such track", 404)
    row = next(r for r in rows if r["id"] == track_id)
    name = row["albumartist"] if ls.artist_key({"albumartist": row["albumartist"]}) == seed["artist"] else row["artist"]
    # MusicBrainz id of the artist: from any of their tracks that has one.
    mbid = next((i["mbid"] for i in items if i["artist"] == seed["artist"] and i["mbid"]
                 and "\\" not in i["mbid"] and "␀" not in i["mbid"]), None)
    deezer_ok = True
    try:
        related = _run(ls.related_artists(_catalog(), _listenbrainz(), name, mbid, {i["artist"] for i in items}),
                       timeout=20)
    except Exception as exc:
        # Deezer away: genres alone still make a list.
        logger.warning("Related artists failed for %r: %s", name, exc)
        related = {}
        deezer_ok = False
    from search import country_block
    banned = country_block.blocked_ids(rows)
    items = [i for i in items if i["id"] not in banned or i["id"] == track_id]
    import lyrics_sense
    ids = ls.rank(seed, items, related, limit, sound=sound.profiles(), words=lyrics_sense.profiles())
    if deezer_ok:     # a list made without Deezer is asked again next time
        if len(_similar_cache) > 300:
            _similar_cache.clear()
        _similar_cache[(track_id, limit)] = (stamp, ids)
    songs = [beets.get_song(i) for i in ids]
    return jsonify([s for s in songs if s])


@app.route("/api/library/songs/starred")
def api_library_starred_songs():
    return jsonify([])


# ── Recommendations API ───────────────────────────────────────────────────────

@app.route("/api/recommendations/track")
def api_track_recommendations():
    """"Similar" view for a track: top tracks of artists related to its artist."""
    artist = request.args.get("artist", "").strip()
    if not artist:
        return _err("artist required")
    try:
        limit = min(100, max(1, int(request.args.get("limit", 20))))
    except ValueError:
        return _err("limit must be a number")
    try:
        return jsonify(_run(_catalog().similar_tracks(artist, limit), timeout=20))
    except Exception as exc:
        logger.warning("Similar tracks failed for %r: %s", artist, exc)
        return _err("Recommendations are unavailable right now", 502)


# Discover home: personal recommendations (see discover_home.py). scope is
# me | library | pl:<playlist id>; seed picks which seed artists are drawn
# (the client bumps it for "new picks"; absent = today's).
@app.route("/api/discover/home")
def api_discover_home():
    import discover_home
    scope = request.args.get("scope", "me")
    if not (scope in ("me", "library") or (scope.startswith("pl:") and scope[3:].isdigit())):
        return _err("bad scope")
    try:
        seed = int(request.args["seed"]) if request.args.get("seed") else None
    except ValueError:
        return _err("seed must be a number")
    uid = _uid()
    played = _hub.get(f"u:{uid}").played_times()
    try:
        feed = _run(discover_home.home_feed(_deezer(), scope, uid, played, seed,
                                            refresh=request.args.get("refresh") == "1"),
                    timeout=60)
    except PermissionError:
        return _err("not your playlist", 403)
    except Exception as exc:
        logger.warning("Discover home failed: %s", exc)
        return _err("Recommendations are unavailable right now", 502)
    _loop.call_soon_threadsafe(discover_home.warm_releases, _deezer())
    feed = dict(feed)
    feed["playlists"] = [{"id": p["id"], "name": p["name"], "count": p["songCount"]}
                         for p in list_playlists(uid) if p["songCount"]]
    feed["sections"] = [_localized_section(sec) for sec in feed.get("sections") or []]
    return jsonify(feed)


def _localized_section(sec: dict) -> dict:
    """A Discover section in the reader's language: its title, subtitle and
    each pick's reason (the tracks' own names stay as they are)."""
    sec = dict(sec)
    for k in ("title", "subtitle"):
        sec[k] = i18n.tr_any(sec.get(k))
    if any(isinstance(it, dict) and it.get("reason") for it in sec.get("items") or []):
        sec["items"] = [dict(it, reason=i18n.tr_any(it["reason"])) if isinstance(it, dict) and it.get("reason") else it
                        for it in sec["items"]]
    return sec


@app.route("/api/discover/releases")
def api_discover_releases():
    """New releases (last 6 months) by every library artist — liked
    artists flagged. Scanned in the background; the first call may wait."""
    import discover_home
    scope = request.args.get("scope", "me")
    if not (scope in ("me", "library") or (scope.startswith("pl:") and scope[3:].isdigit())):
        return _err("bad scope")
    uid = _uid()
    try:
        return jsonify(_run(discover_home.releases_for(
            _deezer(), scope, uid, _hub.get(f"u:{uid}").played_times()), timeout=120))
    except PermissionError:
        return _err("not your playlist", 403)
    except Exception as exc:
        logger.warning("New releases failed: %s", exc)
        return _err("New releases are unavailable right now", 502)


@app.route("/api/moods")
def api_moods():
    """Playlists by mood from the library (moods.py: the sound analysis)."""
    import discover_home
    import moods
    try:
        played = _hub.get(f"u:{_uid()}").played_times()
        def title(m):
            t = i18n.tr_any(m.get("title"))
            return f"{t}, {i18n.tr_any(m['variant'])}" if m.get("variant") else t
        return jsonify({"moods": [dict(m, title=title(m), subtitle=i18n.tr_any(m.get("subtitle")))
                                  for m in moods.playlists(discover_home._library_items(), played)]})
    except Exception as exc:
        logger.warning("Moods failed: %s", exc)
        return jsonify({"moods": []})


# ── Beets streaming & cover art ───────────────────────────────────────────────
# /api/stream/<id> now lives in player/routes.py, registered as a blueprint
# below — it's part of the player's public HTTP surface, used by both
# browser <audio> elements and cast clients' mpv.

@app.route("/api/cover/<int:beets_id>")
def api_cover_beets(beets_id: int):
    return _serve_cover_for_item(beets_id)


@app.route("/api/cover/album/<int:album_id>")
def api_cover_album(album_id: int):
    artpath = _beets().get_album_artpath(album_id)
    if artpath:
        from pathlib import Path as _Path
        p = _Path(artpath)
        if p.exists():
            import mimetypes
            mt = mimetypes.guess_type(str(p))[0] or "image/jpeg"
            resp = send_file(str(p), mimetype=mt)
            resp.headers["Cache-Control"] = "public, max-age=86400"
            return resp
    # Fall back to first track in album
    tracks = _beets().get_album_tracks(album_id)
    if tracks:
        return _serve_cover_for_item(tracks[0]["id"])
    return _cover_placeholder()


def _serve_cover_for_item(item_id: int) -> Response:
    # 1. Try artpath (separate file beets wrote)
    artpath = _beets().get_artpath(item_id)
    if artpath:
        from pathlib import Path as _Path
        p = _Path(artpath)
        if p.exists():
            import mimetypes
            mt = mimetypes.guess_type(str(p))[0] or "image/jpeg"
            resp = send_file(str(p), mimetype=mt)
            resp.headers["Cache-Control"] = "public, max-age=86400"
            return resp

    # 2. Extract embedded cover from audio file via mutagen
    song = _beets().get_song(item_id)
    if not song:
        return _err("Not found", 404)
    path = song.get("path", "")
    if not path:
        return _err("No path", 404)

    try:
        data, mime = _extract_embedded_cover(path)
        if data:
            resp = Response(data, content_type=mime)
            resp.headers["Cache-Control"] = "public, max-age=86400"
            return resp
    except Exception as exc:
        logger.debug("Cover extraction failed for %s: %s", path, exc)

    # 3. No cover of its own (a download cut short before its cover was
    # written, a single filed apart from its album): the album's.
    from pathlib import Path as _Path
    for mate in _beets().album_mates(item_id):
        try:
            if mate["artpath"] and _Path(mate["artpath"]).exists():
                import mimetypes
                resp = send_file(mate["artpath"], mimetype=mimetypes.guess_type(mate["artpath"])[0] or "image/jpeg")
            else:
                data, mime = _extract_embedded_cover(mate["path"])
                if not data:
                    continue
                resp = Response(data, content_type=mime)
        except Exception:
            continue
        resp.headers["Cache-Control"] = "public, max-age=3600"
        return resp

    return _cover_placeholder()


_COVER_PLACEHOLDER_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
    b'<rect width="100" height="100" fill="#2d678b"/>'
    b'<text x="50" y="62" font-size="44" text-anchor="middle" fill="#fdf6e3" fill-opacity=".7">'
    b'\xe2\x99\xaa'  # ♪ UTF-8
    b'</text></svg>'
)

def _cover_placeholder():
    resp = Response(_COVER_PLACEHOLDER_SVG, content_type="image/svg+xml")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


def _extract_embedded_cover(path: str):
    from mutagen import File as MFile
    from mutagen.mp4 import MP4

    try:
        f = MFile(path)
    except Exception:
        return None, None

    if f is None:
        return None, None

    # FLAC
    if hasattr(f, "pictures"):
        for pic in f.pictures:
            if pic.type in (3, 0):  # Cover (front) or Other
                return pic.data, pic.mime or "image/jpeg"

    # ID3 (MP3)
    tags = getattr(f, "tags", None)
    if tags is not None:
        for key in tags.keys():
            if key.startswith("APIC"):
                apic = tags[key]
                return apic.data, apic.mime or "image/jpeg"

    # MP4/AAC
    if isinstance(f, MP4):
        covr = f.tags.get("covr") if f.tags else None
        if covr:
            item = covr[0]
            from mutagen.mp4 import MP4Cover
            mime = "image/png" if item.imageformat == MP4Cover.FORMAT_PNG else "image/jpeg"
            return bytes(item), mime

    return None, None


# ── Beets library API ───────────────────────────────────────────────────────────

@app.route("/api/beets/songs/all")
def api_beets_songs_all():
    count = int(request.args.get("count", 200))
    offset = int(request.args.get("offset", 0))
    songs = _beets().get_all_songs(count, offset, request.args.get("sort", "artist"))
    return jsonify(accounts.attach_owners(songs))


@app.route("/api/beets/albums")
def api_beets_albums():
    sort = request.args.get("sort", "alphabeticalByName")
    albums = _beets().get_albums(sort)
    return jsonify(albums)


@app.route("/api/beets/album/<int:album_id>/tracks")
def api_beets_album_tracks(album_id: int):
    return jsonify(accounts.attach_owners(_beets().get_album_tracks(album_id)))


@app.route("/api/beets/search")
def api_beets_search():
    q = request.args.get("q", "").strip()
    if not q:
        return _err("Missing q")
    result = _beets().search(q)
    accounts.attach_owners(result.get("songs", []))
    return jsonify(result)


@app.route("/api/beets/stats")
def api_beets_stats():
    if not _beets().is_available():
        return jsonify({"songCount": 0, "albumCount": 0, "artistCount": 0, "available": False})
    stats = _beets().get_stats()
    stats["available"] = True
    return jsonify(stats)


def _scan_files_into_beets_db(music_dir: Path, db_path: Path) -> int:
    """Walk music_dir, read tags via mutagen, insert into beets SQLite directly.

    Uses beets Python API (Item.from_path) when available; falls back to
    raw mutagen + direct INSERT otherwise. Files already in the DB are skipped.
    """
    import os as _os, time as _t
    from mutagen import File as _MFile

    exts = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".ape", ".wav", ".aiff"}
    files = [
        Path(root) / f
        for root, _, fnames in _os.walk(str(music_dir))
        for f in fnames
        if Path(f).suffix.lower() in exts
    ]
    if not files:
        logger.warning("_scan_files_into_beets_db: no audio files in %s", music_dir)
        return 0

    # -- Try beets Python API first (cleanest, handles schema automatically) --
    try:
        from beets.library import Library as _BLib, Item as _BItem
        lib = _BLib(str(db_path))

        # Get existing paths so we don't duplicate
        existing = set()
        try:
            for row in lib.items():
                p = row.path
                existing.add(p.decode("utf-8", errors="replace") if isinstance(p, bytes) else str(p))
        except Exception:
            pass

        # New files grouped into albums (same folder, album and album
        # artist), so they show as albums like downloaded music does.
        groups: dict[tuple, list] = {}
        for fpath in files:
            if str(fpath) in existing:
                continue
            try:
                item = _BItem.from_path(str(fpath))
            except Exception as e:
                logger.debug("beets API skip %s: %s", fpath.name, e)
                continue
            if not item.albumartist:
                item.albumartist = item.artist
            key = (str(fpath.parent), (item.albumartist or "").lower(), (item.album or "").lower())
            groups.setdefault(key, []).append(item)
        inserted = 0
        from beets_library import fresh_ids, note_ids
        note_ids()
        for (_, _, album), items in groups.items():
            try:
                if album:
                    lib.add_album(items)
                else:
                    for item in items:
                        lib.add(item)
                inserted += len(items)
                fresh_ids([getattr(i, "id", None) for i in items])
            except Exception as e:
                logger.debug("beets API skip a group of %d: %s", len(items), e)

        try:
            lib.close()
        except Exception:
            pass
        logger.info("beets Python API scan: %d/%d files added", inserted, len(files))
        return inserted

    except Exception as api_err:
        logger.warning("beets Python API unavailable (%s), falling back to direct SQLite insert", api_err)

    # -- Fallback: direct SQLite INSERT using mutagen tags --
    import sqlite3 as _sq
    conn = _sq.connect(str(db_path))
    now = _t.time()

    existing = set()
    try:
        for row in conn.execute("SELECT path FROM items"):
            v = row[0]
            existing.add(v.decode("utf-8", errors="replace") if isinstance(v, bytes) else str(v))
    except Exception:
        pass

    inserted = 0
    for fpath in files:
        if str(fpath) in existing:
            continue
        try:
            mf = _MFile(str(fpath), easy=True)
        except Exception:
            continue
        if mf is None:
            continue

        tags = dict(mf.tags or {})

        def _t_(key, default=""):
            v = tags.get(key) or tags.get(key.upper()) or tags.get(key.lower())
            if v is None:
                return default
            if isinstance(v, (list, tuple)):
                v = v[0] if v else default
            return str(v).strip() or default

        title = _t_("title") or fpath.stem
        artist = _t_("artist")
        album = _t_("album")
        albumartist = _t_("albumartist") or _t_("album_artist") or artist
        genre = _t_("genre")
        fmt = fpath.suffix.lstrip(".").upper()

        try:
            year = int((_t_("date") or _t_("year") or "0")[:4])
        except ValueError:
            year = None

        try:
            track = int((_t_("tracknumber") or "0").split("/")[0])
        except ValueError:
            track = None

        try:
            disc = int((_t_("discnumber") or "1").split("/")[0])
        except ValueError:
            disc = 1

        length = float(getattr(mf.info, "length", 0) or 0)
        bitrate = int(getattr(mf.info, "bitrate", 0) or 0)
        samplerate = int(getattr(mf.info, "sample_rate", 0) or 0)
        bitdepth = int(getattr(mf.info, "bits_per_sample", 0) or 0)

        try:
            mtime = fpath.stat().st_mtime
        except OSError:
            mtime = now

        path_blob = str(fpath).encode("utf-8")

        try:
            conn.execute(
                """INSERT OR IGNORE INTO items
                   (path, title, artist, albumartist, album, year, track, disc,
                    genre, format, bitrate, length, samplerate, bitdepth, added, mtime)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (path_blob, title, artist, albumartist, album, year, track, disc,
                 genre, fmt, bitrate, length, samplerate, bitdepth, now, mtime),
            )
            conn.commit()
            inserted += 1
        except Exception as e:
            logger.debug("Direct insert failed for %s: %s", fpath.name, e)

    conn.close()
    logger.info("Direct SQLite scan: %d/%d files added", inserted, len(files))
    return inserted


@app.route("/api/beets/song/<int:beets_id>")
def api_beets_song(beets_id: int):
    song = _beets().get_song(beets_id)
    if not song:
        return _err("Not found", 404)
    # composer/filesize aren't in the beets DB row — cheap enough to read
    # live only here (single-track detail view), not worth carrying on every
    # list query.
    path = song.get("path")
    if path:
        from pathlib import Path as _Path
        p = _Path(path)
        try:
            song["filesize"] = p.stat().st_size
        except OSError:
            song["filesize"] = None
        try:
            from mutagen import File as _MF
            f = _MF(str(p), easy=True)
            song["composer"] = (f.get("composer") or [""])[0] if f else ""
            song["soulseek_peer"] = (f.get("soulseek_peer") or [""])[0] if f else ""
        except Exception:
            song["composer"] = ""
            song["soulseek_peer"] = ""
    return jsonify(song)


# ── Settings & first-run setup ───────────────────────────────────────────────
# settings.py holds the values (settings.yml in the data dir); these routes
# are the web UI's way to read and change them. Admin only.

@app.route("/setup")
@_admin_only
def setup_page():
    return render_template("setup.html")


@app.route("/settings")
@_admin_only
def settings_page():
    return render_template("settings.html")


# ── Inbox / upload ───────────────────────────────────────────────────────────

@app.route("/inbox")
def inbox_page():
    return render_template("inbox.html")


@app.route("/api/inbox")
def api_inbox():
    admin = bool(g.user and g.user["is_admin"])
    st = _inbox.status(user_id=g.user["id"] if g.user else None, admin=admin)
    names = {u["id"]: u["username"] for u in accounts.list_users()} if g.user else {}
    for e in st["log"]:
        e["by"] = names.get(e.get("user_id")) if e.get("user_id") else None
    if not (g.user and g.user["is_admin"]):
        st["folder"] = None
    return jsonify(st)


@app.route("/api/inbox/clear", methods=["POST"])
def api_inbox_clear():
    """Clears the list of what happened to the files: one's own lines, the
    admin's whole list."""
    if not g.user:
        return _err("Not signed in", 401)
    return jsonify({"ok": True, "cleared": _inbox.clear(g.user["id"], bool(g.user["is_admin"]))})


@app.route("/api/inbox/upload", methods=["POST"])
def api_inbox_upload():
    """One file per request (the page sends them one by one), with its
    relative path, so a whole folder keeps its albums together. `batch`
    groups the files of one upload into one folder."""
    if not g.user:
        return _err("Not signed in", 401)
    f = request.files.get("file")
    if not f:
        return _err("No file", 400)
    rel = _inbox_rel(request.form.get("path") or f.filename or "")
    if rel is None:
        return _err("Bad file name", 400)
    if not _inbox_audio(rel):
        return _err("Not a music file", 415)
    folder = _inbox.upload_folder(g.user["username"], g.user["id"], request.form.get("batch") or "")
    dest = _inbox.save_upload(folder, rel, f.stream)
    return jsonify({"ok": True, "name": dest.name})


@app.route("/api/inbox/scan", methods=["POST"])
def api_inbox_scan():
    _inbox.wake()
    return jsonify({"ok": True})


@app.route("/api/server/info")
def api_server_info():
    """What a client may offer on this server (the iPhone app hides YouTube
    when it is off)."""
    return jsonify({"name": "Grail", "youtube": config.ytdlp.enabled})


def _settings_payload():
    from downloader import slskd_admin
    import performance
    view = [dict(s, label=i18n.tr(s["label"]), help=i18n.tr(s["help"]) if s.get("help") else s.get("help"),
                 group_label=i18n.tr(s["group_label"]),
                 choice_labels=[i18n.tr(c) for c in s.get("choice_labels") or []]) for s in settings.public_view()]
    # How much memory Grail takes now, under that setting's description.
    line = performance.memory_line()
    for s in view:
        if s["key"] == "performance":
            notes = [s["help"]]
            facts = [line] if line else []
            try:
                b = _beets()
                tracks = b.get_stats().get("songCount") if b and b.is_available() else None
            except Exception:
                tracks = None
            facts += performance.storage_lines(str(config.music_library_dir), tracks)
            if facts:
                notes.append("\n".join(i18n.tr(t, *a) for t, a in facts))
            if settings.get("performance") == "fast" and not performance.fast_allowed():
                notes.append(i18n.tr("Fast needs GRAIL_MEMORY of 3 GB or more in .env; until then Grail works as Normal."))
            s["help"] = "\n\n".join(notes)
    return jsonify({"settings": view, "groups": {k: i18n.tr(v) for k, v in settings.GROUPS.items()},
                    "file": str(settings.path()), "raw": settings.raw_text(),
                    "soulseek": slskd_admin.status(),
                    "setup_done": kv_get("setup_done") == "1"})


@app.route("/api/settings", methods=["GET"])
@_admin_only
def api_settings_get():
    return _settings_payload()


@app.route("/api/settings", methods=["PUT"])
@_admin_only
def api_settings_put():
    """{"values": {key: value}, "clear": [keys], "setup_done": bool}. A
    secret sent empty keeps its value; to remove one, list it in "clear".
    The Soulseek login goes through /api/settings/soulseek (it logs in)."""
    data = request.get_json(silent=True) or {}
    secret = {x.key for x in settings.SETTINGS if x.secret}
    values = {k: v for k, v in (data.get("values") or {}).items()
              if not (k in secret and str(v or "") == "")}
    for k in data.get("clear") or []:
        values[k] = ""
    values.pop("soulseek_username", None)
    values.pop("soulseek_password", None)
    try:
        settings.update(values)
    except ValueError as exc:
        return _err(str(exc))
    if data.get("setup_done"):
        kv_set("setup_done", "1")
    return _settings_payload()


@app.route("/api/settings/raw", methods=["PUT"])
@_admin_only
def api_settings_raw():
    """Replace settings.yml with hand-edited text (checked first)."""
    text = (request.get_json(silent=True) or {}).get("text") or ""
    try:
        settings.set_raw_text(text)
    except Exception as exc:
        return _err(f"Not saved: {exc}")
    return _settings_payload()


@app.route("/api/settings/soulseek", methods=["POST"])
@_admin_only
def api_settings_soulseek():
    """Log slskd in with this Soulseek account; kept in settings on success.
    An empty password with the saved username reuses the saved password."""
    from downloader import slskd_admin
    data = request.get_json(silent=True) or {}
    user = (data.get("username") or "").strip()
    pw = data.get("password") or ""
    if settings.from_env("soulseek_username"):
        return _err("The Soulseek login is set by the environment (SLSKD_SLSK_USERNAME); change it there")
    if not user:
        return _err("Username required")
    if not pw:
        if user != settings.get("soulseek_username") or not settings.get("soulseek_password"):
            return _err("Password required")
        pw = settings.get("soulseek_password")
    try:
        st = slskd_admin.apply_login(user, pw)
    except slskd_admin.SlskdError as exc:
        return _err(str(exc), 502)
    if st["logged_in"]:
        settings.update({"soulseek_username": user, "soulseek_password": pw})
    return jsonify(st), (200 if st["logged_in"] else 400)


@app.route("/api/admin/update", methods=["GET", "POST"])
@_admin_only
def api_admin_update():
    """GET: the version running, the newest release, whether one waits (?fresh=1
    asks again now). POST: update now (updates.py); the server restarts."""
    if request.method == "POST":
        try:
            updates.start_update()
        except RuntimeError as exc:
            return _err(str(exc), 409)
        return jsonify({"ok": True, "updating": True}), 202
    return jsonify(updates.status(force=request.args.get("fresh") == "1"))


@app.route("/api/settings/soulseek/new", methods=["POST"])
@_admin_only
def api_settings_soulseek_new():
    """Create a Soulseek account for this server and log in with it. The
    login is kept in settings, and the password is sent back once so the
    person can note it."""
    from downloader import slskd_admin
    if settings.from_env("soulseek_username"):
        return _err("The Soulseek login is set by the environment (SLSKD_SLSK_USERNAME); change it there")
    try:
        st = slskd_admin.new_account()
    except slskd_admin.SlskdError as exc:
        return _err(str(exc), 502)
    if not st.get("logged_in"):
        return jsonify(st), 400
    settings.update({"soulseek_username": st["username"], "soulseek_password": st["password"]})
    return jsonify(st)


def _delete_tracks(ids: list[int]) -> tuple[list[int], list[str]]:
    """Remove tracks for good: the file, the library row, lyrics, playlist
    entries and likes, and folders left empty (album, then artist) up to the
    library root. Returns (deleted ids, errors)."""
    from lyrics.service import delete_row as _delete_lyrics
    from database import get_conn
    root = Path(config.music_library_dir).resolve()
    deleted, errors = [], []
    for beets_id in ids:
        song = _beets().get_song(beets_id)
        if not song:
            continue
        path = song.get("path", "")
        file_path = Path(path) if path else None
        if file_path and file_path.exists():
            try:
                file_path.unlink()
                logger.info("Deleted track %d file: %s", beets_id, file_path)
            except OSError as e:
                errors.append(f"{song.get('title') or beets_id}: {e}")
                continue
        _beets().remove_item(beets_id)
        _delete_lyrics(beets_id)
        with get_conn() as conn:
            conn.execute("DELETE FROM playlist_tracks WHERE beets_id=?", (beets_id,))
            conn.execute("DELETE FROM user_likes WHERE beets_id=?", (beets_id,))
        deleted.append(beets_id)
        # Empty folders up to (not including) the library root; a cover or
        # other leftovers keep a folder.
        d = file_path.parent if file_path else None
        while d is not None:
            try:
                rd = d.resolve()
                if rd == root or root not in rd.parents or any(rd.iterdir()):
                    break
                rd.rmdir()
            except OSError:
                break
            d = d.parent
    return deleted, errors


@app.route("/api/library/delete", methods=["POST"])
@_admin_only
def api_library_delete():
    """Admin: delete tracks from the server for good. {"ids": [beets ids]}."""
    ids = (request.get_json(silent=True) or {}).get("ids") or []
    try:
        ids = [int(i) for i in ids][:2000]
    except (TypeError, ValueError):
        return _err("ids must be numbers")
    deleted, errors = _delete_tracks(ids)
    return jsonify({"deleted": deleted, "errors": errors})


@app.route("/api/admin/blocked-tracks")
@_admin_only
def api_admin_blocked_tracks():
    """Admin: tracks already in the library by artists from a blocked country
    (search/country_block.py), for a manual clean-up. Unknown artists are
    looked up in the background; `unchecked` says how many are left, and the
    page asks again until it is 0."""
    import sqlite3
    from search import country_block
    conn = sqlite3.connect(str(config.beets.db_path))
    rows = conn.execute("SELECT id, title, artist, albumartist, album FROM items").fetchall()
    conn.close()
    by_name: dict[str, list[tuple]] = {}
    for row in rows:
        for n in {row[2] or "", row[3] or ""}:
            for part in country_block.split_artists(n):
                if part:
                    by_name.setdefault(part, []).append(row)
    try:
        hidden, unchecked = _run(country_block.blocked(list(by_name), wait=5), timeout=10)
    except Exception as exc:
        return _err(f"Country check failed: {exc}", 502)
    artists = []
    for name in sorted(hidden, key=str.casefold):
        tracks = {r[0]: {"id": r[0], "title": r[1], "artist": r[2], "album": r[4]} for r in by_name[name]}
        artists.append({"name": name, "tracks": sorted(tracks.values(), key=lambda t: (t["album"] or "", t["title"] or ""))})
    return jsonify({"artists": artists, "checked": len(by_name) - len(unchecked),
                    "total": len(by_name), "unchecked": len(unchecked)})


@app.route("/api/beets/song/<int:beets_id>/delete", methods=["POST"])
@_admin_only
def api_beets_delete_song(beets_id: int):
    song = _beets().get_song(beets_id)
    if not song:
        return _err("Not found", 404)
    path = song.get("path", "")
    if not path:
        return _err("No file path", 400)
    file_path = Path(path)
    if file_path.exists():
        try:
            file_path.unlink()
            logger.info("Deleted beets track file: %s", file_path)
        except OSError as e:
            return jsonify({"deleted": False, "error": str(e)})
    _beets().remove_item(beets_id)
    from lyrics.service import delete_row as _delete_lyrics
    _delete_lyrics(beets_id)
    return jsonify({"deleted": True, "path": str(file_path)})


# ── Player state & devices ────────────────────────────────────────────────────
#
# All of this now lives in player/ — PlayerState (single source of truth for
# playback), the /api/player/*  + /api/stream/<id> routes, and the presence
# registry / heartbeat. Nothing player-device-specific runs in this process
# anymore: every device, including one running on the same machine as this
# server, is a `player.cast_client` (or a browser tab) talking to the routes
# registered below exactly the same way.

_hub = PlayerHub()
init_devices(_hub)
found_speakers.ensure_key()
init_player_routes(_hub)
app.register_blueprint(devices_bp)
app.register_blueprint(player_bp)
init_lyrics_routes(_lyrics_service, _loop)
app.register_blueprint(lyrics_bp)

# Docker sends SIGTERM on `docker restart`/`docker stop` — flush the
# snapshot immediately so a restart during active use never reloads a
# stale queue (the debounced save alone isn't enough: see
# PlayerState._save_snapshot_debounced for why continuous activity can
# starve it).
def _flush_player_state_on_shutdown(signum, frame):
    try:
        _hub.flush()
    except Exception:
        logger.warning("Failed to flush player state on shutdown", exc_info=True)
    sys.exit(0)


signal.signal(signal.SIGTERM, _flush_player_state_on_shutdown)


# ── App factory / startup ─────────────────────────────────────────────────────

def create_app() -> Flask:
    config.ensure_dirs()
    init_db()
    return app


if __name__ == "__main__":
    create_app()
    # Werkzeug's dev server was dropping long-lived connections under the load
    # this app actually puts on it (an SSE stream per device + audio streaming
    # + concurrent downloads) — the cast client logged
    # "TransferEncodingError: Not enough data to satisfy transfer length
    # header" on its SSE feed, and playback stalled silently. waitress is a
    # real WSGI server that handles those properly.
    #
    # Single process with a thread pool is the ONLY workable shape here:
    # PlayerState (player/state.py) is an in-memory singleton holding the
    # queue, the active device and the SSE subscriber list, so multiple
    # worker processes would each get their own divergent player.
    #
    # SSE is safe under waitress because the generator in player/routes.py
    # emits `: keepalive` every 25s, well inside the default channel_timeout.
    if config.web.debug:
        # Auto-reload and the debugger are dev-server features worth keeping
        # when explicitly asked for.
        app.run(host=config.web.host, port=config.web.port, debug=True, threaded=True)
    else:
        try:
            from waitress import serve
        except ImportError:
            logger.warning(
                "waitress not installed — falling back to the Flask dev server. "
                "Rebuild the image (docker build -t music-manager:latest .) to "
                "pick it up from requirements.txt."
            )
            app.run(host=config.web.host, port=config.web.port, threaded=True)
        else:
            logger.info("Serving via waitress on %s:%s", config.web.host, config.web.port)
            serve(app, host=config.web.host, port=config.web.port, threads=64, connection_limit=400)