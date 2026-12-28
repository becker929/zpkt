"""The audio log: everything the app has measured of the sound, kept on disk, so that an agent knows how the song
sounds without bouncing, streaming or rendering it again.

Anthony, 7 December 2026: "we should start recording metrics and statistics to disk and have a rule that any
measurements we make start getting added to this observability. The goal is that the agent knows all about the
audio without having to bounce, stream, or otherwise recreate." So the rule: **every measurement the app makes of
the sound goes into this log**, from any source (a bounce, measure_audio, a meter in Live), with what was measured,
when, which bars, and the fingerprint of what made the sound (zpkt.ableton_live.soundstate). A new kind of measurement adds
its writer here in the same change.

Two tables in one SQLite file (the rig's data folder, `audio-log.sqlite`):

- `readings`: one row per measurement as it was answered: what (a track, group or return by name, "mix", a
  reference's id or a file's name), the source, the file measured, the song's bars, the fingerprint, the view
  (`detail`: "summary", "spectrum", ...) and its numbers as JSON.
- `blocks`: the loudness of the song bar by bar. For each (set, what, bar, fingerprint): the K-weighted mean square
  (BS.1770, channels summed) of each 100 ms block that starts in the bar, and the bar's sample peak. Whatever writes
  them (a bounce now, a meter later), any range of bars of one fingerprint gives integrated loudness, the loudest
  400 ms and 3 s and the peak, without the audio: `loudness` joins the bars, makes BS.1770's 400 ms blocks (75 %
  overlap) and gates them.

A reading is current while its fingerprint is the fingerprint the track has now; `known` says which are and which
are out of date, and since when.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.audio.meters.loudness import ABS_GATE, OFFSET, REL_GATE_I, k_filter

FILE = "audio-log.sqlite"
BLOCK_S = 0.1  # a block of the bar-by-bar loudness
SILENT_LUFS = -70.0  # BS.1770's absolute gate: under it, a block is silence
LATEST = 5  # readings given back per thing asked about

_SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    set_name TEXT NOT NULL,
    what TEXT NOT NULL,
    source TEXT NOT NULL,
    file TEXT,
    first_bar REAL,
    last_bar REAL,
    state TEXT,
    detail TEXT NOT NULL,
    numbers TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS readings_what ON readings (set_name, what, at);
CREATE TABLE IF NOT EXISTS blocks (
    set_name TEXT NOT NULL,
    what TEXT NOT NULL,
    bar INTEGER NOT NULL,
    state TEXT NOT NULL,
    at REAL NOT NULL,
    source TEXT NOT NULL,
    powers TEXT NOT NULL,
    peak REAL NOT NULL,
    PRIMARY KEY (set_name, what, bar, state)
);
"""


def _lufs(power: float) -> float | None:
    return round(OFFSET + 10.0 * math.log10(power), 1) if power > 0 else None


def _db(amp: float) -> float | None:
    return round(20.0 * math.log10(amp), 1) if amp > 0 else None


def bar_blocks(x: np.ndarray, sr: int, first_bar: int, bar_s: float) -> dict[int, tuple[list[float], float]]:
    """{bar: (K-weighted mean squares of its 100 ms blocks, sample peak)} of audio that starts on bar `first_bar`'s
    downbeat. A block belongs to the bar it starts in; a last block shorter than 100 ms is left out."""
    if x.ndim == 1:
        x = x[:, None]
    y = k_filter(x.astype(np.float64), sr)
    n = round(BLOCK_S * sr)
    count = len(y) // n
    out: dict[int, tuple[list[float], float]] = {}
    if count == 0:
        return out
    powers = (y[: count * n] ** 2).reshape(count, n, -1).mean(axis=1).sum(axis=1)
    peaks = np.abs(x[: count * n]).reshape(count, -1).max(axis=1)
    bars = first_bar + np.floor(np.arange(count) * BLOCK_S / bar_s + 1e-9).astype(int)
    for bar in np.unique(bars):
        here = bars == bar
        out[int(bar)] = ([float(p) for p in powers[here]], float(peaks[here].max()))
    return out


def gated(runs: Iterable[list[float]]) -> dict[str, Any]:
    """Integrated loudness (BS.1770: 400 ms blocks every 100 ms, the absolute and the relative gate), the loudest
    400 ms and 3 s, of runs of contiguous 100 ms block powers. Blocks never span two runs."""
    momentary: list[float] = []
    short: list[float] = []
    for run in runs:
        p = np.asarray(run, dtype=np.float64)
        if len(p) >= 4:
            momentary.extend(np.convolve(p, np.ones(4) / 4, mode="valid"))
        if len(p) >= 30:
            short.extend(np.convolve(p, np.ones(30) / 30, mode="valid"))
    m = np.asarray(momentary)
    out: dict[str, Any] = {"lufs": None, "momentary_max_lufs": None, "short_term_max_lufs": None}
    if m.size == 0:
        return out
    level = OFFSET + 10.0 * np.log10(np.maximum(m, 1e-30))
    above = m[level > ABS_GATE]
    if above.size:
        relative = OFFSET + 10.0 * math.log10(float(above.mean())) + REL_GATE_I
        kept = above[OFFSET + 10.0 * np.log10(above) > relative]
        out["lufs"] = _lufs(float(kept.mean()))
    else:
        out["silent"] = True
    out["momentary_max_lufs"] = _lufs(float(m.max()))
    if short:
        out["short_term_max_lufs"] = _lufs(float(max(short)))
    return out


