"""Decide whether found lyrics fit *our* file, and how to correct them.

Synced lyrics are written against one specific release. Ours may differ: a
remaster with longer silence, a radio edit, an extra hidden track. Showing a highlight that runs seconds ahead or behind is worse than
showing no highlight, so every candidate is graded:

    exact     reference duration within ±2.5 s of ours → play as written
    approx    a few seconds off, or no reference duration at all; shown
              synced, but the UI offers the ± nudge prominently
    plain     not synced, or too far off to trust → text without highlight
"""
from __future__ import annotations

from dataclasses import dataclass

from lyrics.lrc import Lyrics

EXACT_TOLERANCE_S = 2.5
APPROX_TOLERANCE_S = 8.0

RANK = {"exact": 4, "adjusted": 3, "approx": 2, "plain": 1, "none": 0}


@dataclass
class Fit:
    status: str           # exact | adjusted | approx | plain
    offset_ms: int = 0
    scale: float = 1.0
    delta_s: float | None = None   # local − reference, for diagnostics

    @property
    def rank(self) -> int:
        return RANK[self.status]


def fit(lyr: Lyrics, ref_duration: float | None, local_duration: float | None) -> Fit:
    if not lyr.has_text:
        return Fit("none")
    if not lyr.synced:
        return Fit("plain")

    ref = ref_duration or lyr.length
    local = local_duration or 0.0
    if not local:
        return Fit("approx")

    if ref:
        delta = local - ref
        # No automatic stretching: a few seconds' difference is nearly always
        # a longer intro/outro or fade, not a speed change, and scaling the
        # whole timeline for it would desync every line instead of none.
        if abs(delta) <= EXACT_TOLERANCE_S:
            status, scale = "exact", 1.0
        elif abs(delta) <= APPROX_TOLERANCE_S:
            status, scale = "approx", 1.0
        else:
            return Fit("plain", delta_s=delta)
        # Lines past the end of our file mean the timing belongs elsewhere.
        if lyr.last_t * scale > local + 1:
            return Fit("plain", delta_s=delta)
        return Fit(status, scale=scale, delta_s=delta)

    # No reference duration: all we can check is that the lyrics fit inside.
    if lyr.last_t > local + 1:
        return Fit("plain")
    return Fit("approx")


def apply(lines: list[dict], f: Fit) -> list[dict]:
    """Timestamps corrected for our file (scale, then offset)."""
    if f.scale == 1.0 and not f.offset_ms:
        return lines
    off = f.offset_ms / 1000
    out = []
    for e in lines:
        n = {**e, "t": round(e["t"] * f.scale + off, 3)}
        if e.get("words"):
            n["words"] = [{**w, "t": round(w["t"] * f.scale + off, 3)} for w in e["words"]]
        out.append(n)
    return out
