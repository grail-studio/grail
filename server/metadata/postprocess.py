"""Post-download tagging: canonical artist/album/title resolution, tag
writing, file placement, cover art, and library-DB registration — all in one
place. This is the single module that resolves and writes tags — the live
download pipeline (`downloader/manager.py`) and the one-off library backfill
(`backfill_library.py`) both call `tag_and_move()` here; neither has its own
copy of this logic.

Deliberately does NOT shell out to `beet import`/rely on beets' chroma
fingerprint auto-tagging (that ran through the `beet` CLI as an opaque
subprocess with no shared context between sibling tracks). Canonical
identity comes from exactly one MusicBrainz-backed source per track,
tried in order:

1. `fingerprint_identify()` — AcoustID/Chromaprint: one lookup that hashes
   the actual audio and matches it to a specific MusicBrainz *recording*,
   immune to wrong or missing file tags (and to release-title noise like
   "(Deluxe Edition)" that would break an exact-string search). A recording
   is often linked to several release-groups (the real album, plus
   compilations/soundtracks/DJ-mixes/live sets that happen to include the
   same recording) — `_pick_canonical_release_group` filters to a real
   studio album (type=Album, no secondary types, artist matches) rather
   than picking whichever happens to score highest in a blind text search.
2. Text-based MusicBrainz search (`search/musicbrainz.py`'s already-
   integrated `MBSearchClient`) — runs whenever the album is still missing
   after fingerprinting, whether fingerprinting failed outright or
   confidently identified the title but had no release-group linked to
   that specific recording match (AcoustID's release-group data for the
   same file has been observed to vary between calls). Only ever fills a
   missing album.
3. Release-tracklist lookup (`MBSearchClient.get_release_tracks`) — when
   fingerprinting can't identify the recording at all (not every track is
   in AcoustID's database; regional/independent releases especially),
   *and* the artist+album are already known (batch album downloads already
   carry these from the download itself) *and* a track position was parsed
   from the filename, look up the real MusicBrainz tracklist for that
   release and take the canonical title at that position. Still a genuine
   MusicBrainz source — never a string-trim of the raw filename.

Never trims/guesses at a bad tag or filename string to make a query work;
if neither source can identify a track, its existing data is left as-is.
Beets' SQLite DB (`beets_library.db`) is still used, just populated by
direct INSERT (`beets_library.add_file_to_db`) instead of through the beet
CLI.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time as _time
from pathlib import Path
from typing import Any

import acoustid
import aiohttp

from beets_library import (
    add_file_to_db,
    album_artist_in_library,
    get_item_id,
    remove_item_by_path,
    set_item_artist_credit,
    set_item_quality,
)
from config import config
from metadata.heavy import HEAVY
from metadata.quality import analyze_quality, quality_comment
from metadata import mb_pending
from search.musicbrainz import MBSearchClient, failed_since as mb_failed_since

# "soulseek_peer" isn't a tag EasyID3/EasyMP4 know about out of the box (FLAC's
# Vorbis comments accept any key natively) — register it once so the write
# actually lands instead of silently no-oping like the pre-registration
# `musicbrainz_releasegroupid` gap on EasyMP4.
from mutagen.easyid3 import EasyID3 as _EasyID3
from mutagen.easymp4 import EasyMP4Tags as _EasyMP4Tags

_EasyID3.RegisterTXXXKey("soulseek_peer", "SOULSEEK_PEER")
_EasyMP4Tags.RegisterFreeformKey("soulseek_peer", "SOULSEEK_PEER")

_FINGERPRINT_MIN_SCORE = 0.6
# Tight on purpose: unlike the ±15s tolerance used elsewhere in this codebase
# for cross-edition/master comparisons, this compares a candidate recording
# against the very file that produced the fingerprint — a genuine match's
# duration should be almost exactly equal. Without this, two different real
# songs by the same artist (e.g. "Stressed Out" vs "Heathens", both twenty
# one pilots) both satisfy the artist-name hint check below, so whichever
# AcoustID result cluster happened to score higher won regardless of which
# song it actually was.
_FINGERPRINT_DURATION_TOLERANCE_S = 5

logger = logging.getLogger(__name__)

_ILLEGAL_CHARS = re.compile(r'[/\\:*?"<>|]')
_DISC_LABEL_RE = re.compile(r"^(cd|dis[ck])\s*\d+$", re.IGNORECASE)
_LEADING_TRACK_NUM_RE = re.compile(r"^(\d+)")
_LEADING_TRACK_PREFIX_RE = re.compile(r"^\d+\s*[-.]\s*")


def _safe(name: str) -> str:
    return _ILLEGAL_CHARS.sub("_", name).strip(" .") or "Unknown"


def _consensus_title(title: str | None) -> str:
    """Normalize a recording title so trivially-different spellings of the
    same song collapse together for the agreement count in
    fingerprint_identify — curly vs straight apostrophes ("Beggin’" /
    "Begginʼ" / "Beggin") and edition suffixes ("(original version)",
    "(Uscar version)") all describe one song."""
    t = (title or "").lower()
    t = re.sub(r"\s*[(\[][^)\]]*[)\]]", " ", t)   # drop "(original version)" etc
    # Apostrophes go entirely, not just normalized: MusicBrainz carries both
    # "Beggin" and "Beggin’" as separate recordings of the same song, and they
    # must land in the same bucket to count as agreement.
    t = re.sub(r"['’ʼ`´]", "", t)
    t = re.sub(r"[^\w\s]", " ", t)
    return " ".join(t.split()).strip()


def _leading_track_number(path: Path) -> int | None:
    """Soulseek/YouTube filenames are almost always "01 - Title" / "01 Title" —
    a much more reliable track-position signal than fuzzy-matching a possibly
    garbled title string against the tracklist."""
    return _leading_disc_track(path)[1]


def _leading_disc_track(path: Path) -> tuple[int | None, int | None]:
    """(disc, track) from a leading number. CD rips often put the disc in
    front: "0101. Title" is disc 1 track 1, "203 - Title" disc 2 track 3.
    "1999 - Title" is a year, not a position."""
    m = _LEADING_TRACK_NUM_RE.match(path.stem)
    if not m:
        return None, None
    digits = m.group(1)
    n = int(digits)
    if len(digits) == 4:
        if 1900 <= n <= 2099:
            return None, None
        disc, track = divmod(n, 100)
        return (disc or None, track or None) if disc <= 20 else (None, None)
    if len(digits) == 3 and n >= 100:
        disc, track = divmod(n, 100)
        return (disc, track or None)
    if len(digits) > 4:
        return None, None
    return None, (n or None)


def _is_disc_label(album: str) -> bool:
    """Generic disc-set placeholders ("CD2", "Disc 1") aren't real album
    titles — callers should treat them as unknown so gap-filling resolves
    the actual release name instead of filing tracks under a folder
    literally named "CD2". Found via a real multi-disc download where the
    per-track album tag was left at this placeholder."""
    return bool(album) and bool(_DISC_LABEL_RE.match(album.strip()))


def _fingerprint_lookup_sync(path: Path, apikey: str) -> list[dict] | None:
    """Compute a Chromaprint fingerprint and look it up against AcoustID.
    Returns all sufficiently-confident result clusters (with recordings/
    releasegroups per the requested `meta`), or None if no confident match.
    A single audio fingerprint often maps to several near-duplicate result
    clusters (e.g. a remaster vs. the original master) — the caller picks
    among all of them by artist match, not just the top-scoring one, since
    the right recording isn't always in the single highest-scored cluster."""
    if not apikey:
        return None
    try:
        # fpcalc, a separate program, not the library inside Grail: a file
        # Chromaprint can't take (a 5.1 FLAC tripped an assertion) then
        # fails only that program instead of bringing the server down.
        duration, fp = acoustid.fingerprint_file(str(path), force_fpcalc=True)
        data = acoustid.lookup(apikey, fp, duration, meta=["recordings", "releasegroups"])
    except Exception as exc:
        logger.warning("AcoustID lookup failed for %s: %s", path.name, exc)
        return None
    if not isinstance(data, dict) or data.get("status") != "ok":
        return None
    results = [r for r in (data.get("results") or []) if r.get("score", 0) >= _FINGERPRINT_MIN_SCORE]
    return results or None


