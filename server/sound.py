"""What a track sounds like, heard from its audio.

Each track in the library is listened to once, in the background: three
30-second pieces go through Essentia's Discogs-EffNet (an open model trained on
millions of records), which gives

  - a sound vector (1280 numbers): tracks whose vectors point the same way
    sound alike, whatever their tags say;
  - mood scores 0..1: aggressive, happy, sad, relaxed, party, danceable;
  - valence and arousal (how bright, how charged; MusiCNN + DEAM, 1..9);
  - the three Discogs styles it hears ("Hip Hop---Gangsta").

"Similar tracks" and the radio go by these. A track not yet heard still gets
in by its artist and genres. New tracks are picked up within a minute of
landing in the library, by whatever way they came.

The models (about 21 MB) are fetched from essentia.upf.edu on first use into
/data/models. Their licence is CC BY-NC-SA 4.0: free, but not for commercial use.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np

import performance
from metadata.heavy import HEAVY

logger = logging.getLogger(__name__)

MOODS = ("aggressive", "happy", "sad", "relaxed", "party", "danceable", "valence", "arousal")
# How much each counts in a mood's distance: the feel of a track is mostly
# how bright and how charged it is, and calm against aggressive.
_MOOD_WEIGHT = np.array([1.5, 1.5, 1.0, 1.5, 0.25, 0.25, 2.0, 2.0], np.float32)
_HEADS = {"aggressive": "mood_aggressive", "happy": "mood_happy", "sad": "mood_sad",
          "relaxed": "mood_relaxed", "party": "mood_party", "danceable": "danceability"}
_BASE = "https://essentia.upf.edu/models"
_EFFNET = "discogs-effnet-bsdynamic-1"
_DIR = Path(os.environ.get("SOUND_MODELS_DIR", "/data/models/essentia"))
_IDLE_S = 60
_SR, _N, _HOP, _BANDS = 16000, 512, 256, 96
_BATCH = 8         # windows per model run

_SCHEMA = """
CREATE TABLE IF NOT EXISTS track_sound (
    beets_id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    vec BLOB,
    moods TEXT,
    styles TEXT,
    analyzed_at REAL NOT NULL
)"""


# ── Listening ──────────────────────────────────────────────────────────────

def _fetch_models() -> None:
    _DIR.mkdir(parents=True, exist_ok=True)
    files = [f"feature-extractors/discogs-effnet/{_EFFNET}.onnx",
             f"feature-extractors/discogs-effnet/{_EFFNET}.json"]
    for head in _HEADS.values():
        files += [f"classification-heads/{head}/{head}-discogs-effnet-1.onnx",
                  f"classification-heads/{head}/{head}-discogs-effnet-1.json"]
    files += ["feature-extractors/musicnn/msd-musicnn-1.onnx", "classification-heads/deam/deam-msd-musicnn-2.onnx"]
    for rel in files:
        dest = _DIR / Path(rel).name
        if dest.exists() and dest.stat().st_size > 0:
            continue
        logger.info("Sound: fetching %s", dest.name)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(f"{_BASE}/{rel}", timeout=60) as r, open(tmp, "wb") as f:
            f.write(r.read())
        tmp.rename(dest)


def _mel_filterbank() -> np.ndarray:
    """Slaney mel bands, 0-8 kHz, each triangle summing to one (as Essentia's
    TensorflowInputMusiCNN, which the model was trained on)."""
    def to_mel(f):
        f = np.asarray(f, float)
        return np.where(f >= 1000, 15 + np.log(np.maximum(f, 1e-9) / 1000) / (np.log(6.4) / 27), f / (200 / 3))

    def to_hz(m):
        m = np.asarray(m, float)
        return np.where(m >= 15, 1000 * np.exp((np.log(6.4) / 27) * (m - 15)), m * 200 / 3)

    freqs = np.linspace(0, _SR / 2, _N // 2 + 1)
    pts = to_hz(np.linspace(to_mel(0), to_mel(8000), _BANDS + 2))
    fb = np.zeros((_BANDS, len(freqs)))
    for i in range(_BANDS):
        lo, c, hi = pts[i:i + 3]
        fb[i] = np.maximum(0, np.minimum((freqs - lo) / (c - lo), (hi - freqs) / (hi - c)))
        if fb[i].sum() > 0:
            fb[i] /= fb[i].sum()
    return fb.astype(np.float32)


class _Ear:
    def __init__(self):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        # Two cores: the speaker and the downloads keep the other two.
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        # No memory pool kept between runs: a pool grown on one big batch
        # once took the server to 2.5 GB and the system stopped it.
        opts.enable_cpu_mem_arena = False
        self._effnet = ort.InferenceSession(str(_DIR / f"{_EFFNET}.onnx"), opts)
        self._styles = json.loads((_DIR / f"{_EFFNET}.json").read_text())["classes"]
        self._heads = {}
        for mood, head in _HEADS.items():
            meta = json.loads((_DIR / f"{head}-discogs-effnet-1.json").read_text())
            positive = next(i for i, c in enumerate(meta["classes"]) if not c.startswith("no"))
            self._heads[mood] = (ort.InferenceSession(str(_DIR / f"{head}-discogs-effnet-1.onnx"), opts), positive)
        self._musicnn = ort.InferenceSession(str(_DIR / "msd-musicnn-1.onnx"), opts)
        self._deam = ort.InferenceSession(str(_DIR / "deam-msd-musicnn-2.onnx"), opts)
        self._fb = _mel_filterbank()
        w = np.hanning(_N + 1)[:-1].astype(np.float32)
        self._win = w / w.sum() * 2

    def _audio(self, path: str, start: float, dur: float) -> np.ndarray:
        raw = subprocess.run(["ffmpeg", "-v", "quiet", "-nostdin", "-ss", f"{start:.1f}", "-t", str(dur),
                              "-i", path, "-ac", "1", "-ar", str(_SR), "-f", "f32le", "-"],
                             capture_output=True, timeout=120).stdout
        return np.frombuffer(raw, np.float32)

    def _mel(self, x: np.ndarray) -> np.ndarray | None:
        n = 1 + (len(x) - _N) // _HOP
        if n < 187:
            return None
        idx = np.arange(_N)[None, :] + _HOP * np.arange(n)[:, None]
        spec = np.abs(np.fft.rfft(x[idx] * self._win, axis=1)) ** 2
        return np.log10(1 + 10000 * (spec @ self._fb.T)).astype(np.float32)

    def hear(self, path: str, length: float) -> tuple[np.ndarray, dict, list[str]] | None:
        # A fifth in, the middle, four fifths in: intro and outro say little.
        if length and length > 60:
            pieces = [self._audio(path, max(0.0, length * f - 15), 30) for f in (0.2, 0.5, 0.8)]
        else:
            pieces = [self._audio(path, 0, 90)]
        mels = [m for m in (self._mel(x) for x in pieces if len(x)) if m is not None]
        if not mels:
            return None
        batch = np.concatenate([np.stack([m[i:i + 128] for i in range(0, len(m) - 128 + 1, 64)]) for m in mels])
        cnn = np.concatenate([np.stack([m[i:i + 187] for i in range(0, len(m) - 187 + 1, 93)]) for m in mels])
        # A few windows at a time: the models' working memory grows with the batch.
        outs = [self._effnet.run(None, {self._effnet.get_inputs()[0].name: batch[i:i + _BATCH]})
                for i in range(0, len(batch), _BATCH)]
        styles = np.concatenate([o[0] for o in outs])
        emb = np.concatenate([o[1] for o in outs])
        moods = {}
        for mood, (s, positive) in self._heads.items():
            moods[mood] = round(float(s.run(None, {s.get_inputs()[0].name: emb})[0].mean(0)[positive]), 3)
        cnn_emb = np.concatenate([self._musicnn.run(["embeddings"], {self._musicnn.get_inputs()[0].name: cnn[i:i + _BATCH]})[0]
                                  for i in range(0, len(cnn), _BATCH)])
        valence, arousal = self._deam.run(None, {self._deam.get_inputs()[0].name: cnn_emb})[0].mean(0)
        moods["valence"], moods["arousal"] = round(float(valence), 3), round(float(arousal), 3)
        top = [self._styles[i] for i in styles.mean(0).argsort()[::-1][:3]]
        return emb.mean(0).astype(np.float32), moods, top


# ── The background listener ────────────────────────────────────────────────

_started = False
_wake = threading.Event()


def start() -> None:
    """Begin listening in the background (once per process)."""
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_run, name="sound", daemon=True).start()


def wake() -> None:
    """Something new is in the library: look now, not in a minute."""
    _wake.set()


def _run() -> None:
    from database import get_conn
    from beets_library import _conn as beets_conn, _decode
    try:
        os.nice(10)
    except OSError:
        pass
    with get_conn() as conn:
        conn.execute(_SCHEMA)
    ear = None
    while True:
        try:
            with beets_conn() as b:
                rows = {r["id"]: (_decode(r["path"]), r["length"] or 0.0)
                        for r in b.execute("SELECT id, path, length FROM items")}
            with get_conn() as conn:
                done = {r["beets_id"]: r["path"] for r in conn.execute("SELECT beets_id, path FROM track_sound")}
                # Heard before valence and arousal were: once more.
                older = {r["beets_id"] for r in conn.execute(
                    "SELECT beets_id FROM track_sound WHERE vec IS NOT NULL AND moods NOT LIKE '%arousal%'")}
                gone = [i for i in done if i not in rows]
                if gone:
                    conn.executemany("DELETE FROM track_sound WHERE beets_id=?", [(i,) for i in gone])
                # Moved by a re-tag: same sound, only the path is new.
                moved = [(rows[i][0], i) for i, p in done.items()
                         if i in rows and p and p != rows[i][0] and i not in older]
                if moved:
                    conn.executemany("UPDATE track_sound SET path=? WHERE beets_id=?", moved)
                    done.update({i: p for p, i in moved})
            # Not heard yet: newest first.
            todo = sorted((i for i, (p, _) in rows.items() if done.get(i) != p or i in older), reverse=True)
            if todo and not performance.hear_now():
                todo = []       # Settings → Server → Light: heard at night
            if todo and ear is None:
                _fetch_models()
                ear = _Ear()
                logger.info("Sound: %d tracks to listen to", len(todo))
            for n, tid in enumerate(todo, 1):
                path, length = rows[tid]
                try:
                    if Path(path).exists():
                        with HEAVY:     # one heavy audio job at a time (metadata/heavy.py)
                            heard = ear.hear(path, length)
                    else:
                        heard = None
                except Exception as exc:
                    logger.warning("Sound: couldn't listen to %s: %s", path, exc)
                    heard = None
                with get_conn() as conn:
                    if heard:
                        vec, moods, styles = heard
                        conn.execute("INSERT OR REPLACE INTO track_sound VALUES (?,?,?,?,?,?)",
                                     (tid, path, vec.astype(np.float16).tobytes(), json.dumps(moods),
                                      json.dumps(styles), time.time()))
                    else:
                        # Unreadable: remembered, so it isn't tried every minute.
                        conn.execute("INSERT OR REPLACE INTO track_sound VALUES (?,?,NULL,NULL,NULL,?)",
                                     (tid, path, time.time()))
                if n % 50 == 0:
                    logger.info("Sound: %d of %d heard", n, len(todo))
            if todo:
                logger.info("Sound: library heard (%d new)", len(todo))
            ear = None      # the models load again in a moment; no memory held while idle
        except ModuleNotFoundError as exc:
            logger.warning("Sound: off, %s (rebuild the image)", exc)
            return
        except Exception:
            logger.warning("Sound: listening failed", exc_info=True)
        _wake.wait(_IDLE_S)
        _wake.clear()


# ── For the ranking ────────────────────────────────────────────────────────

_cache: tuple[tuple, dict] | None = None
_cache_lock = threading.Lock()


def profiles() -> dict[int, tuple[np.ndarray, np.ndarray]]:
    """{track id: (sound vector, mood)} for every track heard. The vectors
    are centred on the library's average sound and of unit length, so their
    dot product says how alike two tracks are compared with the rest of
    this library (about -1..1). The mood is MOODS in standard scores against
    the library: the models' raw scores crowd together (nearly everything is
    "danceable"), what tells tracks apart is where each stands among the rest."""
    global _cache
    from database import get_conn
    try:
        with get_conn() as conn:
            stamp = tuple(conn.execute("SELECT COUNT(*) AS n, MAX(analyzed_at) AS t FROM track_sound").fetchone().values())
            with _cache_lock:
                if _cache and _cache[0] == stamp:
                    return _cache[1]
            rows = conn.execute("SELECT beets_id, vec, moods FROM track_sound WHERE vec IS NOT NULL").fetchall()
    except Exception:
        return {}
    if not rows:
        return {}
    ids = [r["beets_id"] for r in rows]
    m = np.stack([np.frombuffer(r["vec"], np.float16).astype(np.float32) for r in rows])
    m -= m.mean(0)
    m /= np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-6)
    raw = [json.loads(r["moods"]) for r in rows]
    mood = np.array([[d.get(k, np.nan) for k in MOODS] for d in raw], np.float32)
    mean = np.nanmean(mood, 0)
    sd = np.nanstd(mood, 0)
    mood = np.where(np.isnan(mood), mean, mood)        # not measured yet: as the average
    mood = (mood - np.nan_to_num(mean)) / np.where(np.nan_to_num(sd) > 1e-6, sd, 1.0)
    out = {tid: (m[i], mood[i]) for i, tid in enumerate(ids)}
    with _cache_lock:
        _cache = (stamp, out)
    return out


def stamp() -> tuple:
    """Changes whenever a track is heard: kept lists go stale with it."""
    from database import get_conn
    try:
        with get_conn() as conn:
            return tuple(conn.execute("SELECT COUNT(*) AS n, MAX(analyzed_at) AS t FROM track_sound").fetchone().values())
    except Exception:
        return ()


def mood_gap(a: np.ndarray, b: np.ndarray) -> float:
    """How far apart two moods (from profiles()) are, in standard deviations
    of this library: about 0.3 is the same feel, past 1 another one."""
    return float(np.sqrt((_MOOD_WEIGHT * (a - b) ** 2).sum() / _MOOD_WEIGHT.sum()))