class AudioLog:
    """The log's file. Each call opens its own connection, so any thread of the app may write and read."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._ready = False

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if not self._ready:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=10)
            try:
                if not self._ready:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.executescript(_SCHEMA)
                    self._ready = True
                with db:
                    yield db
            finally:
                db.close()

    # ---- writing ----------------------------------------------------------------------------------------------------

    def add_reading(
        self,
        *,
        set_name: str,
        what: str,
        source: str,
        detail: str,
        numbers: Any,
        file: str | None = None,
        bars: list[float | int] | None = None,
        state: str | None = None,
        at: float | None = None,
    ) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO readings (at, set_name, what, source, file, first_bar, last_bar, state, detail, numbers)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    time.time() if at is None else at,
                    set_name,
                    what,
                    source,
                    file,
                    None if bars is None else float(bars[0]),
                    None if bars is None else float(bars[1]),
                    state,
                    detail,
                    json.dumps(numbers),
                ),
            )

    def add_blocks(
        self,
        *,
        set_name: str,
        what: str,
        state: str,
        source: str,
        bars: dict[int, tuple[list[float], float]],
        at: float | None = None,
    ) -> None:
        """The bar-by-bar loudness of one fingerprint; a bar already known for it is written over."""
        when = time.time() if at is None else at
        with self._db() as db:
            db.executemany(
                "INSERT OR REPLACE INTO blocks (set_name, what, bar, state, at, source, powers, peak)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (set_name, what, bar, state, when, source, json.dumps([float(f"{p:.6g}") for p in powers]), peak)
                    for bar, (powers, peak) in bars.items()
                ],
            )

    # ---- reading ----------------------------------------------------------------------------------------------------

    def loudness(self, set_name: str, what: str, state: str, first: int, last: int) -> dict[str, Any]:
        """What the bar-by-bar loudness of `state` says of bars first..last: integrated LUFS and the rest over the
        bars it has, which bars those are, and each bar's own loudness (mean power, no gate)."""
        with self._db() as db:
            rows = db.execute(
                "SELECT bar, powers, peak, at FROM blocks WHERE set_name=? AND what=? AND state=? AND bar BETWEEN ? AND ?"
                " ORDER BY bar",
                (set_name, what, state, first, last),
            ).fetchall()
        if not rows:
            return {"bars_known": 0}
        runs: list[list[float]] = []
        last_bar = None
        per_bar: dict[int, float | None] = {}
        for bar, powers, _, _ in rows:
            p = json.loads(powers)
            if last_bar is None or bar != last_bar + 1:
                runs.append([])
            runs[-1].extend(p)
            last_bar = bar
            per_bar[bar] = _lufs(sum(p) / len(p)) if p else None
        out = gated(runs)
        out["peak_db"] = _db(max(r[2] for r in rows))
        out["bars_known"] = len(rows)
        out["measured_at"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(max(r[3] for r in rows)))
        missing = [b for b in range(first, last + 1) if b not in per_bar]
        if missing:
            out["bars_missing"] = _ranges(missing)
        out["by_bar_lufs"] = {str(b): v for b, v in per_bar.items()}
        return out

    def states_with_blocks(self, set_name: str, what: str) -> list[tuple[str, float, int]]:
        """(fingerprint, when last measured, bars known) of each fingerprint of `what` with bar loudness, newest
        first."""
        with self._db() as db:
            rows = db.execute(
                "SELECT state, MAX(at), COUNT(*) FROM blocks WHERE set_name=? AND what=? GROUP BY state"
                " ORDER BY MAX(at) DESC",
                (set_name, what),
            ).fetchall()
        return [(str(s), float(a), int(n)) for s, a, n in rows]

    def readings(
        self,
        set_name: str,
        what: str,
        *,
        state: str | None = None,
        source: str | None = None,
        detail: str | None = None,
        bars: list[float | int] | None = None,
        limit: int = LATEST,
    ) -> list[dict[str, Any]]:
        """The newest readings of `what`, narrowed by fingerprint, source, view and exact bars when given."""
        sql = "SELECT at, source, file, first_bar, last_bar, state, detail, numbers FROM readings WHERE set_name=?"
        sql += " AND what=?"
        params: list[Any] = [set_name, what]
        for column, value in (("state", state), ("source", source), ("detail", detail)):
            if value is not None:
                sql += f" AND {column}=?"
                params.append(value)
        if bars is not None:
            sql += " AND first_bar=? AND last_bar=?"
            params.extend([float(bars[0]), float(bars[1])])
        sql += " ORDER BY at DESC LIMIT ?"
        params.append(limit)
        with self._db() as db:
            rows = db.execute(sql, params).fetchall()
        return [
            {
                "at": at,
                "source": source_,
                "file": file,
                **({"bars": [_tidy(a), _tidy(b)]} if a is not None else {}),
                "state": st,
                "detail": det,
                "numbers": json.loads(numbers),
            }
            for at, source_, file, a, b, st, det, numbers in rows
        ]

    def whats(self, set_name: str) -> list[tuple[str, float, int]]:
        """(what, when last measured, readings) of everything measured in the set, newest first."""
        with self._db() as db:
            rows = db.execute(
                "SELECT what, MAX(at), COUNT(*) FROM readings WHERE set_name=? GROUP BY what ORDER BY MAX(at) DESC",
                (set_name,),
            ).fetchall()
        return [(str(w), float(a), int(n)) for w, a, n in rows]


def _tidy(n: float) -> float | int:
    r = round(float(n), 3)
    return int(r) if r == int(r) else r


def _ranges(bars: list[int]) -> list[list[int]]:
    """[3, 4, 5, 9] -> [[3, 5], [9, 9]]."""
    out: list[list[int]] = []
    for b in bars:
        if out and b == out[-1][1] + 1:
            out[-1][1] = b
        else:
            out.append([b, b])
    return out


def when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


__all__ = ["BLOCK_S", "FILE", "LATEST", "AudioLog", "bar_blocks", "gated", "when"]