def _pick_canonical_release_group(recording: dict, track_artist: str) -> dict | None:
    """Among a recording's linked release-groups, prefer a real
    album/EP/single (no secondary types like Compilation/Soundtrack/Live/
    DJ-mix) credited to the track's own artist over compilations/samplers
    that happen to also contain this recording. Album > EP > Single, since
    a track legitimately released only as an EP/single should still get
    filed under its own real release rather than being left unresolved."""
    groups = recording.get("releasegroups") or []
    artist_lower = (track_artist or "").lower().strip()

    def artist_matches(rg: dict) -> bool:
        if not artist_lower:
            return True
        names = [(a.get("name") or "").lower() for a in (rg.get("artists") or [])]
        return any(artist_lower in n or n in artist_lower for n in names if n)

    primary_releases = [g for g in groups if g.get("type") in ("Album", "EP", "Single") and not g.get("secondarytypes")]
    by_artist = [g for g in primary_releases if artist_matches(g)]
    candidates = by_artist or primary_releases
    if not candidates:
        return None
    type_rank = {"Album": 0, "EP": 1, "Single": 2}
    candidates.sort(key=lambda g: type_rank.get(g.get("type"), 3))
    return candidates[0]


def _quality_in_turn(path: Path) -> dict:
    """The quality check, one at a time with the other heavy audio jobs
    (metadata/heavy.py)."""
    with HEAVY:
        return analyze_quality(path)


