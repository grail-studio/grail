from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path

import aiohttp

from downloader import live

from config import config

logger = logging.getLogger(__name__)


# Failures that often pass by themselves: the peer answered late (slskd gave
# up waiting), was busy, or the connection dropped. Asked once more; refusals
# (not shared, banned, cancelled) are not.
_PASSING = re.compile(
    r"try again later|connection closed|too many|timed ?out|connection (refused|reset)"
    r"|unreachable|could not (connect|establish)|failed to establish|remote connection",
    re.I,
)
_RETRY_WAIT = 15


class SoulseekDownloader:
    """Downloads files from slskd using its transfer API."""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self.last_speed_kbps: float = 0.0
        # slskd allows only one concurrent transfer per peer — serialize with per-peer locks
        self._peer_locks: dict[str, asyncio.Lock] = {}
        # download_id -> (username, transfer_id) for transfers currently being polled,
        # so an external cancel request can reach the live slskd transfer.
        self._active: dict[int, tuple[str, str]] = {}
        # (username, remote path) -> why its last transfer failed, in slskd's words.
        self.reasons: dict[tuple[str, str] | None, str] = {}
        # Downloads waiting in the other person's upload queue: id → {"user", "place"}.
        self.waiting: dict[int, dict] = {}

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                base_url=config.slskd.url,
                headers={"X-API-Key": config.slskd.api_key},
                timeout=aiohttp.ClientTimeout(total=None),
                connector=aiohttp.TCPConnector(ssl=False),
            )
        return self._session

    async def download(
        self,
        username: str,
        remote_path: str,
        dest_dir: Path,
        on_progress: callable | None = None,
        file_size_bytes: int | None = None,
        download_id: int | None = None,
    ) -> Path | None:
        """
        Enqueue a transfer in slskd and poll until complete.
        Returns local path on success, None on failure.
        """
        if username not in self._peer_locks:
            self._peer_locks[username] = asyncio.Lock()

        key = (username, remote_path)
        self.reasons.pop(key, None)
        async with self._peer_locks[username]:
            # Some refusals are only for now: the peer has changed the file since
            # the search (ask again with its real size), or is busy / dropped off.
            for attempt in range(3):
                path = await self._download_locked(username, remote_path, dest_dir, on_progress,
                                                   file_size_bytes, download_id)
                if path:
                    return path
                reason = self.reasons.get(key, "")
                size = re.search(r"remote size of (\d+) does not match", reason)
                if size and int(size.group(1)) != file_size_bytes:
                    file_size_bytes = int(size.group(1))
                    logger.info("%s changed the file, asking again with size %d", username, file_size_bytes)
                elif attempt == 0 and _PASSING.search(reason):
                    # Once, after a short wait; then the person picks another copy.
                    logger.info("%s: %s — asking once more", username, reason[:120])
                    await asyncio.sleep(_RETRY_WAIT)
                else:
                    return None
            return None

    async def _download_locked(
        self,
        username: str,
        remote_path: str,
        dest_dir: Path,
        on_progress: callable | None = None,
        file_size_bytes: int | None = None,
        download_id: int | None = None,
    ) -> Path | None:
        """Actual download logic; caller holds the per-peer lock."""
        session = self._get_session()
        filename = remote_path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        local_path = dest_dir / filename
        dest_dir.mkdir(parents=True, exist_ok=True)

        # slskd may still have this file from before a restart of Grail: a
        # transfer still running (or done) is picked up again instead of
        # enqueuing a duplicate, which slskd aborts. A failed one is cleared
        # so the file can be asked for afresh.
        transfer_id: str | None = None
        old = await self._existing_transfer(session, username, remote_path)
        if old:
            state = (old.get("state") or "").lower()
            if "completed" not in state or "succeeded" in state:
                transfer_id = old.get("id")
                logger.info("Resuming slskd transfer %s/%s (%s)", username, filename, old.get("state"))
            else:
                await self._remove_transfer(session, username, old.get("id"))

        # Enqueue transfer; retry only on generic 500s, not peer-unreachable errors
        for attempt in range(0 if transfer_id else 3):
            try:
                async with session.post(
                    config.slskd.endpoint(f"/transfers/downloads/{username}"),
                    json=[{"filename": remote_path, **({"size": file_size_bytes} if file_size_bytes else {})}],
                ) as resp:
                    if not resp.ok:
                        body = await resp.text()
                        logger.error(
                            "Failed to enqueue slskd transfer %s/%s (attempt %d/%d): HTTP %s — %s",
                            username, remote_path, attempt + 1, 3, resp.status, body[:200],
                        )
                        self.reasons[(username, remote_path)] = body[:200] or f"HTTP {resp.status}"
                        if resp.status < 500 or "Failed to connect" in body or "connection" in body.lower():
                            return None
                        await asyncio.sleep(2 ** attempt)
                        continue
                    data = await resp.json()
                    # Response: {"enqueued": [{"id": "...", "filename": "...", ...}], "failed": [...]}
                    enqueued_list = data.get("enqueued", []) if isinstance(data, dict) else []
                    if enqueued_list:
                        transfer_id = enqueued_list[0].get("id")
                    break
            except aiohttp.ClientError as exc:
                logger.error(
                    "Failed to enqueue slskd transfer %s/%s (attempt %d/%d): %s",
                    username, remote_path, attempt + 1, 3, exc,
                )
                await asyncio.sleep(2 ** attempt)

        if not transfer_id:
            # Fall back to polling the transfers list
            transfer_id = await self._find_transfer_id(session, username, remote_path)
        if not transfer_id:
            logger.error("Cannot find transfer id for %s/%s", username, remote_path)
            return None

        if download_id is not None:
            self._active[download_id] = (username, transfer_id)
        try:
            completed, avg_speed_kbps = await self._poll_transfer(session, username, transfer_id, on_progress,
                                                                  key=(username, remote_path), download_id=download_id)
        finally:
            if download_id is not None:
                self._active.pop(download_id, None)
                self.waiting.pop(download_id, None)
        ext = filename.rsplit(".", 1)[-1].upper() if "." in filename else ""
        from database import record_peer_download
        record_peer_download(username, avg_speed_kbps, success=completed, fmt=ext)

        if not completed:
            return None

        self.last_speed_kbps = avg_speed_kbps

        # slskd writes to its download dir (shared volume); find the file there
        found = self._find_on_disk(filename)
        if found:
            import shutil
            dest_dir.mkdir(parents=True, exist_ok=True)
            if found.resolve() == local_path.resolve():
                return local_path
            # Moved, not copied: a copy left slskd's file behind for good
            # (46 GB of them once). Its folder goes too when left empty.
            shutil.move(str(found), str(local_path))
            try:
                if found.parent != config.download_dir and not any(found.parent.iterdir()):
                    found.parent.rmdir()
            except OSError:
                pass
            return local_path

        logger.error("Completed transfer but file not found on disk: %s", filename)
        return None

    @staticmethod
    async def _existing_transfer(session: aiohttp.ClientSession, username: str, remote_path: str) -> dict | None:
        """slskd's newest transfer of this exact file from this peer, if any."""
        try:
            async with session.get(config.slskd.endpoint(f"/transfers/downloads/{username}")) as resp:
                if resp.status == 404:
                    return None
                resp.raise_for_status()
                data = await resp.json()
        except aiohttp.ClientError:
            return None
        dirs = data.get("directories", []) if isinstance(data, dict) else data
        found = [t for d in dirs if isinstance(d, dict) for t in d.get("files", [])
                 if isinstance(t, dict) and t.get("filename") == remote_path]
        return max(found, key=lambda t: t.get("requestedAt") or "", default=None)

    @staticmethod
    async def _remove_transfer(session: aiohttp.ClientSession, username: str, transfer_id: str | None) -> None:
        if not transfer_id:
            return
        try:
            async with session.delete(
                config.slskd.endpoint(f"/transfers/downloads/{username}/{transfer_id}"),
                params={"remove": "true"},
            ) as resp:
                pass
        except aiohttp.ClientError:
            pass

    async def _find_transfer_id(
        self, session: aiohttp.ClientSession, username: str, remote_path: str
    ) -> str | None:
        for _ in range(10):
            t = await self._existing_transfer(session, username, remote_path)
            if t:
                return t.get("id")
            await asyncio.sleep(1)
        return None

    async def _poll_transfer(
        self,
        session: aiohttp.ClientSession,
        username: str,
        transfer_id: str,
        on_progress: callable | None,
        key: tuple[str, str] | None = None,
        download_id: int | None = None,
    ) -> tuple[bool, float]:
        """Returns (succeeded, avg_speed_kbps).

        Guards against transfers that never reach a terminal state — e.g. a peer with
        no free upload slot leaves the transfer sitting in "Queued, Remotely" forever.
        Without a timeout that hangs the poll loop indefinitely (silently: no error,
        no completion, nothing logged) while holding the per-peer lock, starving every
        other queued download for that peer.

        Uses a much longer timeout while the transfer is merely "Queued, Remotely"
        (still waiting for the peer's own upload queue — routinely takes several
        minutes for a popular file, especially for every track after the first in
        an album batch) than while it's actively transferring but has stopped moving
        (a genuine stall). Confirmed via slskd's own transfer records: album batch
        downloads were being self-cancelled by us — "exception": "A task was
        canceled." — seconds before the peer would have started sending, because a
        single short timeout was applied to both situations.
        """
        last_bytes = -1
        last_state = ""
        last_change = time.monotonic()

        while True:
            try:
                async with session.get(
                    config.slskd.endpoint(f"/transfers/downloads/{username}/{transfer_id}")
                ) as resp:
                    resp.raise_for_status()
                    t: dict = await resp.json()
            except aiohttp.ClientError as exc:
                logger.error("Transfer poll error: %s", exc)
                return False, 0.0

            state: str = t.get("state", "")
            progress: float = t.get("percentComplete", 0.0)
            bytes_transferred: int = t.get("bytesTransferred") or 0

            if on_progress:
                try:
                    on_progress(progress)
                except Exception:
                    pass
            if download_id is not None and bytes_transferred:
                live.progress(download_id, bytes_transferred, t.get("size"))

            # slskd uses compound states like "Completed, Succeeded" or "Completed, Aborted"
            state_lower = state.lower()
            if download_id is not None:
                if "queued" in state_lower and "remotely" in state_lower:
                    self.waiting[download_id] = {"user": username, "place": t.get("placeInQueue")}
                else:
                    self.waiting.pop(download_id, None)
            if "succeeded" in state_lower:
                # averageSpeed is in bytes/s
                speed_bps = t.get("averageSpeed") or 0
                return True, speed_bps / 1024
            if any(s in state_lower for s in ("aborted", "cancelled", "timedout", "errored", "rejected")):
                logger.warning("Transfer %s ended with state %s (%s)", transfer_id, state, t.get("exception"))
                self.reasons[key] = t.get("exception") or state
                return False, 0.0

            timeout = (
                config.download.queued_transfer_timeout_seconds
                if "queued" in state_lower
                else config.download.stalled_transfer_timeout_seconds
            )

            now = time.monotonic()
            if bytes_transferred != last_bytes or state != last_state:
                last_bytes, last_state, last_change = bytes_transferred, state, now
            elif now - last_change > timeout:
                logger.warning(
                    "Transfer %s stalled in state '%s' for %.0fs with no progress — aborting",
                    transfer_id, state, now - last_change,
                )
                await self._cancel_transfer(session, username, transfer_id)
                self.reasons[key] = "no answer in their queue" if "queued" in state_lower else "stalled"
                return False, 0.0

            # Faster while it sends: the speed for listening as it comes.
            await asyncio.sleep(1 if "inprogress" in state_lower.replace(" ", "") else 2)

    @staticmethod
    async def _cancel_transfer(session: aiohttp.ClientSession, username: str, transfer_id: str) -> None:
        """Best-effort: tell slskd to abort a transfer. Errors are swallowed since
        the caller is giving up on this transfer regardless."""
        try:
            async with session.delete(
                config.slskd.endpoint(f"/transfers/downloads/{username}/{transfer_id}"),
                params={"remove": "false"},
            ) as resp:
                if not resp.ok:
                    logger.warning(
                        "Failed to cancel slskd transfer %s/%s: HTTP %s",
                        username, transfer_id, resp.status,
                    )
        except aiohttp.ClientError as exc:
            logger.warning("Failed to cancel slskd transfer %s/%s: %s", username, transfer_id, exc)

    async def cancel_active(self, download_id: int) -> None:
        """Cancel a transfer currently in-flight for this download_id, if any."""
        entry = self._active.get(download_id)
        if not entry:
            return
        username, transfer_id = entry
        await self._cancel_transfer(self._get_session(), username, transfer_id)

    @staticmethod
    def _find_on_disk(filename: str) -> Path | None:
        """Search the slskd download volume for a completed file by name.

        Uses os.walk instead of rglob so a single PermissionError or Unicode
        decode error in one directory doesn't abort the entire scan.
        Also tries NFC/NFD normalisation for filesystems that mismatch the
        encoding used by the Soulseek client.
        """
        import os
        import unicodedata

        base = config.download_dir
        # Build a set of name variants to match against (NFC, NFD)
        name_variants: set[str] = {filename}
        for form in ("NFC", "NFD"):
            name_variants.add(unicodedata.normalize(form, filename))

        # Grail's own staging folders (download_dir/<source>) are not
        # slskd's; and of several files with this name (another album's
        # "01 - Intro.flac") the one just written is the newest.
        staging = {str(base / "soulseek"), str(base / "youtube")}
        found: list[tuple[float, Path]] = []
        try:
            for dirpath, dirs, files in os.walk(str(base)):
                dirs[:] = [d for d in dirs if os.path.join(dirpath, d) not in staging]
                for name in files:
                    if name in name_variants:
                        p = Path(dirpath) / name
                        try:
                            found.append((p.stat().st_mtime, p))
                        except OSError:
                            pass
        except Exception as exc:
            logger.error("Error scanning download dir %s: %s", base, exc)
        return max(found)[1] if found else None

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
