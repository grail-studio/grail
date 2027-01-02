from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

from accounts import current_user_id, set_track_owner
from beets_library import get_item_id
from config import config
import performance
from database import (
    DownloadStatus,
    cancel_download,
    enqueue_download,
    get_download,
    get_next_queued,
    record_download_history,
    update_download_status,
)
from downloader.soulseek import SoulseekDownloader
from search import country_block
from downloader.youtube import YouTubeDownloader
from metadata.convert import ensure_playable
from metadata.postprocess import PostProcessor
from downloader import live

logger = logging.getLogger(__name__)



_COPY_MARK = re.compile(r"\s*[\(\[]\d{1,2}[\)\]]\s*$")


def _one_per_song(files: list[dict]) -> list[dict]:
    """A peer's folder often holds a song twice ("Fade.flac" and
    "Fade (1).flac"). Keep one file per song: the better-rated, and of two
    equal the one without the copy mark."""
    best: dict[str, dict] = {}
    for f in files:
        name = (f.get("filename") or "").replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
        marked = bool(_COPY_MARK.search(name))
        key = (f.get("album_track") or _COPY_MARK.sub("", name)).casefold().strip()
        rank = (f.get("quality_rating") or 0, not marked)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, f)
    keep = {id(f) for _, f in best.values()}
    return [f for f in files if id(f) in keep]

def _private_copy(path: Path) -> Path:
    import shutil
    copy = path.with_name(f".tagging-{path.name}")
    shutil.copy2(path, copy)
    path.unlink(missing_ok=True)
    final = path
    copy.rename(final)          # a new file under the old name; readers keep the old one
    return final


