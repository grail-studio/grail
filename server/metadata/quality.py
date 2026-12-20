"""Spectral quality analysis - detects likely "fake lossless" audio (a lossy
source transcoded into FLAC/etc) by looking for a hard high-frequency cutoff
in the average power spectrum, the classic signature of an MP3/AAC source
that was later converted to a lossless container.

Used by the download pipeline (`downloader/manager.py`) and the library
backfill (`backfill_library.py`).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal import welch

VERDICT_LABELS = {
    "OK full-range": "OK - full range",
    "BORDERLINE ~256-320kbps-ish": "BORDERLINE - consistent with a high-bitrate lossy source",
    "SUSPICIOUS likely transcode": "SUSPICIOUS - likely transcoded from a lossy source",
    "LOW-QUALITY hard cutoff": "LOW QUALITY - hard low-frequency cutoff, likely bad transcode",
}


def probe(path: Path | str) -> tuple[dict, float]:
    out = subprocess.run(
        [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    data = json.loads(out.stdout)
    stream = next(s for s in data["streams"] if s["codec_type"] == "audio")
    duration = float(data.get("format", {}).get("duration", 0) or 0)
    return stream, duration


def decode_mono(path: Path | str, sample_rate: int, duration: float,
                 max_seconds: float = 60, edge_skip: float = 0.15) -> np.ndarray:
    if duration > 0:
        start = duration * edge_skip
        length = min(max_seconds, max(1.0, duration - 2 * start))
    else:
        start, length = 0.0, max_seconds
    cmd = [
        "ffmpeg", "-v", "quiet", "-ss", f"{start:.2f}", "-t", f"{length:.2f}",
        "-i", str(path), "-ac", "1", "-ar", str(sample_rate), "-f", "f32le", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=True)
    return np.frombuffer(proc.stdout, dtype=np.float32)


def find_cutoff(freqs: np.ndarray, psd_db: np.ndarray,
                 ref_band: tuple[int, int] = (1000, 6000), drop_db: float = 35) -> tuple[float, float]:
    ref_mask = (freqs >= ref_band[0]) & (freqs <= ref_band[1])
    ref_level = float(np.median(psd_db[ref_mask])) if ref_mask.any() else float(np.max(psd_db))
    threshold = ref_level - drop_db
    for i in range(len(freqs) - 1, -1, -1):
        if psd_db[i] >= threshold:
            return float(freqs[i]), ref_level
    return 0.0, ref_level


def classify(cutoff_hz: float, nyquist: float) -> str:
    # For hi-res containers (96/192kHz) the nyquist is way above where real
    # program material ever has content, so judge against absolute frequency
    # thresholds (typical lossy-encoder cutoffs) rather than a ratio-to-nyquist.
    # Files whose content reaches the container's own nyquist are full-range
    # regardless of container rate (e.g. a genuine 44.1kHz CD rip).
    if nyquist <= 23000 and cutoff_hz >= nyquist * 0.97:
        return "OK full-range"
    if cutoff_hz >= 20500:
        return "OK full-range"
    if cutoff_hz >= 19000:
        return "BORDERLINE ~256-320kbps-ish"
    if cutoff_hz >= 15500:
        return "SUSPICIOUS likely transcode"
    return "LOW-QUALITY hard cutoff"


def analyze_quality(path: Path | str) -> dict[str, Any]:
    """Decode ~60s from the middle of the file and classify its real spectral quality."""
    stream, duration = probe(path)
    sample_rate = int(stream.get("sample_rate") or 44100)

    samples = decode_mono(path, sample_rate, duration)
    if samples.size < sample_rate:
        raise ValueError("decoded audio too short")

    nperseg = 8192 if samples.size >= 8192 else max(256, 1 << (samples.size.bit_length() - 1))
    freqs, psd = welch(samples, fs=sample_rate, nperseg=nperseg, noverlap=nperseg // 2)
    psd_db = 10 * np.log10(psd + 1e-12)

    nyquist = sample_rate / 2
    cutoff, _ref_level = find_cutoff(freqs, psd_db)
    verdict = classify(cutoff, nyquist)

    return {
        "verdict": verdict,
        "cutoff_hz": round(cutoff),
        "nyquist_hz": round(nyquist),
        "sample_rate": sample_rate,
    }


def quality_comment(result: dict[str, Any]) -> str:
    label = VERDICT_LABELS.get(result["verdict"], result["verdict"])
    return f"Quality check: {label} (spectral cutoff ~{result['cutoff_hz'] / 1000:.1f}kHz)"
