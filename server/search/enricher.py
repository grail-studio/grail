from __future__ import annotations

import logging
from dataclasses import dataclass

from search.models import SearchResult
from search.musicbrainz import MBRecording, MBSearchClient, calculate_expected_sizes

logger = logging.getLogger(__name__)

_MIN_SCORE = 60  # minimum MB relevance score to use enrichment
_DURATION_TOLERANCE_S = 15


@dataclass
class EnrichedScore:
    total: float
    duration_pts: float
    size_pts: float
    transcode_pts: float
    filename_pts: float
    format_pts: float
    is_transcoded: bool
    confidence: str

    def to_dict(self) -> dict:
        return {
            "total": round(self.total),
            "duration_pts": round(self.duration_pts, 1),
            "size_pts": round(self.size_pts, 1),
            "transcode_pts": round(self.transcode_pts, 1),
            "filename_pts": round(self.filename_pts, 1),
            "format_pts": round(self.format_pts, 1),
            "is_transcoded": self.is_transcoded,
            "confidence": self.confidence,
        }


_W_DURATION  = 30
_W_SIZE      = 20
_W_TRANSCODE = 20
_W_FILENAME  = 15
_W_FORMAT    = 15
_FLAC_MIN_BITRATE = 400


class SearchEnricher:
    def __init__(self, mb: MBSearchClient) -> None:
        self._mb = mb

    # ── Public API ────────────────────────────────────────────────────────────

    async def find_reference(
        self, *, artist: str, title: str, album: str = ""
    ) -> MBRecording | None:
        """Fetch the best-matching MusicBrainz recording for a search query."""
        results = await self._mb.search_recordings(
            artist=artist, title=title, album=album, limit=5
        )
        for rec in results:
            if rec.score >= _MIN_SCORE:
                return rec
        return results[0] if results else None

    async def enrich_result(
        self,
        result: SearchResult,
        *,
        reference: MBRecording | None = None,
        artist: str = "",
        title: str = "",
    ) -> SearchResult:
        ref = reference
        if ref is None and (artist or title or result.artist or result.title):
            ref = await self.find_reference(
                artist=artist or result.artist,
                title=title or result.title,
                album=result.album,
            )

        if ref:
            if ref.cover_art_url and not result.cover_url:
                result.cover_url = ref.cover_art_url
            if ref.year and not result.year:
                result.year = ref.year
            if ref.label and not result.label:
                result.label = ref.label
            if ref.genre and (not result.genre) and ref.tags:
                result.genre = ref.tags[0] if ref.tags else None

        return result

    async def enrich_batch(
        self,
        results: list[SearchResult],
        *,
        reference: MBRecording | None = None,
        artist: str = "",
        title: str = "",
    ) -> list[SearchResult]:
        """Enrich all results — shared reference avoids duplicate MB calls."""
        ref = reference
        if ref is None and (artist or title):
            ref = await self.find_reference(artist=artist, title=title)

        enriched = []
        for r in results:
            enriched.append(await self.enrich_result(r, reference=ref, artist=artist, title=title))
        return enriched

    # ── Scoring ───────────────────────────────────────────────────────────────

    def score(
        self,
        result: SearchResult,
        *,
        reference: MBRecording | None = None,
        title: str = "",
        artist: str = "",
    ) -> EnrichedScore:
        expected_duration_s: int | None = None
        expected_sizes: dict = {}

        if reference:
            if reference.duration_ms:
                expected_duration_s = reference.duration_ms // 1000
                expected_sizes = calculate_expected_sizes(reference.duration_ms)

        dur_pts    = self._score_duration(result.duration_seconds, expected_duration_s)
        size_pts   = self._score_size(result, expected_sizes)
        trans_pts, is_trans = self._score_transcode(result)
        fname_pts  = self._score_filename(result.download_url, title or result.title, artist or result.artist)
        fmt_pts    = self._score_format(result.format)

        total = min(100.0, max(0.0, dur_pts + size_pts + trans_pts + fname_pts + fmt_pts))

        if total >= 85:
            confidence = "excellent"
        elif total >= 68:
            confidence = "good"
        elif total >= 45:
            confidence = "uncertain"
        else:
            confidence = "poor"

        return EnrichedScore(
            total=total,
            duration_pts=dur_pts,
            size_pts=size_pts,
            transcode_pts=trans_pts,
            filename_pts=fname_pts,
            format_pts=fmt_pts,
            is_transcoded=is_trans,
            confidence=confidence,
        )

    def _score_duration(self, actual_s: int | None, expected_s: int | None) -> float:
        if actual_s is None or expected_s is None or expected_s == 0:
            return _W_DURATION * 0.5
        diff = abs(actual_s - expected_s)
        if diff <= 2:
            return float(_W_DURATION)
        if diff <= 5:
            return _W_DURATION * 0.9
        if diff <= 15:
            return _W_DURATION * 0.5
        if diff <= 60:
            return _W_DURATION * 0.2
        return 0.0

    def _score_size(self, result: SearchResult, expected_sizes: dict) -> float:
        if not result.file_size_bytes or not result.duration_seconds:
            return _W_SIZE * 0.5

        fmt = (result.format or "").upper()
        size_mb = result.file_size_bytes / 1_048_576

        if expected_sizes:
            if "FLAC" in fmt or fmt in ("WAV", "ALAC", "AIFF", "APE"):
                expected_mb = expected_sizes.get("flac_cd")
            elif result.bitrate_kbps and result.bitrate_kbps >= 300:
                expected_mb = expected_sizes.get("mp3_320")
            elif result.bitrate_kbps and result.bitrate_kbps >= 240:
                expected_mb = expected_sizes.get("mp3_256")
            else:
                expected_mb = expected_sizes.get("mp3_128")
        elif result.bitrate_kbps:
            expected_mb = (result.bitrate_kbps * result.duration_seconds) / (8 * 1024)
        elif "FLAC" in fmt:
            expected_mb = result.duration_seconds / 60 * 6.0
        else:
            return _W_SIZE * 0.5

        if not expected_mb:
            return _W_SIZE * 0.5
        ratio = size_mb / expected_mb
        if 0.7 <= ratio <= 1.5:
            return float(_W_SIZE)
        if 0.5 <= ratio <= 2.0:
            return _W_SIZE * 0.6
        return _W_SIZE * 0.1

    def _score_transcode(self, result: SearchResult) -> tuple[float, bool]:
        if result.is_transcoded:
            return 0.0, True
        fmt = (result.format or "").upper()
        bitrate = result.bitrate_kbps
        is_transcoded = (
            ("FLAC" in fmt or fmt in ("WAV", "ALAC", "AIFF", "APE"))
            and bitrate is not None
            and bitrate < _FLAC_MIN_BITRATE
        )
        return (0.0 if is_transcoded else float(_W_TRANSCODE)), is_transcoded

    def _score_filename(self, download_url: str, title: str, artist: str) -> float:
        if not download_url or not title:
            return _W_FILENAME * 0.5
        filename = download_url.replace("\\", "/").rsplit("/", 1)[-1].lower()
        title_words = [w for w in title.lower().split() if len(w) > 2]
        if not title_words:
            return _W_FILENAME * 0.5
        hits = sum(1 for w in title_words if w in filename)
        artist_hit = any(w in filename for w in artist.lower().split() if len(w) > 2)
        score = (hits / len(title_words)) * (_W_FILENAME * 0.7)
        if artist_hit:
            score += _W_FILENAME * 0.3
        return min(score, float(_W_FILENAME))

    def _score_format(self, fmt: str) -> float:
        fmt_upper = (fmt or "").upper()
        if "FLAC" in fmt_upper or fmt_upper in ("ALAC", "APE", "WAV", "AIFF"):
            return float(_W_FORMAT)
        if "MP3" in fmt_upper:
            return _W_FORMAT * 0.8
        if fmt_upper in ("OGG", "AAC", "M4A", "OPUS"):
            return _W_FORMAT * 0.7
        if fmt_upper:
            return _W_FORMAT * 0.4
        return _W_FORMAT * 0.3
