#!/usr/bin/env python3
"""Library backfill: re-resolves every track's canonical title, cover art,
quality verdict, and Soulseek peer tag through the exact same
`PostProcessor` the live download pipeline uses — no separate tag-resolution
logic here. Safe to re-run: a track AcoustID can't identify is left
untouched (its title/artist/album stay as-is), only its cover art (if still
missing) and quality verdict get (re)checked. A missing peer tag is
backfilled from `download_history` (exact path match, falling back to a
fuzzy title match within the same artist+album for files renamed by an
earlier retagging pass) when a confident match exists — otherwise left
blank rather than guessed.

By default, only applies title changes that are a plain formatting cleanup
(stripping a filename dump like "01 - Artist - Title", fixing punctuation).
A resolved title that introduces a recording-variant marker not present in
the old title (remix/instrumental/live/etc — i.e. the fingerprint disagrees
about *which take* this is, not just how it's written) is left untouched and
reported separately for manual review — pass --apply-variants to include
those too.

A file whose title was manually corrected after a bad AcoustID match (see
`beets_library.set_title_locked`) is skipped entirely for title/gap
resolution — confirmed AcoustID can reproducibly (not just occasionally)
mismatch specific recordings, so a plain re-run would otherwise silently
reintroduce the exact same wrong title every time.

Run inside the container:
    python backfill_library.py [--artist "Moderat"] [--album "III"] [--dry-run] [--apply-variants]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from beets_library import get_locked_paths
from config import config
from metadata.postprocess import PostProcessor

AUDIO_EXTS = {".flac", ".wav", ".m4a", ".mp3", ".ogg", ".opus", ".aiff", ".alac", ".ape"}

_VARIANT_MARKERS = (
    "instrumental", "remix", "live", "acoustic", "extended", "edit",
    "version", "mix", "demo", "rework", "vip", "unplugged", "session",
    "karaoke", "a cappella", "cover",
)


def _introduces_variant_marker(old_title: str, new_title: str) -> bool:
    """True if the canonical title implies a different recording (remix,
    instrumental, live, etc.) than the old title implied — changes which
    take is being labeled, not just how it's formatted, so it needs human
    review rather than a blind overwrite."""
    old_lower, new_lower = old_title.lower(), new_title.lower()
    return any(m in new_lower and m not in old_lower for m in _VARIANT_MARKERS)


def _read_current_tags(path: Path) -> dict:
    import mutagen
    f = mutagen.File(str(path), easy=True)
    tags = dict(f.tags or {}) if f else {}

    def _t(key: str) -> str:
        v = tags.get(key)
        return str(v[0]).strip() if v else ""

    try:
        track = int((_t("tracknumber") or "0").split("/")[0]) or None
    except ValueError:
        track = None
    try:
        year = int((_t("date") or "0")[:4]) or None
    except ValueError:
        year = None

    return {
        "title": _t("title") or path.stem,
        "artist": _t("albumartist") or _t("artist"),
        "album": _t("album"),
        "year": year,
        "track": track,
        "peer_username": _t("soulseek_peer"),
    }


# ── Peer-tag backfill ──────────────────────────────────────────────────────
#
# The soulseek_peer tag was added after most of the library was already
# downloaded, so those files have no peer recorded even though
# download_history always tracked it. download_history.local_path is the
# raw path at download time — confirmed only ~16% still match a current
# file (everything else has since been renamed/reorganized by earlier
# retagging passes), so path is tried first but a fuzzy fallback within the
# same (artist, album) is needed for real coverage.

def _load_peer_history() -> tuple[dict[str, str], dict[tuple[str, str], list[tuple[str, str]]]]:
    from database import get_conn
    by_path: dict[str, str] = {}
    by_artist_album: dict[tuple[str, str], list[tuple[str, str]]] = {}
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT artist, album, title, peer_username, local_path FROM download_history "
            "WHERE status='complete' AND peer_username IS NOT NULL AND peer_username != ''"
        ).fetchall()
    for r in rows:
        if r["local_path"]:
            by_path[r["local_path"]] = r["peer_username"]
        key = ((r["artist"] or "").lower().strip(), (r["album"] or "").lower().strip())
        by_artist_album.setdefault(key, []).append((r["title"] or "", r["peer_username"]))
    return by_path, by_artist_album


def _find_peer(
    path: Path, artist: str, album: str, title: str,
    by_path: dict[str, str], by_artist_album: dict[tuple[str, str], list[tuple[str, str]]],
) -> str | None:
    peer = by_path.get(str(path))
    if peer:
        return peer
    candidates = by_artist_album.get(((artist or "").lower().strip(), (album or "").lower().strip()))
    if not candidates:
        return None
    from rapidfuzz import fuzz
    best_score, best_peer = 0, None
    for hist_title, peer_username in candidates:
        score = fuzz.partial_ratio((hist_title or "").lower(), (title or "").lower())
        if score > best_score:
            best_score, best_peer = score, peer_username
    return best_peer if best_score >= 70 else None


async def main(artist_filter: str, album_filter: str, dry_run: bool, apply_variants: bool) -> None:
    music_dir = Path(config.music_library_dir)
    pp = PostProcessor()
    by_path, by_artist_album = _load_peer_history()
    locked_paths = get_locked_paths()

    files = [f for f in music_dir.rglob("*") if f.suffix.lower() in AUDIO_EXTS]
    if artist_filter:
        files = [f for f in files if artist_filter.lower() in str(f).lower()]
    if album_filter:
        files = [f for f in files if album_filter.lower() in str(f).lower()]

    prefix = "[dry-run] " if dry_run else ""
    print(f"{prefix}Processing {len(files)} file(s) under {music_dir}", file=sys.stderr)

    changed = unchanged = skipped_variant = failed = peer_backfilled = locked_skipped = vanished = 0
    total = len(files)
    for i, f in enumerate(sorted(files), 1):
        # Most files print nothing (already correct) — a AcoustID/MB call per
        # file means a full-library run can take many minutes; without this,
        # stdout looked silent/stuck (also just a buffering artifact when
        # piped — print() defaults to block-buffering off a TTY, so even the
        # rare change/skip lines didn't show up until the buffer filled).
        print(f"[{i}/{total}] {f.relative_to(music_dir)}", file=sys.stderr, flush=True)
        try:
            old_tags = _read_current_tags(f)
        except Exception as exc:
            # A file listed at scan time can be renamed/moved out from under
            # us by a concurrently-running live download's own post-process
            # step (found crashing the whole batch on a file that vanished
            # mid-run while an XXXTentacion album was still downloading).
            print(f"  SKIP (vanished mid-run) {f}: {exc}", file=sys.stderr)
            vanished += 1
            continue

        if not old_tags["peer_username"]:
            found_peer = _find_peer(f, old_tags["artist"], old_tags["album"], old_tags["title"], by_path, by_artist_album)
            if found_peer:
                print(f"  peer: {found_peer!r}  ({f.relative_to(music_dir)})")
                old_tags["peer_username"] = found_peer
                peer_backfilled += 1
                if not dry_run:
                    await pp.write_tags(f, {"soulseek_peer": found_peer})

        if str(f) in locked_paths:
            locked_skipped += 1
            unchanged += 1
            continue

        try:
            fields, release_mbid, release_group_mbid = await pp.resolve_fields(old_tags, f)
        except Exception as exc:
            print(f"ERROR {f}: {exc}", file=sys.stderr)
            failed += 1
            continue

        resolved_title = fields["title"]
        title_changed = resolved_title != old_tags["title"]
        variant_risk = title_changed and _introduces_variant_marker(old_tags["title"], resolved_title)

        if title_changed and variant_risk and not apply_variants:
            print(f"  SKIP (variant?) {old_tags['title']!r} -> {resolved_title!r}  ({f.relative_to(music_dir)})")
            skipped_variant += 1
            fields["title"] = old_tags["title"]  # don't commit the risky rename; still refresh cover/quality below
        elif title_changed:
            print(f"  {old_tags['title']!r} -> {resolved_title!r}  ({f.relative_to(music_dir)})")
            changed += 1
        else:
            unchanged += 1

        if dry_run:
            continue

        try:
            dest, _quality = await pp.apply_fields(f, fields, release_mbid, release_group_mbid)
        except Exception as exc:
            print(f"ERROR {f}: {exc}", file=sys.stderr)
            failed += 1
            continue
        if dest is None:
            failed += 1

    print(f"\n{prefix}Done: {changed} title(s) {'would be ' if dry_run else ''}fixed, "
          f"{peer_backfilled} peer tag(s) {'would be ' if dry_run else ''}backfilled, "
          f"{skipped_variant} skipped (variant mismatch, needs review), "
          f"{locked_skipped} skipped (title locked), "
          f"{unchanged} already correct/unidentifiable, {failed} failed, {vanished} vanished mid-run")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--artist", default="", help="only process files whose path contains this")
    ap.add_argument("--album", default="", help="only process files whose path contains this")
    ap.add_argument("--dry-run", action="store_true", help="preview title changes without writing anything")
    ap.add_argument("--apply-variants", action="store_true",
                     help="also apply title changes that introduce a remix/instrumental/live-style marker")
    args = ap.parse_args()
    asyncio.run(main(args.artist, args.album, args.dry_run, args.apply_variants))
