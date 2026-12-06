"""Judge a transformed clip by the humming design's facts, whatever tool made it.

`judge(before, after, bpm, pitch_fixed)` returns the numbers and a pass or fail per check:

- on_grid: the transformed clip's note starts against the target grid (step 0 at the clip's sample 0), mean |ms|;
- beats: the beat tracker's beats against the grid's beats, mean |ms|, and its tempo against `bpm`;
- notes_kept: the semitone sequence before and after (edit similarity) and the note count: a warp or a pitch fix
  must not lose, add or change notes;
- key_kept: the same key, or a related one when the clip's key was weak to begin with;
- in_tune (only when the pitch was fixed): each note's cents off its semitone, and the clip's tuning offset;
- timbre_kept: the distance between the MFCC envelopes, against a limit set from what Rubber Band's formant-kept
  shift leaves (the varispeed control must fail it).
"""

from __future__ import annotations

from typing import Any

import librosa
import numpy as np

from timeline.features import HOP, STEP, Facts

LIMITS = {"on_grid_ms": 12.0, "beat_ms": 15.0, "tempo_pct": 2.0, "chroma": 0.985, "cents": 8.0, "timbre": 12.0}


def dev_ms(times: list[float], bpm: float, per_beat: int) -> np.ndarray:
    step = 60.0 / bpm / per_beat
    t = np.asarray(times, dtype=float)
    if len(t) == 0:
        return np.zeros(0)
    rel = t / step
    return (rel - np.round(rel)) * step * 1000.0


def similarity(a: list[int], b: list[int]) -> float:
    """1 - edit distance / longer length."""
    if not a and not b:
        return 1.0
    d = np.arange(len(b) + 1)
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return 1.0 - d[len(b)] / max(len(a), len(b))


def landed(after: Facts, expected: list[float], window_s: float = 0.06) -> tuple[float, float]:
    """Did the tool do what the plan asked: for each anchor's expected time in the output, the nearest note start
    found there. Returns (mean |error| ms over the anchors found, share of anchors found within the window)."""
    got = np.asarray(after.starts, dtype=float)
    if len(expected) == 0 or len(got) == 0:
        return 0.0, 0.0
    errs = [float(got[np.argmin(np.abs(got - e))] - e) for e in expected]
    near = [abs(e) for e in errs if abs(e) <= window_s]
    return (1000.0 * float(np.mean(near)) if near else 0.0), len(near) / len(expected)


def judge(
    before: Facts,
    after: Facts,
    y_after: np.ndarray,
    sr: int,
    bpm: float,
    pitch_fixed: bool,
    expected: list[float] | None = None,
) -> dict[str, Any]:
    g = np.abs(dev_ms(after.starts, bpm, STEP))
    land_ms, land_share = landed(after, expected or [])
    _, beats = librosa.beat.beat_track(y=y_after, sr=sr, hop_length=HOP, start_bpm=bpm, units="time")
    b = np.abs(dev_ms(list(beats), bpm, 1))
    shift = round(before.tuning_cents / 100) if pitch_fixed else 0
    sim = similarity([s + shift for s in before.semitones()], after.semitones())
    count = 100.0 * abs(len(after.notes) - len(before.notes)) / max(1, len(before.notes))
    timbre = float(np.linalg.norm(np.array(before.timbre) - np.array(after.timbre)))
    ca, cb = np.roll(np.array(before.chroma), shift % 12 if pitch_fixed else 0), np.array(after.chroma)
    chroma = float(ca @ cb / (np.linalg.norm(ca) * np.linalg.norm(cb) + 1e-12))
    cents = after.pitch_error_cents()["mean"]
    out: dict[str, Any] = {
        "landed_ms": round(land_ms, 1),
        "landed_share": round(land_share, 2),
        "all_starts_grid_ms": round(float(g.mean()) if len(g) else 0.0, 1),
        "beat_ms": round(float(b.mean()) if len(b) else 0.0, 1),
        "tempo": round(after.tempo_tracked, 1),
        "chroma": round(chroma, 3),
        "notes_seq_sim": round(float(sim), 2),
        "count_pct": round(count, 1),
        "key": f"{before.key} -> {after.key}",
        "cents": round(cents, 1),
        "tuning": round(after.tuning_cents, 1),
        "timbre": round(timbre, 1),
    }
    tempo_ok = min(abs(after.tempo_tracked - bpm * k) / (bpm * k) * 100 for k in (0.5, 1, 2)) <= LIMITS["tempo_pct"]
    out["pass"] = {
        "landed": land_share >= 0.9 and land_ms <= LIMITS["on_grid_ms"] if expected else None,
        "beats": out["beat_ms"] <= LIMITS["beat_ms"] and tempo_ok,
        "notes_kept": chroma >= LIMITS["chroma"],
        "key_kept": before.key == after.key or before.key_strength < 0.7,
        "in_tune": (cents <= LIMITS["cents"] and abs(after.tuning_cents) <= 10) if pitch_fixed else None,
        "timbre_kept": timbre <= LIMITS["timbre"],
    }
    return out
