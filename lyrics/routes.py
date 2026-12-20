"""HTTP API for lyrics.

GET  /api/lyrics/<id>            lyrics, or {"status": "searching"} while a lookup runs (poll)
POST /api/lyrics/<id>/offset     {"offset_ms": n} — listener's sync nudge, shared by everyone
POST /api/lyrics/<id>/refresh    search again, Soulseek included
GET  /api/lyrics/backfill        progress of the library-wide fill (admin)
POST /api/lyrics/backfill        {"soulseek": bool} start it (admin)
"""
from __future__ import annotations

import asyncio

from flask import Blueprint, g, jsonify, request

from lyrics import service as svc

lyrics_bp = Blueprint("lyrics", __name__)

_service: svc.LyricsService | None = None
_loop: asyncio.AbstractEventLoop | None = None


def init_lyrics_routes(service: svc.LyricsService, loop: asyncio.AbstractEventLoop) -> None:
    global _service, _loop
    _service, _loop = service, loop


def _schedule(beets_id: int, **kw) -> None:
    async def _go():
        _service.start_lookup(beets_id, **kw)
    asyncio.run_coroutine_threadsafe(_go(), _loop)


@lyrics_bp.route("/api/lyrics/<int:beets_id>")
def api_lyrics(beets_id: int):
    row = svc.get_row(beets_id)
    if _service.is_searching(beets_id):
        return jsonify({**svc.payload(row), "status": "searching"} if not (row and row["raw"])
                       else {**svc.payload(row), "refreshing": True})
    if _service.needs_lookup(row):
        _schedule(beets_id, soulseek=True)
        if not (row and row["raw"]):
            return jsonify({"status": "searching"})
        return jsonify({**svc.payload(row), "refreshing": True})
    return jsonify(svc.payload(row))


@lyrics_bp.route("/api/lyrics/<int:beets_id>/offset", methods=["POST"])
def api_lyrics_offset(beets_id: int):
    data = request.get_json(silent=True) or {}
    try:
        off = int(data.get("offset_ms", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "offset_ms must be a number"}), 400
    if not svc.set_user_offset(beets_id, off):
        return jsonify({"error": "No lyrics for this track"}), 404
    return jsonify({"ok": True, "user_offset_ms": svc.get_row(beets_id)["user_offset_ms"]})


@lyrics_bp.route("/api/lyrics/<int:beets_id>/refresh", methods=["POST"])
def api_lyrics_refresh(beets_id: int):
    _schedule(beets_id, soulseek=True, force=True)
    return jsonify({"status": "searching"})


def _is_admin() -> bool:
    return bool(getattr(g, "user", None) and g.user["is_admin"])


@lyrics_bp.route("/api/lyrics/backfill", methods=["GET"])
def api_lyrics_backfill_status():
    if not _is_admin():
        return jsonify({"error": "Admin only"}), 403
    return jsonify(_service.backfill_state)


@lyrics_bp.route("/api/lyrics/backfill", methods=["POST"])
def api_lyrics_backfill():
    if not _is_admin():
        return jsonify({"error": "Admin only"}), 403
    if _service.backfill_state.get("running"):
        return jsonify(_service.backfill_state)
    soulseek = bool((request.get_json(silent=True) or {}).get("soulseek", False))
    ids = _service.ids_needing_lookup()

    async def _go():
        asyncio.ensure_future(_service.backfill(ids, soulseek=soulseek))
    asyncio.run_coroutine_threadsafe(_go(), _loop)
    return jsonify({"running": True, "total": len(ids), "done": 0, "soulseek": soulseek})
