"""Inbox: music files dropped into a folder (or uploaded in the browser) are
identified, checked and filed into the library the same way Grail's own
downloads are (metadata/postprocess.py): fingerprinted when tags are thin,
tagged, given cover art, checked for a lossy source, and moved to
`Artist/Year - Album/NN - Title`.

The inbox folder is INBOX_DIR (docker-compose mounts ./inbox there), else
`data/inbox`. A file is taken once it has stopped changing, so a slow copy
over the network is never picked up half-written. What can't be added is
moved aside, never deleted:

    _Not added/Already in library/   the library has this track already
    _Not added/Blocked/              an artist from a blocked country
    _Not added/Failed/               unreadable, or the move failed

Uploads land in `Uploads/<user> <time>/` while they arrive (as `.part`
files) and are then picked up like anything else.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from config import DATA_DIR

logger = logging.getLogger(__name__)

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".alac", ".ogg", ".oga", ".opus",
              ".ape", ".wv", ".wav", ".aiff", ".aif", ".webm"}
NOT_ADDED = "_Not added"
UPLOADS = "Uploads"
PART = ".part"
POLL_SECONDS = 10
SETTLE_SECONDS = 20          # unchanged this long = finished copying
LOG_KEEP = 300


def inbox_dir() -> Path:
    d = Path(os.environ.get("INBOX_DIR") or (DATA_DIR / "inbox"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_part(name: str) -> str:
    name = re.sub(r'[\x00-\x1f<>:"\\|?*]', "_", name).strip().strip(".")
    return name[:180] or "file"


def safe_relative(rel: str) -> Path | None:
    """An uploaded file's relative path (a folder upload keeps its folders),
    cleaned: no absolute paths, no '..', no hidden or reserved names."""
    parts = [p for p in re.split(r"[\\/]+", rel or "") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    parts = [_safe_part(p) for p in parts]
    if parts[0].startswith("_") or any(p.startswith(".") for p in parts):
        parts = [p.lstrip("._") or "file" for p in parts]
    return Path(*parts[-4:])          # artist/album/disc/file at most


def is_audio(path: Path) -> bool:
    return path.suffix.lower() in AUDIO_EXTS


class Inbox:
    def __init__(self) -> None:
        self._seen: dict[str, tuple[int, float, float]] = {}   # path -> (size, mtime, first seen unchanged)
        self._lock = threading.Lock()
        self._log_path = DATA_DIR / "inbox_log.json"
        self._log: list[dict] = self._load_log()
        self.current: str | None = None
        self.waiting = 0
        self._wake = asyncio.Event()
        self._post = None
        self.on_track_added = None        # (beets_id) -> None or a coroutine
        self._owners: dict[str, int] = {}  # upload folder -> user id

    # ── log ──────────────────────────────────────────────────────────────

    def _load_log(self) -> list[dict]:
        try:
            return json.loads(self._log_path.read_text())[-LOG_KEEP:]
        except Exception:
            return []

    def _record(self, entry: dict) -> None:
        entry["at"] = time.time()
        with self._lock:
            self._log.append(entry)
            self._log = self._log[-LOG_KEEP:]
            try:
                tmp = self._log_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self._log))
                tmp.replace(self._log_path)
            except Exception:
                logger.warning("Inbox log not saved", exc_info=True)

    def status(self, limit: int = 60, user_id: int | None = None, admin: bool = True) -> dict:
        """What happened to the files: for the admin all of them (the inbox
        folder's too), for anyone else only what they sent."""
        with self._lock:
            mine = [e for e in self._log if admin or (user_id and e.get("user_id") == user_id)]
            log = [dict(e) for e in reversed(mine[-limit:])]
        return {"folder": str(inbox_dir()), "current": self.current,
                "waiting": self.waiting, "log": log}

    def clear(self, user_id: int | None, admin: bool = False) -> int:
        """Forgets the lines this person sees (the files stay where they went).
        Returns how many."""
        with self._lock:
            keep = [] if admin else [e for e in self._log if not user_id or e.get("user_id") != user_id]
            gone = len(self._log) - len(keep)
            self._log = keep
            try:
                tmp = self._log_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self._log))
                tmp.replace(self._log_path)
            except Exception:
                logger.warning("Inbox log not saved", exc_info=True)
        return gone

    # ── uploads ──────────────────────────────────────────────────────────

    def upload_folder(self, username: str, user_id: int, batch: str) -> Path:
        """One folder per upload batch, so an album's files stay together."""
        batch = re.sub(r"[^0-9A-Za-z_-]", "", batch)[:40] or time.strftime("%Y%m%d-%H%M%S")
        d = inbox_dir() / UPLOADS / _safe_part(f"{username} {batch}")
        d.mkdir(parents=True, exist_ok=True)
        self._owners[str(d)] = user_id
        return d

    def save_upload(self, folder: Path, rel: Path, stream) -> Path:
        dest = folder / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest = dest.with_name(f"{dest.stem} ({int(time.time())}){dest.suffix}")
        tmp = dest.with_name(dest.name + PART)
        with open(tmp, "wb") as out:
            shutil.copyfileobj(stream, out, 1024 * 1024)
        tmp.replace(dest)
        self.wake()
        return dest

    def _owner_of(self, path: Path) -> int | None:
        for folder, uid in self._owners.items():
            if str(path).startswith(folder + os.sep):
                return uid
        return None

    # ── the loop ─────────────────────────────────────────────────────────

    def wake(self) -> None:
        loop = getattr(self, "_loop", None)
        if loop:
            loop.call_soon_threadsafe(self._wake.set)

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        asyncio.run_coroutine_threadsafe(self._run(), loop)

    async def _run(self) -> None:
        self._wake = asyncio.Event()
        await asyncio.sleep(5)
        logger.info("Inbox: watching %s", inbox_dir())
        while True:
            try:
                await self._pass()
            except Exception:
                logger.exception("Inbox pass failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), POLL_SECONDS)
            except asyncio.TimeoutError:
                pass

    def _ready_files(self) -> tuple[list[Path], int]:
        """Audio files that stopped changing, by folder and name; and how
        many are still arriving."""
        root = inbox_dir()
        now = time.time()
        ready, arriving, seen = [], 0, {}
        for dirpath, dirnames, filenames in os.walk(root):
            if Path(dirpath) == root:
                dirnames[:] = [d for d in dirnames if not d.startswith("_")]
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for name in filenames:
                p = Path(dirpath) / name
                if name.startswith(".") or not is_audio(p):
                    if name.endswith(PART):
                        arriving += 1
                    continue
                try:
                    st = p.stat()
                except OSError:
                    continue
                key = str(p)
                prev = self._seen.get(key)
                if prev and prev[0] == st.st_size and prev[1] == st.st_mtime:
                    since = prev[2]
                else:
                    since = now
                seen[key] = (st.st_size, st.st_mtime, since)
                if now - since >= SETTLE_SECONDS or (now - st.st_mtime >= SETTLE_SECONDS and prev):
                    ready.append(p)
                else:
                    arriving += 1
        self._seen = seen
        ready.sort(key=lambda p: (str(p.parent).lower(), p.name.lower()))
        return ready, arriving

    async def _pass(self) -> None:
        ready, arriving = await asyncio.to_thread(self._ready_files)
        self.waiting = len(ready) + arriving
        for p in ready:
            if not p.exists():
                continue
            self.current = str(p.relative_to(inbox_dir()))
            try:
                await self._take(p)
            except Exception as exc:
                logger.exception("Inbox: %s failed", p)
                self._set_aside(p, "Failed", f"{type(exc).__name__}: {exc}")
            finally:
                self.current = None
                self.waiting = max(0, self.waiting - 1)
        if ready:
            await asyncio.to_thread(self._tidy)

    # ── one file ─────────────────────────────────────────────────────────

    @staticmethod
    def _read_tags(path: Path) -> dict[str, Any]:
        import mutagen
        try:
            f = mutagen.File(str(path), easy=True)
        except Exception:
            f = None
        if f is None:
            raise ValueError("not a readable audio file")
        t = f.tags or {}

        def first(*keys):
            for k in keys:
                v = t.get(k)
                if v:
                    return str(v[0]).strip()
            return ""

        def number(v: str):
            m = re.match(r"\s*(\d+)", v or "")
            return int(m.group(1)) if m else None

        year = number(first("date", "originaldate", "year"))
        return {
            "title": first("title"),
            "artist": first("artist", "albumartist"),
            "album": first("album"),
            "year": str(year) if year and 1000 < year < 3000 else None,
            "track": number(first("tracknumber")),
            "disc": number(first("discnumber")) or 1,
        }

    def _post_processor(self):
        if self._post is None:
            from metadata.postprocess import PostProcessor
            self._post = PostProcessor()
        return self._post

    async def _take(self, path: Path) -> None:
        from metadata.convert import ensure_playable
        from search import country_block

        rel = str(path.relative_to(inbox_dir()))
        owner = self._owner_of(path)
        item = await asyncio.to_thread(self._read_tags, path)
        if not item["title"] and not item["artist"]:
            # "Artist - Title.mp3" is the commonest untagged name
            m = re.match(r"^(?:\d+[\s.\-_]+)?(.+?)\s+-\s+(.+)$", path.stem)
            if m:
                item["artist"], item["title"] = m.group(1).strip(), m.group(2).strip()
        post = self._post_processor()
        fields, release_mbid, rg_mbid = await post.resolve_fields(item, path)

        names = [n for n in (fields.get("artist"), fields.get("albumartist")) if n]
        try:
            hit = await country_block.any_blocked(*names)
        except Exception:
            hit = None
        if hit:
            import settings
            self._set_aside(path, "Blocked", f"{hit}. {settings.get('blocked_message')}")
            return

        dest = post._final_path(path, fields)
        twin = self._in_library(dest)
        if twin:
            from config import config
            try:
                shown = str(twin.relative_to(config.music_library_dir))
            except ValueError:
                shown = twin.name
            self._set_aside(path, "Already in library", shown, fields=fields)
            return

        path = await asyncio.to_thread(ensure_playable, path)
        final, quality = await post.apply_fields(path, fields, release_mbid, rg_mbid)
        if not final:
            self._set_aside(path, "Failed", "could not move it into the library")
            return

        from beets_library import get_item_id
        beets_id = get_item_id(final)
        if beets_id and owner:
            import accounts
            accounts.set_track_owner(beets_id, owner)
        if beets_id and self.on_track_added:
            try:
                res = self.on_track_added(beets_id)
                if asyncio.iscoroutine(res):
                    asyncio.ensure_future(res)
            except Exception:
                logger.exception("Inbox: after-add hook failed")
        from config import config
        self._record({
            "file": rel, "status": "added",
            "artist": fields.get("artist") or "", "title": fields.get("title") or "",
            "album": fields.get("album") or "",
            "path": str(Path(final).relative_to(config.music_library_dir)) if str(final).startswith(str(config.music_library_dir)) else str(final),
            "quality": (quality or {}).get("verdict"), "user_id": owner,
        })
        logger.info("Inbox: %s → %s", rel, final)

    @staticmethod
    def _in_library(dest: Path) -> Path | None:
        """The same track already filed (in any format)."""
        if dest.exists():
            return dest
        if dest.parent.is_dir():
            for sib in dest.parent.iterdir():
                if sib.stem == dest.stem and is_audio(sib):
                    return sib
        return None

    def _set_aside(self, path: Path, why: str, message: str = "", fields: dict | None = None) -> None:
        root = inbox_dir()
        try:
            rel = path.relative_to(root)
        except ValueError:
            rel = Path(path.name)
        dest = root / NOT_ADDED / why / rel
        try:
            if path.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.exists():
                    dest = dest.with_name(f"{dest.stem} ({int(time.time())}){dest.suffix}")
                shutil.move(str(path), str(dest))
        except Exception:
            logger.warning("Inbox: could not set %s aside", path, exc_info=True)
        status = {"Already in library": "duplicate", "Blocked": "blocked"}.get(why, "failed")
        f = fields or {}
        self._record({"file": str(rel), "status": status, "message": message,
                      "artist": f.get("artist") or "", "title": f.get("title") or "",
                      "album": f.get("album") or "",
                      "path": str(dest.relative_to(root)) if str(dest).startswith(str(root)) else "",
                      "user_id": self._owner_of(path)})
        logger.info("Inbox: %s not added (%s) %s", rel, why, message)

    def _tidy(self) -> None:
        """Folders left with no music in them go (covers, .cue and .log
        files of an album that was filed); `_Not added` stays."""
        root = inbox_dir()
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            d = Path(dirpath)
            if d == root or NOT_ADDED in d.relative_to(root).parts:
                continue
            if d == root / UPLOADS:
                continue
            try:
                left = list(d.iterdir())
            except OSError:
                continue
            if any(x.is_dir() or is_audio(x) or x.name.endswith(PART) for x in left):
                continue
            # only leftovers of an album (art, cue, log, txt, playlists)
            if all(x.suffix.lower() in {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".cue",
                                         ".log", ".txt", ".nfo", ".m3u", ".m3u8", ".accurip", ".sfv",
                                         ".md5", ".ffp", ".db", ".ini"} or x.name == ".DS_Store"
                   for x in left):
                shutil.rmtree(d, ignore_errors=True)
                self._owners.pop(str(d), None)


inbox = Inbox()