class PostProcessor:
    """Owns the entire post-download step for one file."""

    def __init__(self) -> None:
        self._mb = MBSearchClient()
        self._deezer = None     # made on first need (_deezer_stand_in)
        # (albumartist_lower, album_lower) -> (release_mbid, release_group_mbid).
        # Lives for this PostProcessor instance's whole lifetime (one whole
        # backfill run, or the live DownloadManager's entire process uptime)
        # so every track of the same album batch converges on ONE release
        # identity instead of each independently fingerprint-matching to a
        # possibly different edition/pressing — found scattering cover art
        # across a single album (Daft Punk "Random Access Memories": 3+
        # different covers among 13 tracks).
        self._release_cache: dict[tuple[str, str], tuple[str, str]] = {}
        # Secondary cache key: the file's actual containing folder (only
        # used for files already filed under config.music_library_dir, i.e.
        # a backfill run re-processing the real library — never for a fresh
        # download still sitting in the shared temp download dir, where
        # every in-flight album's files land in the SAME folder and this
        # would wrongly cross-pollinate unrelated albums). Exists because
        # the (albumartist, album) key alone can't self-heal a file whose
        # OWN already-written albumartist tag is itself corrupted (a prior
        # run's bug) — its containing folder is still reliably correct
        # regardless of what its tags currently say.
        self._release_cache_by_folder: dict[str, tuple[str, str]] = {}

    # ── Main entry point ─────────────────────────────────────────────────────

    async def tag_and_move(self, local_path: Path, item: dict) -> tuple[Path | None, dict | None]:
        started = _time.time()
        fields, release_mbid, release_group_mbid = await self.resolve_fields(item, local_path)
        mb_down = mb_failed_since(started)
        found = bool(release_mbid or release_group_mbid)
        if found and not mb_down:
            return await self.apply_fields(local_path, fields, release_mbid, release_group_mbid)
        # MusicBrainz didn't answer, or doesn't know the song (a small
        # artist, a YouTube-only single): the album, year, number and cover
        # come from Deezer. After an outage the track is checked again once
        # MusicBrainz is back (metadata/mb_pending.py).
        stand_in = await self._deezer_stand_in(fields)
        dest, quality = await self.apply_fields(local_path, fields, release_mbid, release_group_mbid)
        if dest:
            if stand_in and stand_in.get("cover_url") and not found:
                await self._embed_cover_from_url(dest, stand_in["cover_url"])
            if mb_down:
                mb_pending.mark(dest)
                logger.info("MusicBrainz down: %s tagged from Deezer for now", dest.name)
            elif stand_in:
                logger.info("Not in MusicBrainz: %s tagged from Deezer", dest.name)
        return dest, quality

    async def _deezer_stand_in(self, fields: dict[str, Any]) -> dict | None:
        """Fill the album, year, track and disc number MusicBrainz would
        have given, from Deezer. Only empty fields are filled."""
        if not (fields.get("artist") and fields.get("title")):
            return None
        try:
            if self._deezer is None:
                from search.deezer import DeezerClient
                self._deezer = DeezerClient()
            tags = await asyncio.wait_for(self._deezer.track_tags(fields["artist"], fields["title"]), 20)
        except Exception as exc:
            logger.info("Deezer stand-in tags for %s failed: %s", fields.get("title"), exc)
            return None
        if not tags:
            return None
        fields["album"] = fields.get("album") or tags["album"]
        fields["year"] = fields.get("year") or tags["year"]
        if tags["track"] and not fields.get("track"):
            fields["track"], fields["disc"] = tags["track"], tags["disc"] or fields.get("disc") or 1
        return tags

    async def _embed_cover_from_url(self, path: Path, url: str) -> bool:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.get(url) as resp:
                    if not resp.ok:
                        return False
                    data, mime = await resp.read(), resp.headers.get("Content-Type", "image/jpeg")
        except Exception as exc:
            logger.info("Stand-in cover for %s failed: %s", path.name, exc)
            return False
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._embed_cover_sync, path, data, mime)

    async def prefetch(self, item: dict) -> None:
        """While the file is still on its way: ask MusicBrainz what tagging
        will ask once it's here (the recording, the album's release). The
        answers are kept (mb_cache), so tagging after the download only has
        the fingerprint and the move left, not a queue of questions."""
        artist, title = (item.get("artist") or "").strip(), (item.get("title") or "").strip()
        album = "" if _is_disc_label(item.get("album") or "") else (item.get("album") or "").strip()
        try:
            if artist and title:
                await self.resolve_recording(artist, title)
            if artist and album:
                await self._mb.search_releases(artist=artist, title=album, limit=1)
        except Exception as exc:                     # only a head start: tagging asks again
            logger.debug("Prefetch for %s - %s: %s", artist, title, exc)

    async def resolve_fields(self, item: dict, local_path: Path) -> tuple[dict[str, Any], str, str]:
        """Phase 1: figure out the canonical tag values — the one AcoustID
        lookup happens here. Split out from `apply_fields` so a caller that
        needs to inspect the resolved title before committing to it (the
        library backfill's "only apply simple format changes" filter) can
        do so without re-triggering a second, redundant fingerprint call."""
        raw_album = item.get("album") or ""
        fields: dict[str, Any] = {
            "title": item.get("title") or local_path.stem,
            "artist": item.get("artist") or "",
            "albumartist": item.get("artist") or "",
            "artist_credit": [],
            # A disc-set placeholder ("CD2", "Disc 1") isn't a real album
            # title — treat it as unknown so resolution below fills in the
            # actual release name instead of filing tracks under a folder
            # literally named "CD2".
            "album": "" if _is_disc_label(raw_album) else raw_album,
            "year": item.get("year"),
            "track": item.get("track"),
            "disc": item.get("disc") or 1,
            "peer_username": item.get("peer_username") or "",
        }
        release_mbid, release_group_mbid = await self._resolve_gaps(fields, local_path)
        return fields, release_mbid, release_group_mbid

    async def apply_fields(
        self, local_path: Path, fields: dict[str, Any], release_mbid: str, release_group_mbid: str,
    ) -> tuple[Path | None, dict | None]:
        """Phase 2: write tags, move into the library layout, fetch cover
        art, and register in the DB — using already-resolved fields."""
        loop = asyncio.get_event_loop()
        try:
            quality = await loop.run_in_executor(None, _quality_in_turn, local_path)
        except Exception as exc:
            logger.warning("Quality analysis failed for %s: %s", local_path.name, exc)
            quality = None

        if fields.get("album"):
            home = album_artist_in_library(fields["album"], fields.get("albumartist") or "", fields["artist"])
            if home and home != fields.get("albumartist"):
                logger.info("%s joins %r as filed under %r (was %r)", local_path.name, fields["album"],
                            home, fields.get("albumartist"))
                fields["albumartist"] = home
        tags = {
            "title": fields["title"],
            "artist": fields["artist"],
            "albumartist": fields.get("albumartist") or fields["artist"],
            "album": fields["album"] or None,
            "date": fields["year"],
            "tracknumber": fields["track"],
            "discnumber": fields["disc"],
            "musicbrainz_albumid": release_mbid or None,
            "musicbrainz_releasegroupid": release_group_mbid or None,
            "soulseek_peer": fields.get("peer_username") or None,
        }
        if quality:
            tags["comment"] = quality_comment(quality)
        await self.write_tags(local_path, tags)

        dest = self._final_path(local_path, fields)
        moved_from = local_path.resolve()
        moved = moved_from != dest.resolve()
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if moved and dest.exists() and self._same_song(dest, local_path, fields):
                # The same song is already there (an album downloaded twice,
                # a peer folder holding "X.flac" and "X (1).flac", a retag
                # moving a track onto its earlier copy). Keep the better of
                # the two instead of filing a "(2)" copy beside it.
                if self._sound_rank(local_path) > self._sound_rank(dest):
                    logger.info("Same song already at %s - replacing it with the better copy", dest.name)
                    remove_item_by_path(dest.resolve())
                    dest.unlink()
                else:
                    logger.info("Same song already at %s - keeping it, dropping %s", dest.name, local_path.name)
                    local_path.unlink()
                    remove_item_by_path(moved_from)
                    return dest, None
            if moved and dest.exists():
                # dest already holds a DIFFERENT file (moved=True means our
                # source path isn't dest) — moving onto it would silently
                # destroy whatever's already there via shutil.move's
                # overwrite-on-replace behavior. Confirmed this actually
                # happening: two distinct tracks in the same album batch
                # each resolved (one via a genuine AcoustID mismatch) to the
                # same computed path, and the second file permanently wiped
                # the first ("R U Mine?" overwritten by "Snap Out of It"
                # once IT correctly resolved a few seconds later). Never
                # overwrite silently — write alongside instead.
                dest = self._disambiguate_path(dest)
                logger.warning("Destination collision for %s — writing to %s instead", local_path.name, dest.name)
            if moved:
                await loop.run_in_executor(None, self._move_sync, local_path, dest)
        except Exception:
            logger.warning("Move to library failed for %s", local_path.name, exc_info=True)
            return None, quality

        if release_mbid or release_group_mbid:
            try:
                await self.fetch_and_embed_cover(
                    dest, release_mbid=release_mbid, release_group_mbid=release_group_mbid
                )
            except Exception:
                logger.warning("Cover art fetch failed for %s", dest.name, exc_info=True)

        if moved:
            # Drop any stale row for the old path first — otherwise it lingers
            # forever pointing at a file that no longer exists there, showing
            # up as a duplicate alongside the new row for `dest`.
            remove_item_by_path(moved_from)
        add_file_to_db(dest)
        item_id = get_item_id(dest)
        if item_id is not None and quality:
            set_item_quality(item_id, quality["verdict"], quality["cutoff_hz"])
        if item_id is not None and fields.get("artist_credit"):
            set_item_artist_credit(item_id, fields["artist_credit"])
        return dest, quality

    @staticmethod
    def _move_sync(src: Path, dest: Path) -> None:
        import shutil
        shutil.move(str(src), str(dest))

    @staticmethod
    def _same_song(existing: Path, new: Path, fields: dict[str, Any]) -> bool:
        """True when `existing` holds the song `new` is being filed as: same
        title tag and lengths within 3 s. Two different songs that resolve to
        one path (a wrong AcoustID match) differ in title or length."""
        try:
            import mutagen
            old, cur = mutagen.File(existing, easy=True), mutagen.File(new, easy=True)
            if old is None or cur is None:
                return False
            fold = lambda t: re.sub(r"\W+", "", (t or "").casefold())
            title = fold((old.get("title") or [""])[0])
            if not title or title != fold(fields.get("title")):
                return False
            return abs(old.info.length - cur.info.length) <= 3
        except Exception:
            return False

    @staticmethod
    def _sound_rank(path: Path) -> tuple:
        """Which copy sounds better: lossless first, then bit depth, sample
        rate, bitrate."""
        try:
            import mutagen
            info = mutagen.File(path).info
        except Exception:
            return (0, 0, 0, 0)
        lossless = path.suffix.lower() in (".flac", ".wav", ".aiff", ".aif", ".alac")
        return (int(lossless), getattr(info, "bits_per_sample", 0) or 0,
                getattr(info, "sample_rate", 0) or 0, getattr(info, "bitrate", 0) or 0)

    @staticmethod
    def _disambiguate_path(dest: Path) -> Path:
        """First free "name (2).ext", "name (3).ext", ... sibling of dest —
        used only when dest is already occupied by a different file, so we
        never overwrite data we didn't just write ourselves."""
        stem, suffix = dest.stem, dest.suffix
        for i in range(2, 100):
            candidate = dest.with_name(f"{stem} ({i}){suffix}")
            if not candidate.exists():
                return candidate
        return dest.with_name(f"{stem} ({int(_time.time())}){suffix}")

    # ── Canonical-tag gap filling ────────────────────────────────────────────

    async def _resolve_gaps(self, fields: dict[str, Any], local_path: Path) -> tuple[str, str]:
        """Resolve the canonical track title and artist (and fill any missing
        album/year) from AcoustID — one fingerprint lookup identifies the
        actual audio content, immune to bad tags/filenames and to release
        titles carrying edition noise ("(Deluxe Edition)") that would break
        an exact-string MusicBrainz search. The result always replaces the
        incoming title and artist (Soulseek/YouTube titles are frequently raw
        filename dumps, and the artist is often only a filename-parsed guess —
        found a peer naming a file "Question Mark (2019) [FLAC] - Moonlight.flac",
        which our own "Artist - Title" filename-splitter misread as
        artist="Question Mark (2019) [FLAC]"; only a real MusicBrainz-backed
        source should be trusted for identity, never a split() on punctuation).
        Album is only filled in when missing, never overwritten, so sibling
        tracks from the same album batch keep the folder they were already
        assigned — that's specifically about the shared folder/grouping, which
        artist resolution doesn't affect. The resolved release identity
        (`release_mbid`/`release_group_mbid`) is cached per (albumartist,
        album) on this instance (`self._release_cache`) so every track of
        the same album converges on one release — and therefore one cover
        image — instead of each track's own fingerprint call potentially
        linking to a different edition/pressing. Returns `(release_mbid,
        release_group_mbid)` for cover art + MB id tags. Applies identically
        whether this came from a single-file or whole-album download — both
        funnel through here."""
        release_mbid = ""
        release_group_mbid = ""

        if not fields["track"]:
            fields["track"] = _leading_track_number(local_path)

        fp = await self.fingerprint_identify(
            local_path, artist_hint=fields["artist"], albumartist_hint=fields.get("albumartist", "")
        )
        if fp and fp.get("title"):
            fields["artist"] = fp["artist"] or fields["artist"]
            fields["albumartist"] = fp.get("albumartist") or fields["albumartist"] or fields["artist"]
            fields["artist_credit"] = fp.get("artist_credit") or fields["artist_credit"]
            fields["album"] = fields["album"] or fp["album"]
            fields["title"] = fp["title"]
            release_group_mbid = fp.get("release_group_mbid", "")
            # The position too comes from the release, not the file name
            # ("0101. Title" is a CD rip's disc 1 track 1, not track 101).
            if fields["album"]:
                place = await self._place_on_release(fields, fp.get("recording_mbid", ""), local_path)
                if place:
                    fields["disc"], fields["track"] = place
        elif fields["album"] and fields["artist"] and fields["track"]:
            # Not in AcoustID's database at all — but this is a batch album
            # download, so artist/album are already trusted and we have a
            # track position from the filename. Look up the release's real
            # tracklist and take the title at that position instead of
            # leaving the raw "01 - Title" filename dump as the tag.
            canonical_title = await self._title_from_release_tracks(
                fields["artist"], fields["album"], fields["track"], local_path
            )
            if canonical_title:
                fields["title"] = canonical_title

        # Fingerprinting can confidently identify the *recording* (title)
        # while AcoustID has no release-group linked to that specific match
        # — observed to vary between calls for the same file. A text search
        # is a separate, independent way to still resolve the album/cover,
        # so it isn't gated on whether fingerprinting succeeded at all.
        if not fields["album"] and fields["artist"] and fields["title"]:
            best = await self.resolve_recording(fields["artist"], fields["title"])
            if best:
                fields["album"] = fields["album"] or best.album
                fields["year"] = fields["year"] or best.year
                release_mbid = best.album_mbid

        # Once artist/album are both known, every sibling track of this same
        # album batch should converge on ONE release identity instead of
        # each independently re-resolving — see _release_cache in __init__.
        # Checked first via the file's own folder (immune to a poisoned
        # albumartist tag on THIS specific file — see _release_cache_by_folder),
        # then via the (albumartist, album) pair (works for fresh downloads,
        # which don't have a real per-album folder yet at this point).
        folder_key = None
        try:
            music_dir_resolved = Path(config.music_library_dir).resolve()
            if local_path.resolve().is_relative_to(music_dir_resolved):
                folder_key = str(local_path.resolve().parent)
        except OSError:
            folder_key = None

        batch_key = None
        if fields.get("albumartist") and fields.get("album"):
            batch_key = (fields["albumartist"].strip().lower(), fields["album"].strip().lower())

        if folder_key and folder_key in self._release_cache_by_folder:
            release_mbid, release_group_mbid = self._release_cache_by_folder[folder_key]
        elif batch_key and batch_key in self._release_cache:
            release_mbid, release_group_mbid = self._release_cache[batch_key]
        elif fields["album"] and fields["artist"]:
            if not (release_mbid or release_group_mbid) or not fields["year"]:
                try:
                    releases = await self._mb.search_releases(
                        artist=fields["artist"], title=fields["album"], limit=1
                    )
                except Exception:
                    releases = []
                if releases:
                    if not (release_mbid or release_group_mbid):
                        release_mbid = releases[0].mbid
                        release_group_mbid = releases[0].release_group_mbid
                    fields["year"] = fields["year"] or releases[0].year
            if release_mbid or release_group_mbid:
                if batch_key:
                    self._release_cache[batch_key] = (release_mbid, release_group_mbid)
                if folder_key:
                    self._release_cache_by_folder[folder_key] = (release_mbid, release_group_mbid)

        return release_mbid, release_group_mbid

    async def fingerprint_identify(
        self, path: Path, artist_hint: str = "", albumartist_hint: str = "",
    ) -> dict[str, Any] | None:
        """Identify a track from its actual audio content via AcoustID/
        Chromaprint — see module docstring for why this is preferred over
        text search. Returns {"title", "artist", "albumartist",
        "artist_credit", "album", "recording_mbid", "release_group_mbid"},
        or None with no confident match (not in AcoustID's database, no API
        key configured, etc)."""
        apikey = config.acoustid.api_key
        loop = asyncio.get_event_loop()
        results = await loop.run_in_executor(None, _fingerprint_lookup_sync, path, apikey)
        if not results:
            return None

        actual_duration = self._audio_duration_seconds(path)
        artist_lower = (artist_hint or "").lower().strip()

        # Collect every duration-plausible candidate first, then rank. A
        # recording whose known length disagrees with the actual audio isn't a
        # real match regardless of score/artist — crowd-sourced fingerprint
        # data does occasionally link one fingerprint to several distinct
        # recordings.
        candidates: list[tuple[float, dict, Any]] = []
        for result in results:
            score = result.get("score", 0)
            for rec in result.get("recordings") or []:
                rec_duration = rec.get("duration")
                if (
                    actual_duration is not None
                    and rec_duration
                    and abs(rec_duration - actual_duration) > _FINGERPRINT_DURATION_TOLERANCE_S
                ):
                    continue
                candidates.append((score, rec, rec_duration))
        if not candidates:
            return None

        # How many candidates independently agree on each title. AcoustID
        # returns ONE score per result, shared by every recording listed under
        # it, so score alone cannot discriminate within a result — ranking by
        # (artist_match, score) therefore kept whichever recording happened to
        # be listed first. Found live: Madcon's "Beggin'" came back as a single
        # 0.96 result holding 9 recordings — 8 of them "Beggin'" variants and
        # one crowd-sourced mislink to "Don't Worry", which was first in the
        # list and so became the stored title. Agreement across candidates,
        # then closeness to the real duration, break that tie on evidence
        # instead of list order.
        title_counts: dict[str, int] = {}
        for _score, rec, _dur in candidates:
            key_title = _consensus_title(rec.get("title"))
            if key_title:
                title_counts[key_title] = title_counts.get(key_title, 0) + 1

        best_recording = None
        best_key = None
        for score, rec, rec_duration in candidates:
            names = [(a.get("name") or "").lower() for a in (rec.get("artists") or [])]
            matches_hint = bool(artist_lower) and any(
                artist_lower in n or n in artist_lower for n in names if n
            )
            consensus = title_counts.get(_consensus_title(rec.get("title")), 0)
            if rec_duration and actual_duration is not None:
                duration_penalty = abs(rec_duration - actual_duration)
            else:
                duration_penalty = float(_FINGERPRINT_DURATION_TOLERANCE_S)
            # Score is rounded so that AcoustID's own noise between near-equal
            # results doesn't outrank a clear title consensus.
            key = (matches_hint, round(score, 2), consensus, -duration_penalty)
            if best_key is None or key > best_key:
                best_key, best_recording = key, rec
        if best_recording is None:
            return None

        recording = best_recording
        artists = recording.get("artists") or []
        artist_name = "".join(
            (a.get("name") or "") + (a.get("joinphrase") or "") for a in artists
        ) or artist_hint
        rg = _pick_canonical_release_group(recording, artist_name)
        # The recording's own artist-credit (artist_name, above) legitimately
        # varies per track — it includes featuring credits ("XXXTENTACION
        # feat. PnB Rock") for the specific song. albumartist must stay one
        # stable value across every track of the release, or the library UI
        # fragments a single album into one card per distinct feature credit
        # (found: XXXTENTACION's "?" splitting into 6 "albums"). MusicBrainz
        # already carries a separate, feature-free artist-credit at the
        # release-group level — use that instead of reusing the per-track one.
        rg_artists = (rg.get("artists") if rg else None) or []
        # When this specific recording's fingerprint match has no
        # release-group linked at all (common for a single/radio-edit whose
        # audio matches a promo release rather than the album — found on
        # Daft Punk's "Instant Crush (radio edit)") there's no feature-free
        # release-group credit available. Falling back to the per-track
        # artist_name here would silently reintroduce the exact "feat. X"
        # leaking into albumartist that this field exists to prevent —
        # prefer the caller's already-established albumartist_hint instead
        # (e.g. from a sibling track earlier in the same album batch).
        albumartist_name = (
            "".join((a.get("name") or "") + (a.get("joinphrase") or "") for a in rg_artists)
            or albumartist_hint
            or artist_name
        )
        # Real per-collaborator credit (name + MBID each), straight from
        # MusicBrainz via AcoustID — not a guess from splitting artist_name
        # on punctuation. Only worth carrying when there's more than one
        # name; a solo artist gains nothing from a one-element list.
        artist_credit = (
            [{"name": a.get("name") or "", "mbid": a.get("id") or ""} for a in artists]
            if len(artists) > 1 else []
        )
        return {
            "title": recording.get("title") or "",
            "artist": artist_name,
            "albumartist": albumartist_name,
            "artist_credit": artist_credit,
            "album": rg.get("title") if rg else "",
            "recording_mbid": recording.get("id", ""),
            "release_group_mbid": rg.get("id") if rg else "",
        }

    async def _title_from_release_tracks(
        self, artist: str, album: str, track: Any, local_path: Path,
    ) -> str | None:
        """Canonical title for one track position on a known MusicBrainz
        release — the fallback used when AcoustID has no fingerprint match
        for the file at all but the album context is already trusted.

        Cross-checks against the file's own audio duration before trusting a
        position match: found a file whose tracknumber tag (5) didn't
        actually correspond to that position on the specific release looked
        up (an 86s interlude), while the file itself was a genuine ~192s
        track — the tag's position isn't guaranteed to match the exact
        edition/tracklist being queried, so position alone isn't reliable
        without corroboration the way it first looked like it would be."""
        try:
            position = int(track)
        except (TypeError, ValueError):
            return None
        try:
            tracks = await self._mb.get_release_tracks(artist=artist, album=album)
        except Exception:
            return None
        for t in tracks:
            if t.get("position") != position:
                continue
            expected_ms = t.get("duration_ms")
            if expected_ms:
                actual_s = self._audio_duration_seconds(local_path)
                if actual_s is not None and abs(expected_ms / 1000 - actual_s) > 15:
                    return None
            return t.get("title") or None
        return None

    async def _place_on_release(
        self, fields: dict[str, Any], recording_mbid: str, local_path: Path,
    ) -> tuple[int, int] | None:
        """(disc, track) of this recording on the album's MusicBrainz
        release: by the fingerprinted recording, else by the same title at a
        length within 15 s. None when the release doesn't settle it."""
        artist = fields.get("albumartist") or fields.get("artist") or ""
        try:
            tracks = await self._mb.get_release_tracks(artist=artist, album=fields["album"])
        except Exception:
            return None
        if not tracks:
            return None
        hits = [t for t in tracks if recording_mbid and t.get("recording_mbid") == recording_mbid]
        if not hits:
            def norm(s: str) -> str:
                return re.sub(r"\W+", " ", re.sub(r"[\[(][^\])]*[\])]", " ", s or "")).strip().casefold()
            want = norm(fields.get("title") or "")
            actual = self._audio_duration_seconds(local_path)
            hits = [t for t in tracks if want and norm(t.get("title", "")) == want
                    and (actual is None or not t.get("duration_ms") or abs(t["duration_ms"] / 1000 - actual) <= 15)]
        if len(hits) != 1 or not hits[0].get("position"):
            return None
        return int(hits[0].get("disc") or 1), int(hits[0]["position"])

    @staticmethod
    def _audio_duration_seconds(path: Path) -> float | None:
        try:
            from mutagen import File as MF  # type: ignore
            f = MF(str(path))
            return f.info.length if f and f.info else None
        except Exception:
            return None

    async def resolve_recording(self, artist: str, title: str):
        """Best-guess MusicBrainz recording for an artist+title — text-search
        fallback used by `_resolve_gaps` when fingerprinting can't identify
        the file at all."""
        try:
            results = await self._mb.search_recordings(artist=artist, title=title, limit=5)
        except Exception:
            return None
        if not results:
            return None
        return max(results, key=lambda r: r.score)

    # ── Final library path (mirrors beets_config.yaml's paths.default/singleton) ──

    def _final_path(self, local_path: Path, fields: dict[str, Any]) -> Path:
        music_dir = Path(config.music_library_dir)
        suffix = local_path.suffix
        # Filed under the stable albumartist, not the per-track artist credit
        # — a featured track ("XXXTENTACION feat. PnB Rock") must land in the
        # same album folder as its non-featured siblings, not scatter into
        # its own separate artist folder.
        artist = _safe(fields.get("albumartist") or fields["artist"] or "Unknown Artist")
        title = _safe(fields["title"] or local_path.stem)
        if fields["album"]:
            album = _safe(fields["album"])
            year = fields["year"] or "0000"
            track = int(fields["track"]) if fields["track"] else 0
            # If canonical resolution was skipped/unavailable, `title` can
            # still be a raw "01 - Title" filename dump — strip a leading
            # track-number prefix so it isn't duplicated by the `track:02d`
            # already being added here (found producing "01 - 01 - Title").
            filename_title = _LEADING_TRACK_PREFIX_RE.sub("", title) or title
            return music_dir / artist / f"{year} - {album}" / f"{track:02d} - {filename_title}{suffix}"
        return music_dir / artist / f"{artist} - {title}{suffix}"

    # ── Tag writing ──────────────────────────────────────────────────────────

    async def write_tags(self, file_path: Path, tags: dict[str, Any]) -> bool:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._write_tags_sync, file_path, tags)

    @staticmethod
    def _write_tags_sync(file_path: Path, tags: dict[str, Any]) -> bool:
        try:
            from mutagen import File as MF  # type: ignore
            f = MF(str(file_path), easy=True)
            if f is None:
                return False
            # Per-key, not one big try/except around the whole loop: some
            # easy-tag key sets are fixed per format (EasyMP4/EasyID3 only
            # recognize a specific list; FLAC/Vorbis comments accept
            # anything). A format rejecting one key (found in practice:
            # EasyMP4 doesn't know "musicbrainz_releasegroupid") must not
            # abort every other field for that file.
            for k, v in tags.items():
                if v is None:
                    continue
                try:
                    f[k] = str(v)
                except Exception as exc:
                    logger.debug("write_tags: %s doesn't support %r on %s: %s", file_path.suffix, k, file_path.name, exc)
            f.save()
            return True
        except Exception as exc:
            logger.warning("write_tags failed for %s: %s", file_path.name, exc)
            return False

    # ── Cover art ──────────────────────────────────────────────────────────────

    async def fetch_and_embed_cover(
        self, file_path: Path, release_mbid: str = "", release_group_mbid: str = ""
    ) -> bool:
        """A caller-supplied release/release-group id means this call site
        just canonically identified the release (fingerprint or MB search) —
        that art always replaces whatever's embedded, since a Soulseek/
        YouTube download's bundled cover is untrusted the same way its raw
        title/artist tags are (wrong edition, a screenshot, low-res, etc).
        Only skip fetching when there's no fresh id at all and we're merely
        re-checking a file's own previously-resolved ids with nothing new to
        offer over what's already embedded."""
        if not release_mbid and not release_group_mbid:
            release_mbid, release_group_mbid = self._read_mb_ids(file_path)
            if not release_mbid and not release_group_mbid:
                return False
            if self._has_embedded_art(file_path):
                return False
        image = await self._fetch_cover_bytes(release_mbid, release_group_mbid)
        if not image:
            return False
        data, mime = image
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._embed_cover_sync, file_path, data, mime)

    @staticmethod
    def _has_embedded_art(file_path: Path) -> bool:
        try:
            from mutagen import File as MF  # type: ignore
            f = MF(str(file_path))
            if f is None:
                return False
            if hasattr(f, "pictures"):  # FLAC
                return len(f.pictures) > 0
            tags = f.tags
            if tags is None:
                return False
            if hasattr(tags, "getall") and tags.getall("APIC"):  # ID3 (MP3)
                return True
            if "covr" in tags:  # MP4/M4A
                return True
        except Exception:
            pass
        return False

    @staticmethod
    def _read_mb_ids(file_path: Path) -> tuple[str | None, str | None]:
        """Read the MusicBrainz release/release-group ids from a file's own
        tags (used when no explicit id was resolved, e.g. re-tagging an
        already-imported file that already carries them)."""
        try:
            from mutagen import File as MF  # type: ignore
            f = MF(str(file_path))
            if f is None:
                return None, None
            tags = f.tags
            if tags is None:
                return None, None

            if hasattr(f, "pictures"):  # FLAC / Vorbis comments — plain lowercase keys
                def _v(key: str) -> str | None:
                    v = tags.get(key)
                    return str(v[0]).strip() if v else None
                return _v("musicbrainz_albumid"), _v("musicbrainz_releasegroupid")

            if hasattr(tags, "getall"):  # ID3 (MP3) — TXXX user text frames
                def _txxx(desc: str) -> str | None:
                    frames = tags.getall(f"TXXX:{desc}")
                    return str(frames[0].text[0]).strip() if frames and frames[0].text else None
                return _txxx("MusicBrainz Album Id"), _txxx("MusicBrainz Release Group Id")

            def _mp4(desc: str) -> str | None:  # MP4/M4A — freeform atoms
                v = tags.get(f"----:com.apple.iTunes:{desc}")
                return v[0].decode("utf-8", "ignore").strip() if v else None
            return _mp4("MusicBrainz Album Id"), _mp4("MusicBrainz Release Group Id")
        except Exception:
            return None, None

    @staticmethod
    async def _fetch_cover_bytes(
        mb_release_id: str | None, mb_release_group_id: str | None
    ) -> tuple[bytes, str] | None:
        headers = {"User-Agent": "groove-music-manager/1.0"}
        async with aiohttp.ClientSession(headers=headers) as session:
            for kind, mbid in (("release", mb_release_id), ("release-group", mb_release_group_id)):
                if not mbid:
                    continue
                try:
                    async with session.get(
                        f"https://coverartarchive.org/{kind}/{mbid}",
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        if resp.status != 200:
                            continue
                        data = await resp.json()
                except Exception:
                    continue

                front = next((img for img in data.get("images", []) if img.get("front")), None)
                if not front:
                    continue
                url = (front.get("thumbnails") or {}).get("1200") or front.get("image")
                if not url:
                    continue

                try:
                    async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as img_resp:
                        if not img_resp.ok:
                            continue
                        body = await img_resp.read()
                        mime = img_resp.headers.get("Content-Type", "image/jpeg")
                        return body, mime
                except Exception:
                    continue
        return None

    @staticmethod
    def _embed_cover_sync(file_path: Path, data: bytes, mime: str) -> bool:
        try:
            suffix = file_path.suffix.lower()
            if suffix == ".flac":
                from mutagen.flac import FLAC, Picture  # type: ignore
                f = FLAC(str(file_path))
                pic = Picture()
                pic.data = data
                pic.type = 3  # front cover
                pic.mime = mime
                f.clear_pictures()
                f.add_picture(pic)
                f.save()
            elif suffix == ".mp3":
                from mutagen.id3 import ID3, APIC, ID3NoHeaderError  # type: ignore
                try:
                    tags = ID3(str(file_path))
                except ID3NoHeaderError:
                    tags = ID3()
                tags.delall("APIC")
                tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=data))
                tags.save(str(file_path))
            elif suffix in (".m4a", ".mp4"):
                from mutagen.mp4 import MP4, MP4Cover  # type: ignore
                f = MP4(str(file_path))
                fmt = MP4Cover.FORMAT_PNG if "png" in mime else MP4Cover.FORMAT_JPEG
                f["covr"] = [MP4Cover(data, imageformat=fmt)]
                f.save()
            else:
                return False
            return True
        except Exception as exc:
            logger.warning("Embed cover failed for %s: %s", file_path.name, exc)
            return False
