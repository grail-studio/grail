"""What the words of a song are about, from its lyrics.

A small multilingual text model (multilingual-E5-small, quantized: 112 MB on
disk, about 300 MB in memory while it works, nothing while idle) turns each
track's lyrics into a vector of meaning, in any language the library sings
in. From it:

  vec     the lyrics' meaning (384 numbers, float16), kept for learning
          later (what someone likes to hear about, songs about the same).
  themes  how near the words are to each of THEMES ("love", "war"…); the
          track's themes are the ones it is nearest to compared with the
          rest of the library (listens.refresh_facts), so they read as
          "this song is more about X than most".

Runs in the background like the sound analysis (sound.py): newest tracks
first, one heavy job at a time (metadata/heavy.py), the model let go when
there is nothing left to read. About 0.4 s a song on a Raspberry Pi 5.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

import performance
from metadata.heavy import HEAVY

logger = logging.getLogger(__name__)

_DIR = Path(os.environ.get("LYRICS_MODELS_DIR", "/data/models/lyrics"))
_FILES = {
    "e5-small-q.onnx": "https://huggingface.co/Xenova/multilingual-e5-small/resolve/main/onnx/model_quantized.onnx",
    "sentencepiece.bpe.model": "https://huggingface.co/intfloat/multilingual-e5-small/resolve/main/sentencepiece.bpe.model",
}
_IDLE_S = 300
_MAX_TOKENS = 512

# id -> what a song about it says (the model reads these as questions).
THEMES = {
    "love": "falling in love, romance",
    "heartbreak": "breakup, heartbreak, missing someone",
    "party": "party, dancing, having fun tonight",
    "sadness": "sadness, depression, pain, crying",
    "war": "war, fight, homeland, loss",
    "money": "money, fame, wealth, success, hustle",
    "road": "travel, road, leaving home",
    "nostalgia": "memories, childhood, the past",
    "loneliness": "loneliness, being alone",
    "freedom": "freedom, escape, rebellion",
    "faith": "god, faith, prayer, soul",
    "night": "night, city lights, streets",
    "self": "self doubt, identity, growing up",
    "death": "death, dying, grief",
    "desire": "desire, sex, body",
    "nature": "sea, sky, sun, nature",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS track_lyrics (
    beets_id INTEGER PRIMARY KEY,
    words_hash TEXT NOT NULL,
    vec BLOB,
    themes TEXT,        -- JSON {theme: nearness}, the raw ones (see module doc)
    analyzed_at REAL NOT NULL
)"""

_started = False
_wake = threading.Event()


def _fetch() -> None:
    _DIR.mkdir(parents=True, exist_ok=True)
    for name, url in _FILES.items():
        dest = _DIR / name
        if dest.exists() and dest.stat().st_size > 0:
            continue
        logger.info("Lyrics: fetching %s", name)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.rename(dest)


def clean(raw: str) -> str:
    """The words alone: no [00:12.34] times, no empty lines."""
    lines = (re.sub(r"\[\d+:\d+(?:[.:]\d+)?\]", "", ln).strip() for ln in (raw or "").splitlines())
    return " ".join(ln for ln in lines if ln)


class _Reader:
    def __init__(self):
        import onnxruntime as ort
        import sentencepiece as spm
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2     # the speaker and the downloads keep the rest
        opts.inter_op_num_threads = 1
        opts.enable_cpu_mem_arena = False
        self._model = ort.InferenceSession(str(_DIR / "e5-small-q.onnx"), opts)
        self._sp = spm.SentencePieceProcessor(model_file=str(_DIR / "sentencepiece.bpe.model"))
        self.themes = np.stack([self.embed("query: a song about " + q) for q in THEMES.values()])

    def embed(self, text: str) -> np.ndarray:
        # XLM-R ids as the model knows them: <s>=0 </s>=2 <unk>=3, pieces one up.
        ids = [0] + [p + 1 if p > 0 else 3 for p in self._sp.encode(text)][:_MAX_TOKENS - 2] + [2]
        ids = np.array([ids], np.int64)
        mask = np.ones_like(ids)
        out = self._model.run(None, {"input_ids": ids, "attention_mask": mask,
                                     "token_type_ids": np.zeros_like(ids)})[0][0]
        v = out.mean(0)
        return (v / (np.linalg.norm(v) or 1.0)).astype(np.float32)

    def read(self, words: str) -> tuple[np.ndarray, dict[str, float]]:
        v = self.embed("passage: " + words)
        near = self.themes @ v
        return v, {k: round(float(s), 4) for k, s in zip(THEMES, near)}


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_run, name="lyrics-sense", daemon=True).start()


def wake() -> None:
    _wake.set()


def _hash(words: str) -> str:
    import hashlib
    return hashlib.sha1(words.encode("utf-8")).hexdigest()[:16]


