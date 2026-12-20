from __future__ import annotations

from dataclasses import dataclass, field, asdict

from config import config

_AVAILABILITY_RANK = {"available": 0, "queued": 1, "away": 2, "unknown": 3, "offline": 4}


@dataclass
class SearchFilters:
    min_quality: int = 1
    flac_only: bool = False
    sources: list[str] = field(default_factory=lambda: ["soulseek", "bandcamp", "youtube"])
    year_from: int | None = None
    year_to: int | None = None
    genre: str | None = None
    duration_type: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchResult:
    source: str
    source_id: str
    title: str
    artist: str = ""
    album: str = ""
    year: int | None = None
    label: str | None = None
    genre: str | None = None
    duration_seconds: int | None = None
    format: str = ""
    bitrate_kbps: int | None = None
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    file_size_bytes: int | None = None
    download_url: str = ""
    quality_rating: int = 0
    is_transcoded: bool = False
    mb_enriched: bool = False
    cover_url: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def sort_key(self) -> tuple[int, int, int, int]:
        priority_map = {s: i for i, s in enumerate(config.search.source_priority)}
        # Live peer reachability (Soulseek only — see search/soulseek.py's
        # _lookup_availability) as a secondary key within the same source's
        # results, so an available peer outranks a queued/offline one before
        # quality is considered. Sources without this info (or non-Soulseek
        # results) sort as "unknown" — neither penalized nor favored.
        avail_rank = _AVAILABILITY_RANK.get(self.extra.get("availability"), 3)
        # `rank` (extra) orders results of equal quality — YouTube uses it to put
        # official studio tracks ahead of lyric videos, live cuts and re-uploads.
        return (priority_map.get(self.source, 99), avail_rank, -self.quality_rating,
                -int(self.extra.get("rank", 0)))

    def to_dict(self) -> dict:
        d = asdict(self)
        d["file_size_mb"] = round(self.file_size_bytes / 1_048_576, 2) if self.file_size_bytes else None
        # Flatten availability/queue_length up to the top level — same shape
        # the album-peer search already returns, so the frontend's single
        # _availabilityBadgeHtml() works for both without a nested lookup.
        if "availability" in self.extra:
            d["availability"] = self.extra["availability"]
            d["queue_length"] = self.extra.get("queue_length")
        return d


def rate_quality(
    fmt: str,
    bitrate_kbps: int | None,
    sample_rate_hz: int | None,
    bit_depth: int | None,
) -> int:
    fmt_upper = (fmt or "").upper()
    q = config.quality

    if "FLAC" in fmt_upper or fmt_upper in ("ALAC", "APE", "WAV", "AIFF"):
        if (
            sample_rate_hz and bit_depth
            and sample_rate_hz >= q.hires_min_sample_rate
            and bit_depth >= q.hires_min_bit_depth
        ):
            return 5
        return 4

    if fmt_upper == "MP3" or "MP3" in fmt_upper:
        if bitrate_kbps is None:
            return 1
        if bitrate_kbps >= 320:
            return 3
        if bitrate_kbps >= q.mp3_good_min_kbps:
            return 2
        return 1

    if bitrate_kbps and bitrate_kbps >= 256:
        return 2
    return 1


def quality_label(
    fmt: str | None,
    bitrate_kbps: int | None,
    sample_rate_hz: int | None,
    bit_depth: int | None,
) -> str:
    """Human-readable quality string ("FLAC 24bit/96kHz", "MP3 320kbps") —
    search happens server-side, so results should already carry a
    display-ready label instead of the frontend re-deriving it from raw
    fields (was duplicated in app.js's qualityLabel(), kept here now)."""
    if not fmt:
        return ""
    fmt_upper = fmt.upper()
    if fmt_upper == "FLAC":
        if sample_rate_hz and sample_rate_hz >= 96000:
            return f"FLAC {bit_depth or 24}bit/{round(sample_rate_hz / 1000)}kHz"
        return "FLAC 16bit/44.1kHz"
    if fmt_upper == "MP3":
        return f"MP3 {bitrate_kbps}kbps" if bitrate_kbps else "MP3"
    return f"{fmt_upper} {bitrate_kbps}kbps" if bitrate_kbps else fmt_upper


def format_size_mb(size_bytes: int | None) -> str:
    """"32.4 MB" — same rounding/format the frontend used to compute itself."""
    if not size_bytes:
        return ""
    return f"{size_bytes / 1_048_576:.1f} MB"
