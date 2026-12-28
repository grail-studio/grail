"""Hum a song, Grail finds it in the library.

Each track's tune is written down once, in the background, like its sound
(sound.py): Spotify's open Basic Pitch model (Apache 2.0, 230 KB, fetched on
first use into /data/models) hears the notes; the strongest line in the
range of a voice or a lead, ten times a second, is the tune. Stored as
semitones (float16, NaN where nothing sings): about 5 KB a track.

A hum goes the same way. The tune is cut into 6-second pieces, each made
key-free (centred on its own median) and squeezed to 24 numbers. Pieces of
the hum, at five tempos, are matched against every piece of every track;
a track's score is how well its best spots fit the hum's pieces, on average.
A search over a thousand tracks takes a fraction of a second.

Memory: one track takes about 100 MB while it's being heard (200 counted). A track starts
only while that keeps Grail under 80 % of its limit and the machine with
20 % free (performance.memory_room); two at once at most.

Hums and the track chosen from the answer are kept (the tunes, not the
recordings): pairs to tune the model on later.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view as _slide

import performance

logger = logging.getLogger(__name__)

_URL = "https://github.com/spotify/basic-pitch/raw/v0.4.0/basic_pitch/saved_models/icassp_2022/nmp.onnx"
_SHA256 = "2c3c1d144bfa61ad236e92e169c13535c880469a12a047d4e73451f2c059a0ec"
_MODEL = Path(os.environ.get("HUM_MODEL_DIR", "/data/models/basic-pitch")) / "nmp.onnx"

SR, HOP = 22050, 256
_WIN = SR * 2 - HOP              # the model's window: 2 s
_OVERLAP = 30 * HOP              # frames shared between windows
_STEP = _WIN - _OVERLAP
FPS = 10                         # the tune: ten notes a second
_LOW, _HIGH = 43, 84             # G2..C6: a voice or a lead line
_JOB = 200 * 1024 ** 2           # memory one track takes while heard (~100 MB measured, with room)
_AT_ONCE = 2
_IDLE_S = 60

PIECE_S, PIECE_HOP_S, POINTS = 6.0, 0.3, 24
_SMOOTH = 5                      # frames in the running median
_SCALES = (0.8, 0.9, 1.0, 1.1, 1.25)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS track_melody (
    beets_id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    melody BLOB,            -- float16 semitones (MIDI), FPS a second, NaN = silence
    analyzed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS hum_queries (
    id TEXT PRIMARY KEY,
    user_id INTEGER,
    at REAL NOT NULL,
    melody BLOB,            -- the hum's tune, as above
    found TEXT,             -- JSON: track ids answered, best first
    picked INTEGER          -- the track the person took from the answer
);
"""


# ── Hearing the tune ──────────────────────────────────────────────────────

def _fetch_model() -> None:
    if _MODEL.exists() and _MODEL.stat().st_size > 0:
        return
    _MODEL.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Hum: fetching the Basic Pitch model")
    with urllib.request.urlopen(_URL, timeout=60) as r:
        data = r.read()
    if hashlib.sha256(data).hexdigest() != _SHA256:
        raise RuntimeError("the Basic Pitch model isn't the expected file")
    tmp = _MODEL.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.rename(_MODEL)


_session = None
_session_lock = threading.Lock()


def _model():
    global _session
    with _session_lock:
        if _session is None:
            import onnxruntime as ort
            _fetch_model()
            o = ort.SessionOptions()
            o.intra_op_num_threads = 2
            o.inter_op_num_threads = 1
            o.enable_cpu_mem_arena = False      # memory goes back after each track
            _session = ort.InferenceSession(str(_MODEL), o, providers=["CPUExecutionProvider"])
        return _session


def decode(source: str | bytes) -> np.ndarray:
    """Mono 22.05 kHz float32 audio of a file path, or of the bytes of a recording."""
    cmd = ["ffmpeg", "-v", "quiet", "-i", "pipe:0" if isinstance(source, bytes) else source,
           "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    out = subprocess.run(cmd, input=source if isinstance(source, bytes) else None,
                         capture_output=True, check=True, timeout=300).stdout
    return np.frombuffer(out, dtype=np.float32)