def _run() -> None:
    from database import get_conn
    try:
        os.nice(10)
    except OSError:
        pass
    with get_conn() as conn:
        conn.execute(_SCHEMA)
    reader = None
    while True:
        try:
            with get_conn() as conn:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='lyrics'").fetchone():
                    rows = {}
                else:
                    rows = {r["beets_id"]: clean(r["raw"]) for r in conn.execute(
                        "SELECT beets_id, raw FROM lyrics WHERE raw IS NOT NULL AND raw != ''")}
                done = {r["beets_id"]: r["words_hash"] for r in conn.execute(
                    "SELECT beets_id, words_hash FROM track_lyrics")}
                gone = [i for i in done if i not in rows]
                if gone:
                    conn.executemany("DELETE FROM track_lyrics WHERE beets_id=?", [(i,) for i in gone])
            todo = sorted((i for i, w in rows.items() if len(w) > 40 and done.get(i) != _hash(w)), reverse=True)
            if todo and not performance.hear_now():
                todo = []       # Settings → Server → Light: at night, with the sound
            if todo and reader is None:
                _fetch()
                with HEAVY:
                    reader = _Reader()
                logger.info("Lyrics: %d songs to read", len(todo))
            for n, tid in enumerate(todo, 1):
                words = rows[tid]
                try:
                    with HEAVY:
                        vec, themes = reader.read(words)
                except Exception as exc:
                    logger.warning("Lyrics: couldn't read track %d: %s", tid, exc)
                    vec, themes = None, None
                with get_conn() as conn:
                    conn.execute("INSERT OR REPLACE INTO track_lyrics VALUES (?,?,?,?,?)",
                                 (tid, _hash(words), vec.astype(np.float16).tobytes() if vec is not None else None,
                                  json.dumps(themes) if themes else None, time.time()))
                if n % 100 == 0:
                    logger.info("Lyrics: %d of %d read", n, len(todo))
            if todo:
                logger.info("Lyrics: library read (%d new)", len(todo))
            reader = None       # no memory held while idle
        except ModuleNotFoundError as exc:
            logger.warning("Lyrics: off, %s (rebuild the image)", exc)
            return
        except Exception:
            logger.warning("Lyrics: reading failed", exc_info=True)
        _wake.wait(_IDLE_S)
        _wake.clear()


def stamp() -> tuple:
    """Changes when something new was read (for listens.refresh_facts)."""
    from database import get_conn
    try:
        with get_conn() as conn:
            return tuple(conn.execute("SELECT COUNT(*), MAX(analyzed_at) FROM track_lyrics").fetchone())
    except Exception:
        return ()


_prof: tuple[tuple, dict] | None = None
_prof_lock = threading.Lock()


def profiles() -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """{track id: (words vector, themes)} for every song read. Like
    sound.profiles(): the vectors centred on the library's average lyrics and
    of unit length, so a dot product says how alike two songs' words are
    compared with the rest of this library (about -1..1); the themes are
    THEMES in standard scores against the library. Empty under 10 songs."""
    global _prof
    from database import get_conn
    try:
        with get_conn() as conn:
            key = tuple(conn.execute("SELECT COUNT(*), MAX(analyzed_at) FROM track_lyrics").fetchone())
            with _prof_lock:
                if _prof and _prof[0] == key:
                    return _prof[1]
            rows = conn.execute("SELECT beets_id, vec, themes FROM track_lyrics "
                                "WHERE vec IS NOT NULL AND themes IS NOT NULL").fetchall()
    except Exception:
        return {}
    out: dict = {}
    if len(rows) >= 10:
        m = np.stack([np.frombuffer(r["vec"], np.float16).astype(np.float32) for r in rows])
        m -= m.mean(0)
        m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-6)
        t = np.array([[json.loads(r["themes"]).get(k, 0.0) for k in THEMES] for r in rows], np.float32)
        t = (t - t.mean(0)) / (t.std(0) + 1e-6)
        out = {r["beets_id"]: (m[i], t[i]) for i, r in enumerate(rows)}
    with _prof_lock:
        _prof = (key, out)
    return out


def theme(z: np.ndarray, name: str) -> float:
    return float(z[list(THEMES).index(name)])


def track_themes(top: int = 2, lift: float = 0.8) -> dict[int, list[str]]:
    """{track id: its themes}: those it is nearest to compared with the rest
    of the library (at least `lift` standard deviations above the library's
    average for that theme), the nearest first, at most `top`."""
    from database import get_conn
    try:
        with get_conn() as conn:
            rows = [(r["beets_id"], json.loads(r["themes"])) for r in conn.execute(
                "SELECT beets_id, themes FROM track_lyrics WHERE themes IS NOT NULL")]
    except Exception:
        return {}
    if len(rows) < 10:
        return {}
    keys = list(THEMES)
    m = np.array([[t.get(k, 0.0) for k in keys] for _, t in rows], np.float32)
    z = (m - m.mean(0)) / (m.std(0) + 1e-6)
    out = {}
    for (tid, _), zs in zip(rows, z):
        best = [keys[j] for j in np.argsort(-zs)[:top] if zs[j] >= lift]
        if best:
            out[tid] = best
    return out