class DownloadManager:
    """
    Async download queue runner.
    Call start() once; it runs background workers until stop() is called.
    """

    def __init__(self) -> None:
        self._soulseek = SoulseekDownloader()
        self._youtube = YouTubeDownloader()
        self._postprocess = PostProcessor()
        # How many at once follows Settings → Server (performance.py), asked
        # each time a download wants to start.
        self._busy = 0
        self.processing: set[int] = set()     # ids the worker is on right now
        self._running = False
        self._future = None  # concurrent.futures.Future from run_coroutine_threadsafe
        self._loop: asyncio.AbstractEventLoop | None = None
        self.on_download_complete: "callable | None" = None
        # async (beets_id, item) -> None, fired in the background once a
        # download is registered in the library (lyrics lookup hangs off it).
        self.on_track_added: "callable | None" = None

    # ── Public API ────────────────────────────────────────────────────────────

    def enqueue(
        self,
        *,
        source: str,
        title: str,
        download_url: str,
        **kwargs,
    ) -> int:
        priority = self._compute_priority(source, kwargs.get("quality_rating", 0))
        # Public callers use format= but enqueue_download uses fmt= to avoid shadowing builtin
        if "format" in kwargs:
            kwargs["fmt"] = kwargs.pop("format")
        # Tag the download with whoever asked for it, so the track can later
        # show (and be sorted by) who added it.
        kwargs.setdefault("user_id", current_user_id())
        return enqueue_download(
            source=source,
            title=title,
            download_url=download_url,
            priority=priority,
            **kwargs,
        )

    def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        if self._running:
            return
        self._running = True
        _loop = loop or asyncio.get_event_loop()
        self._loop = _loop
        # run_coroutine_threadsafe is thread-safe; create_task is NOT when called
        # from a thread other than the one running the event loop.
        self._future = asyncio.run_coroutine_threadsafe(self._worker_loop(), _loop)
        logger.info("DownloadManager started")

    async def stop(self) -> None:
        self._running = False
        fut = getattr(self, '_future', None)
        if fut:
            fut.cancel()
        await asyncio.gather(
            self._soulseek.close(),
            self._youtube.close(),
            return_exceptions=True,
        )
        logger.info("DownloadManager stopped")

    def cancel(self, download_id: int) -> None:
        cancel_download(download_id)
        if self._loop:
            asyncio.run_coroutine_threadsafe(self._soulseek.cancel_active(download_id), self._loop)

    def get_status(self, download_id: int) -> dict | None:
        return get_download(download_id)

    # ── Worker ────────────────────────────────────────────────────────────────

    async def _worker_loop(self) -> None:
        while self._running:
            # A free turn first (Settings → Server): what waits stays "queued".
            # Asked each second, so a change in Settings counts at once.
            while self._busy >= performance.downloads_at_once():
                await asyncio.sleep(1)
            item = get_next_queued()
            if item is None:
                await asyncio.sleep(2)
                continue
            self._busy += 1
            # Claim the item BEFORE spawning the task so the next loop iteration
            # doesn't pick the same queued item again (status update inside the task
            # would be too late — 0.1 s sleep is not enough).
            update_download_status(item["id"], DownloadStatus.DOWNLOADING, progress_pct=0.0)
            asyncio.create_task(self._process(item))
            await asyncio.sleep(0.1)

    @staticmethod
    def _was_cancelled(download_id: int) -> bool:
        row = get_download(download_id)
        return bool(row and row["status"] == DownloadStatus.CANCELLED)

    def _write_history(self, item: dict, status: str,
                       local_path: str | None = None,
                       peer_username: str = "",
                       error_message: str | None = None) -> None:
        url: str = item.get("download_url", "")
        peer = peer_username or (url.split("/")[2] if url.startswith("soulseek://") else "")
        try:
            record_download_history(
                queue_id=item["id"],
                source=item.get("source", ""),
                title=item.get("title", ""),
                artist=item.get("artist"),
                album=item.get("album"),
                year=item.get("year"),
                fmt=item.get("format"),
                bitrate_kbps=item.get("bitrate_kbps"),
                peer_username=peer or None,
                download_url=url or None,
                local_path=local_path,
                status=status,
                error_message=error_message,
            )
        except Exception:
            logger.exception("Failed to write download history for %d", item["id"])

    async def _dispatch_download(self, item: dict) -> tuple[Path | None, str, float, str | None]:
        source: str = item["source"]
        download_id: int = item["id"]
        dest_dir = config.download_dir / source

        def _progress(pct: float) -> None:
            update_download_status(download_id, DownloadStatus.DOWNLOADING, progress_pct=pct)

        if source == "soulseek":
            path, username, speed = await self._try_soulseek_candidates(item, dest_dir, _progress)
            error = None if path else self._failure_text(item)
            return path, username, speed, error

        if source in ("youtube", "bandcamp"):
            path, error = await self._youtube.download(item["download_url"], dest_dir, on_progress=_progress)
            if path and await self._another_song(item, Path(path)):
                return None, "", 0.0, "The video has another song under that name"
            return path, "", 0.0, error

        raise ValueError(f"Unknown source: {source}")

    async def _another_song(self, item: dict, path: Path, key: tuple[str, str] | None = None) -> bool:
        """The file is held against Deezer's preview of the song asked for
        (downloader/verify.py): another song is thrown away and the next
        copy tried. Can't tell (no preview, say): kept, as before."""
        from downloader import verify
        artist = item.get("wanted_artist") or item.get("artist") or ""
        title = item.get("wanted_title") or item.get("title") or ""
        try:
            same, why = await verify.is_the_song(path, artist, title)
        except Exception:
            logger.warning("Checking download %d against the preview failed", item["id"], exc_info=True)
            return False
        logger.info("Download %d: %s (%s)", item["id"],
                    {True: "the song asked for", False: "another song", None: "can't tell"}[same], why)
        if same is not False:
            return False
        if key:
            self._soulseek.reasons[key] = "another song"
        path.unlink(missing_ok=True)
        return True

    def _failure_text(self, item: dict) -> str:
        """Why the last person asked didn't send it, in plain words."""
        fallbacks = json.loads(item.get("candidates_json") or "[]")
        urls = [item["download_url"]] + [c["download_url"] for c in fallbacks]
        why, who = "", ""
        for url in urls:
            parts = url.replace("soulseek://", "").split("/", 1)
            if len(parts) == 2 and (reason := self._soulseek.reasons.get((parts[0], parts[1]))):
                who, why = parts[0], reason.lower()
        if len(urls) > 1:
            return f"None of {len(urls)} people could send it"
        who = who or item["download_url"].replace("soulseek://", "").split("/", 1)[0]
        for words, text in (
            (("try again later", "too many"), "is too busy right now"),
            (("banned", "verification", "not allowed", "blocked"), "doesn't let us download"),
            (("not shared", "not available"), "no longer shares this file"),
            (("no answer in their queue",), "kept us waiting in the queue too long"),
            (("offline", "failed to connect", "unreachable"), "is offline"),
            (("another song",), "had another song under that name"),
            (("closed", "timed out", "stalled", "timeout"), "lost the connection"),
        ):
            if any(w in why for w in words):
                return f"{who} {text}"
        return f"{who} didn't send the file"

    async def _try_soulseek_candidates(
        self, item: dict, dest_dir: Path, progress_cb
    ) -> tuple[Path | None, str, float]:
        """Try primary URL then fallback candidates until one succeeds.
        Returns (local_path, username, speed_kbps)."""
        candidates_raw = item.get("candidates_json")
        fallbacks: list[dict] = json.loads(candidates_raw) if candidates_raw else []

        urls_to_try = [item["download_url"]] + [c["download_url"] for c in fallbacks]
        sizes_to_try = [item.get("file_size_bytes")] + [c.get("file_size_bytes") for c in fallbacks]

        for i, (url, size) in enumerate(zip(urls_to_try, sizes_to_try)):
            parts = url.replace("soulseek://", "").split("/", 1)
            if len(parts) != 2:
                continue
            username, remote_path = parts[0], parts[1]
            if i > 0:
                logger.info("Trying fallback candidate %d: %s/%s", i, username, remote_path.rsplit("\\", 1)[-1])
            live.started(item["id"], remote_path, size or 0, item.get("duration_seconds"))
            result = await self._soulseek.download(
                username, remote_path, dest_dir,
                on_progress=progress_cb,
                file_size_bytes=size,
                download_id=item["id"],
            )
            if result is not None:
                live.finished(item["id"])
                if await self._another_song(item, Path(result), (username, remote_path)):
                    continue
                return result, username, self._soulseek.last_speed_kbps
            if self._was_cancelled(item["id"]):
                return None, "", 0.0
            logger.warning("Candidate %d unreachable, trying next", i)

        return None, "", 0.0

    async def _post_process(
        self,
        download_id: int,
        item: dict,
        local_path: Path,
        peer_username: str = "",
        peer_speed_kbps: float = 0.0,
    ) -> None:
        try:
            size = local_path.stat().st_size
        except OSError as exc:
            err = f"File not found after download: {exc}"
            logger.error("Post-process: file missing %d: %s — %s", download_id, local_path, exc)
            update_download_status(download_id, DownloadStatus.FAILED, error_message=err)
            self._write_history(item, "failed", peer_username=peer_username, error_message=err)
            return

        if size == 0:
            err = "Downloaded file is empty"
            update_download_status(download_id, DownloadStatus.FAILED, error_message=err)
            self._write_history(item, "failed", peer_username=peer_username, error_message=err)
            local_path.unlink(missing_ok=True)
            return

        # Resolve canonical tags (artist/album/title, MusicBrainz gap-fill),
        # write them, move into the library layout, cover art, DB registration —
        # all in one place. See metadata/postprocess.py for why this no longer
        # delegates to `beet import`'s per-track fingerprint auto-tagging.
        item = {**item, "peer_username": peer_username}
        # Opus/Ogg/APE/WavPack → FLAC: the iPhone app can't play those
        # (metadata/convert.py). YouTube is asked for AAC first, so this
        # only happens when a video has no AAC stream, or a peer shares one.
        local_path = await asyncio.to_thread(ensure_playable, local_path)
        # Someone listens to it as it came: tagging writes into the file and
        # would shift the bytes under them. Tag a copy; they keep the original
        # (open, so it stays readable even once it is removed).
        if live.reading(download_id):
            local_path = await asyncio.to_thread(_private_copy, local_path)
        # Who the file itself says it is by, before tagging writes over it
        # with what was asked for: a file picked by hand (or mislabelled) can
        # be someone else's, and the tags written after would hide that.
        came_as = self._tag_artists(local_path)
        library_path, quality = await self._postprocess.tag_and_move(local_path, item)
        # The tags can name an artist the search didn't (a mislabelled
        # Soulseek file): a blocked one is taken out again.
        tagged = list(dict.fromkeys(came_as + self._tag_artists(library_path or local_path)))
        if tagged and await self._refuse_blocked(download_id, item, *tagged):
            if library_path:
                self._discard(Path(library_path))
            else:
                Path(local_path).unlink(missing_ok=True)
            return
        is_transcoded = bool(quality) and quality["verdict"] != "OK full-range"
        if library_path:
            logger.info("Download %d → library: %s", download_id, library_path)
            try:
                beets_id = get_item_id(library_path)
            except Exception:
                beets_id = None
            if beets_id:
                live.landed(download_id, beets_id)
            if beets_id and item.get("user_id"):
                try:
                    set_track_owner(beets_id, item["user_id"])
                except Exception:
                    logger.exception("Could not tag download %d with its owner", download_id)
            if beets_id and self.on_track_added:
                asyncio.ensure_future(self._fire_track_added(beets_id, item))
        else:
            logger.warning("Download %d: tagging/move failed, file left at %s", download_id, local_path)

        update_download_status(
            download_id, DownloadStatus.COMPLETED,
            progress_pct=100.0, is_transcoded=is_transcoded,
        )
        self._write_history(
            item, "complete",
            local_path=str(library_path) if library_path else str(local_path),
            peer_username=peer_username,
        )

        if self.on_download_complete:
            try:
                await self.on_download_complete()
            except Exception as exc:
                logger.warning("Post-download hook failed: %s", exc)

    async def _fire_track_added(self, beets_id: int, item: dict) -> None:
        try:
            await self.on_track_added(beets_id, item)
        except Exception:
            logger.exception("on_track_added hook failed for %s", beets_id)

    async def _refuse_blocked(self, download_id: int, item: dict, *names: str) -> bool:
        """Artists from a blocked country are never added, however they were
        found (search/country_block.py): marks the download failed."""
        try:
            hit = await country_block.any_blocked(*names)
        except Exception:
            logger.exception("Country check failed for download %d", download_id)
            return False
        if not hit:
            return False
        import settings
        err = f"Blocked: {hit}. {settings.get('blocked_message')}"
        logger.info("Download %d refused: %r is from a blocked country", download_id, hit)
        update_download_status(download_id, DownloadStatus.FAILED, error_message=err)
        self._write_history(item, "failed", error_message=err)
        return True

    @staticmethod
    def _tag_artists(path: Path) -> list[str]:
        try:
            import mutagen
            f = mutagen.File(str(path), easy=True)
            if not f or not f.tags:
                return []
            return [v for k in ("artist", "albumartist") for v in (f.tags.get(k) or [])]
        except Exception:
            return []

    @staticmethod
    def _discard(path: Path) -> None:
        """Remove a refused file from the library, and its album and artist
        folders once nothing but cover art is left in them."""
        from beets_library import remove_item_by_path
        try:
            remove_item_by_path(path)
        except Exception:
            logger.exception("Could not drop %s from the library database", path)
        path.unlink(missing_ok=True)
        root = Path(config.music_library_dir).resolve()
        folder = path.parent
        for _ in range(2):
            if folder.resolve() == root or root not in folder.resolve().parents:
                break
            rest = list(folder.iterdir())
            if any(not (p.is_file() and p.stem.lower() in ("cover", "folder")) for p in rest):
                break
            for p in rest:
                p.unlink(missing_ok=True)
            folder.rmdir()
            folder = folder.parent

    async def _process(self, item: dict) -> None:
        download_id: int = item["id"]
        self.processing.add(download_id)
        try:
            await self._process_in_turn(item, download_id)
        finally:
            live.ended(download_id)
            self._busy -= 1
            self.processing.discard(download_id)

    def waiting(self, download_id: int) -> dict | None:
        """Waiting in someone's upload queue: {"user", "place"}, else None."""
        return self._soulseek.waiting.get(download_id)

    async def _process_in_turn(self, item: dict, download_id: int) -> None:
        # Status already set to DOWNLOADING by _worker_loop before task creation
        if await self._refuse_blocked(download_id, item, item.get("artist") or ""):
            return
        # The tags are looked up while the file comes, not after it.
        prefetch = asyncio.create_task(self._postprocess.prefetch(item))
        try:
            local_path, peer_username, peer_speed_kbps, error_reason = await self._dispatch_download(item)
        except Exception as exc:
            logger.exception("Download %d failed: %s", download_id, exc)
            if self._was_cancelled(download_id):
                return
            err = str(exc)
            update_download_status(download_id, DownloadStatus.FAILED, error_message=err)
            self._write_history(item, "failed", error_message=err)
            return

        if local_path is None:
            if self._was_cancelled(download_id):
                return
            err = error_reason or "Download failed — try a different result"
            update_download_status(download_id, DownloadStatus.FAILED, error_message=err)
            self._write_history(item, "failed", error_message=err)
            return

        update_download_status(
            download_id, DownloadStatus.DOWNLOADING,
            progress_pct=90.0, local_path=str(local_path),
        )
        try:
            await asyncio.wait_for(asyncio.shield(prefetch), 30)
        except Exception:
            pass

        await self._post_process(download_id, item, local_path, peer_username, peer_speed_kbps)

    def enqueue_album(
        self,
        *,
        username: str,
        files: list[dict],
        artist: str = "",
        album: str = "",
        year: int | None = None,
    ) -> list[int]:
        """Queue all files from an album folder. Returns list of download IDs."""
        ids: list[int] = []
        for f in _one_per_song(files):
            filename: str = f.get("filename", "")
            if not filename:
                continue
            quality = f.get("quality_rating") or 0
            fallback_title = filename.replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            download_id = self.enqueue(
                source="soulseek",
                title=f.get("title") or fallback_title,
                download_url=f"soulseek://{username}/{filename}",
                source_id=f"{username}/{filename}",
                artist=artist,
                album=album,
                year=year,
                track=f.get("track"),
                format=f.get("format", ""),
                bitrate_kbps=f.get("bitrate_kbps"),
                sample_rate_hz=f.get("sample_rate_hz"),
                bit_depth=f.get("bit_depth"),
                file_size_bytes=f.get("size") or f.get("file_size_bytes"),
                quality_rating=quality,
            )
            ids.append(download_id)
        return ids

    # ── Priority calculation ──────────────────────────────────────────────────

    @staticmethod
    def _compute_priority(source: str, quality_rating: int) -> int:
        source_bonus = {"soulseek": 200, "bandcamp": 100, "youtube": 0}
        return source_bonus.get(source, 0) + ((quality_rating or 0) * 10)