def _salience(audio: np.ndarray, batch: int = 4) -> np.ndarray:
    """(frames, 264): how strongly each pitch sounds, 3 bins a semitone from A0."""
    sess = _model()
    audio = np.concatenate([np.zeros(_OVERLAP // 2, np.float32), audio])
    n = max(1, int(np.ceil((len(audio) - _OVERLAP) / _STEP)))
    audio = np.concatenate([audio, np.zeros(n * _STEP + _OVERLAP - len(audio), np.float32)])
    inp = sess.get_inputs()[0].name
    names = [o.name for o in sess.get_outputs()]
    out = []
    for b in range(0, n, batch):
        w = np.stack([audio[i * _STEP:i * _STEP + _WIN] for i in range(b, min(n, b + batch))])[:, :, None]
        res = sess.run(None, {inp: w})
        c = next(r for r in res if r.shape[-1] == 264)
        out.append(c[:, 15:-15, :].reshape(-1, 264))        # half the overlap off each side
    return np.concatenate(out)


def tune(audio: np.ndarray, low: int = _LOW, high: int = _HIGH) -> np.ndarray:
    """The strongest line between `low` and `high` (MIDI), in semitones, FPS
    a second; NaN where nothing sings. A song's tune is looked for where a
    voice or a lead is (the bass sits lower); a hum is alone, so anywhere
    a person can hum or whistle."""
    c = _salience(audio)
    lo, hi = 3 * (low - 21), 3 * (high - 21)
    band = c[:, lo:hi]
    midi = 21 + (band.argmax(1) + lo) / 3.0
    midi[band.max(1) < 0.3] = np.nan
    step = SR / HOP / FPS
    n = int(len(midi) / step)
    out = np.full(n, np.nan, np.float32)
    for i in range(n):
        seg = midi[int(i * step):int((i + 1) * step)]
        seg = seg[~np.isnan(seg)]
        if len(seg) >= step / 2:
            out[i] = np.median(seg)
    return out


# ── Matching ──────────────────────────────────────────────────────────────

def _join(m: np.ndarray, gap: int = 8) -> np.ndarray:
    """Short silences (between notes) joined; long ones stay."""
    m = m.astype(np.float32).copy()
    nan = np.isnan(m)
    i = 0
    while i < len(m):
        if not nan[i]:
            i += 1
            continue
        j = i
        while j < len(m) and nan[j]:
            j += 1
        if 0 < i and j < len(m) and j - i <= gap:
            m[i:j] = np.linspace(m[i - 1], m[j], j - i + 2)[1:-1]
        i = j
    return m


def pieces(m: np.ndarray, win: float, hop: float, need: float = 0.7) -> np.ndarray:
    """(n, POINTS) key-free vectors of the tune's pieces `win` frames long."""
    W, H = int(round(win)), max(1, int(round(hop)))
    m = _join(m)
    ok = ~np.isnan(m)
    if len(m) < W or ok.sum() < 2:
        return np.zeros((0, POINTS), np.float32)
    full = np.interp(np.arange(len(m)), np.nonzero(ok)[0], m[ok]).astype(np.float32)
    # A running median over half a second: single frames that jump to an
    # overtone (an octave or a fifth up) don't count.
    pad = np.pad(full, _SMOOTH // 2, mode="edge")
    full = np.median(_slide(pad, _SMOOTH), 1).astype(np.float32)
    keep = _slide(ok, W)[::H].mean(1) >= need
    idx = np.round(np.linspace(0, W - 1, POINTS)).astype(int)
    v = _slide(full, W)[::H][keep][:, idx]
    return (v - np.median(v, 1, keepdims=True)).astype(np.float32)


class Index:
    """Every piece of every tune, for matching hums."""

    def __init__(self, tunes: dict[int, np.ndarray]):
        vs, own = [], []
        self.ids = list(tunes)
        for n, tid in enumerate(self.ids):
            v = pieces(tunes[tid], PIECE_S * FPS, PIECE_HOP_S * FPS)
            vs.append(v)
            own.append(np.full(len(v), n, np.int32))
        self.v = np.concatenate(vs) if vs else np.zeros((0, POINTS), np.float32)
        self.own = np.concatenate(own) if own else np.zeros(0, np.int32)
        self.sq = (self.v ** 2).sum(1)

    def search(self, hum: np.ndarray, limit: int = 10) -> list[tuple[int, float]]:
        """[(track id, distance)] best first; a distance under ~1 semitone is a good fit."""
        if not self.ids:
            return []
        best = np.full(len(self.ids), np.inf, np.float32)
        for s in _SCALES:
            q = pieces(hum, PIECE_S * FPS / s, FPS / s)
            if not len(q):
                continue
            per = np.full((len(self.ids), len(q)), np.inf, np.float32)
            for a in range(0, len(self.v), 200_000):         # a slice at a time: memory stays small
                d = self.sq[a:a + 200_000, None] + (q ** 2).sum(1)[None, :] - 2 * self.v[a:a + 200_000] @ q.T
                np.minimum.at(per, self.own[a:a + 200_000], np.sqrt(np.maximum(d, 0) / POINTS))
            best = np.minimum(best, np.minimum(per, 3.0).mean(1))
        order = np.argsort(best)[:limit]
        return [(self.ids[i], float(best[i])) for i in order if np.isfinite(best[i])]


_index: tuple[tuple, Index] | None = None
_index_lock = threading.Lock()


def _stamp(conn) -> tuple:
    return tuple(conn.execute("SELECT COUNT(*) AS n, MAX(analyzed_at) AS t FROM track_melody").fetchone().values())


def index() -> Index:
    global _index
    from database import get_conn
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        stamp = _stamp(conn)
        with _index_lock:
            if _index and _index[0] == stamp:
                return _index[1]
        rows = conn.execute("SELECT beets_id, melody FROM track_melody WHERE melody IS NOT NULL").fetchall()
    ix = Index({r["beets_id"]: np.frombuffer(r["melody"], np.float16).astype(np.float32) for r in rows})
    with _index_lock:
        _index = (stamp, ix)
    return ix


def heard_count() -> tuple[int, int]:
    """(tracks whose tune is written down, tracks with a tune at all)."""
    from database import get_conn
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        r = conn.execute("SELECT COUNT(*) AS n, SUM(melody IS NOT NULL) AS t FROM track_melody").fetchone()
    return r["n"] or 0, r["t"] or 0


def find(recording: bytes, user_id: int | None, limit: int = 10) -> dict:
    """{id, tracks: [(track id, distance)], heard: seconds of tune}: a hum's matches."""
    from database import get_conn
    m = tune(decode(recording), 36, 96)       # C2..C7
    heard = float((~np.isnan(m)).sum()) / FPS
    found = index().search(m, limit) if heard >= 3 else []
    qid = uuid.uuid4().hex
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        conn.execute("INSERT INTO hum_queries (id, user_id, at, melody, found) VALUES (?,?,?,?,?)",
                     (qid, user_id, time.time(), m.astype(np.float16).tobytes(), json.dumps([t for t, _ in found])))
    return {"id": qid, "tracks": found, "heard": round(heard, 1)}


def picked(query_id: str, track_id: int, user_id: int | None) -> bool:
    from database import get_conn
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        cur = conn.execute("UPDATE hum_queries SET picked=? WHERE id=? AND (user_id IS ? OR user_id=?)",
                           (int(track_id), query_id, user_id, user_id))
        return cur.rowcount > 0


# ── In the background ─────────────────────────────────────────────────────

_started = False


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_run, name="hum", daemon=True).start()


def _hear(tid: int, path: str) -> None:
    from database import get_conn
    try:
        m = tune(decode(path)) if Path(path).exists() else None
    except Exception as exc:
        logger.warning("Hum: couldn't hear the tune of %s: %s", path, exc)
        m = None
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        conn.execute("INSERT OR REPLACE INTO track_melody VALUES (?,?,?,?)",
                     (tid, path, m.astype(np.float16).tobytes() if m is not None else None, time.time()))


def _run() -> None:
    from database import get_conn
    from beets_library import _conn as beets_conn, _decode
    try:
        os.nice(10)
    except OSError:
        pass
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
    while True:
        try:
            with beets_conn() as b:
                rows = {r["id"]: _decode(r["path"]) for r in b.execute("SELECT id, path FROM items")}
            with get_conn() as conn:
                done = {r["beets_id"]: r["path"] for r in conn.execute("SELECT beets_id, path FROM track_melody")}
                gone = [i for i in done if i not in rows]
                if gone:
                    conn.executemany("DELETE FROM track_melody WHERE beets_id=?", [(i,) for i in gone])
                # Moved by a re-tag: the same tune.
                moved = [(rows[i], i) for i, p in done.items() if i in rows and p != rows[i]]
                if moved:
                    conn.executemany("UPDATE track_melody SET path=? WHERE beets_id=?", moved)
            todo = sorted((i for i in rows if i not in done), reverse=True)     # newest first
            if todo and not performance.hear_now():
                todo = []           # Settings → Server → Light: at night
            if todo:
                logger.info("Hum: %d tunes to write down", len(todo))
                _model()
                running: list[threading.Thread] = []
                for n, tid in enumerate(todo, 1):
                    # Start one more only while memory allows (80 %), two at most.
                    while True:
                        running = [t for t in running if t.is_alive()]
                        if len(running) < _AT_ONCE and performance.memory_room(_JOB):
                            break
                        time.sleep(2)
                    t = threading.Thread(target=_hear, args=(tid, rows[tid]), name="hum-track", daemon=True)
                    t.start()
                    running.append(t)
                    if n % 50 == 0:
                        logger.info("Hum: %d of %d tunes written down", n, len(todo))
                for t in running:
                    t.join()
                logger.info("Hum: library's tunes written down (%d new)", len(todo))
                _release()
        except ModuleNotFoundError as exc:
            logger.warning("Hum: off, %s", exc)
            return
        except Exception:
            logger.warning("Hum: writing tunes down failed", exc_info=True)
        time.sleep(_IDLE_S)


def _release() -> None:
    """No model held while idle; a hum loads it again in a moment."""
    global _session
    with _session_lock:
        _session = None
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except OSError:
        pass
