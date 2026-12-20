"""LRC parsing.

Handles the variants found in the wild (Soulseek sidecars, LRCLIB, tags that
other taggers embed):

    [00:12.34]line            centiseconds
    [00:12.345]line           milliseconds
    [00:12:34]line            colon instead of dot
    [00:12]line               whole seconds
    [00:12.00][01:30.00]line  one line sung at several moments
    [00:12.00]<00:12.00>word <00:12.50>word   enhanced LRC, per-word timing
    [ar:..] [ti:..] [length: 3:45] [offset:+250]   header tags
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_TS = r"(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?"
_LINE_TS_RE = re.compile(r"\[" + _TS + r"\]")
_WORD_TS_RE = re.compile(r"<" + _TS + r">")
_TAG_RE = re.compile(r"^\[([a-zA-Z#]+)\s*:(.*)\]\s*$")


def _ts_to_s(m: re.Match) -> float:
    mins, secs, frac = m.group(1), m.group(2), m.group(3)
    t = int(mins) * 60 + int(secs)
    if frac:
        # "5" → .5, "34" → .34, "345" → .345
        t += int(frac) / (10 ** len(frac))
    return t


def _parse_length(v: str) -> float | None:
    v = v.strip()
    m = re.fullmatch(r"(\d+):(\d{1,2})(?:[.:](\d+))?", v)
    if m:
        t = int(m.group(1)) * 60 + int(m.group(2))
        if m.group(3):
            t += int(m.group(3)) / (10 ** len(m.group(3)))
        return float(t)
    try:
        return float(v)
    except ValueError:
        return None


@dataclass
class Lyrics:
    lines: list[dict] = field(default_factory=list)   # [{"t": sec, "text": str, "words"?: [{"t","w"}]}]
    synced: bool = False
    length: float | None = None    # from a [length:] tag, if the file had one
    plain: str = ""

    @property
    def last_t(self) -> float:
        return self.lines[-1]["t"] if self.synced and self.lines else 0.0

    @property
    def has_text(self) -> bool:
        return bool(self.plain.strip())


def parse(text: str) -> Lyrics:
    """Parse LRC or plain lyrics. Plain text (no timestamps) gives synced=False."""
    if not text:
        return Lyrics()
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")

    timed: list[dict] = []
    untimed: list[str] = []
    length: float | None = None
    offset_ms = 0

    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            untimed.append("")
            continue
        tag = _TAG_RE.match(line)
        if tag and not _LINE_TS_RE.match(line):
            key, val = tag.group(1).lower(), tag.group(2)
            if key == "length":
                length = _parse_length(val)
            elif key == "offset":
                try:
                    offset_ms = int(val.strip().replace("+", ""))
                except ValueError:
                    pass
            continue

        stamps = []
        pos = 0
        while True:
            m = _LINE_TS_RE.match(line, pos)
            if not m:
                break
            stamps.append(_ts_to_s(m))
            pos = m.end()
        body = line[pos:].strip()

        if not stamps:
            untimed.append(line)
            continue

        words = None
        if _WORD_TS_RE.search(body):
            words = []
            parts = _WORD_TS_RE.split(body)
            # split() with 3 groups → [pre, m, s, f, word, m, s, f, word, ...]
            for i in range(1, len(parts), 4):
                t = int(parts[i]) * 60 + int(parts[i + 1])
                if parts[i + 2]:
                    t += int(parts[i + 2]) / (10 ** len(parts[i + 2]))
                w = parts[i + 3]
                if w.strip():
                    words.append({"t": float(t), "w": w})
            body = _WORD_TS_RE.sub("", body).strip()
            body = re.sub(r"\s{2,}", " ", body)

        for t in stamps:
            entry: dict = {"t": float(t), "text": body}
            if words and len(stamps) == 1:
                entry["words"] = words
            timed.append(entry)

    if timed:
        timed.sort(key=lambda e: e["t"])
        # [offset:+N] means "show lyrics N ms earlier"
        if offset_ms:
            for e in timed:
                e["t"] = max(0.0, e["t"] - offset_ms / 1000)
                for w in e.get("words") or []:
                    w["t"] = max(0.0, w["t"] - offset_ms / 1000)
        plain = "\n".join(e["text"] for e in timed)
        # A file of only empty timestamps is not lyrics.
        if not plain.strip():
            return Lyrics(length=length)
        return Lyrics(lines=timed, synced=True, length=length, plain=plain)

    plain = "\n".join(untimed).strip()
    plain = re.sub(r"\n{3,}", "\n\n", plain)
    return Lyrics(lines=[{"t": 0.0, "text": l} for l in plain.split("\n")] if plain else [],
                  synced=False, length=length, plain=plain)


def to_lrc(lines: list[dict]) -> str:
    """Serialise parsed lines back to plain line-level LRC."""
    out = []
    for e in lines:
        t = max(0.0, e["t"])
        m, s = divmod(t, 60)
        out.append(f"[{int(m):02d}:{s:05.2f}]{e['text']}")
    return "\n".join(out)
