"""The shape of a piece on the bar grid: how its energy moves and how much of it repeats.

Built to read HW002's collage layer (the mix without drums, 5 December 2026), which is almost a song by itself, so
that later collages can be set against it as a template. Per bar:

- `rms_db`: the level of the bar, dB relative to full scale.
- `bands_db`: sub, low, bite and highs (zpkt.audio.meters.sections.bar_table's bands).
- `bright_hz`: the median spectral centroid (None for a silent bar).
- `type`: a letter; bars that sound the same share it. Same = among the closest SAME_PCT percent of all pairs of
  heard bars. 10 was chosen on HW002 (48 bars): it tells the drop's two alternating bars apart, where a split found
  from the distances themselves (Otsu) merged the build with the break. A short or very loop-heavy piece needs a
  higher `same_pct`: with 10 bars there are only 45 pairs.
- `kind`: "new" (nothing earlier is near), "variation" (near, not the same), "repeat" or "silent".
- `like`: the earlier bar nearest to it.

A bar's fingerprint is its timbre (MFCC) and harmony (chroma) in each of its 16 sixteenths, so a bar with the same
sounds in another rhythm is a variation, not a repeat. The whole piece also gets `novelty` per bar (a checkerboard
over the bar-to-bar distances, 4 bars each side: high where one stretch turns into another), `turns` (its peaks) and
`lag` (the mean distance between bars 1, 2, 4, 8 and 16 bars apart: the smallest is the piece's repeat period).

The thresholds are relative to the piece itself, so two pieces' letters are not comparable; their shares are.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import librosa
import numpy as np
import soundfile as sf
from numpy.typing import NDArray

from zpkt.audio.meters import sections

Floats = NDArray[np.float64]

SILENT_DB = -50.0  # a bar under this RMS is silent
SAME_PCT = 10.0  # percent of all pairs of heard bars that count as "the same"
VARIATION = 1.4  # up to this times the "same" distance a bar is a variation of its nearest earlier bar
STEPS = 16  # slices of a bar in its fingerprint
KERNEL = 4  # bars each side of the novelty kernel
LAGS = (1, 2, 4, 8, 16)
HOP = 512


def letter(n: int) -> str:
    return chr(65 + n) if n < 26 else f"{chr(65 + n // 26 - 1)}{chr(65 + n % 26)}"


def read(path: Path, start_s: float = 0.0, end_s: float | None = None) -> tuple[Floats, int]:
    """The window as mono float64 and its sample rate."""
    info = sf.info(str(path))
    sr = int(info.samplerate)
    a = int(start_s * sr)
    b = None if end_s is None else int(end_s * sr)
    x, _ = sf.read(str(path), start=a, stop=b, always_2d=True, dtype="float64")
    return np.asarray(x.mean(axis=1), dtype=np.float64), sr


def fingerprints(mono: Floats, sr: int, bar_s: float, n_bars: int) -> tuple[Floats, list[float | None]]:
    """One row per bar (timbre and harmony in each sixteenth, and the level), z-scored; and each bar's brightness."""
    spec = np.abs(librosa.stft(mono, n_fft=2048, hop_length=HOP))
    fps = sr / HOP
    mel = librosa.feature.melspectrogram(S=spec**2, sr=sr)
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(mel), n_mfcc=20)[1:]
    chroma = librosa.feature.chroma_stft(S=spec, sr=sr) * 4.0
    cent = librosa.feature.spectral_centroid(S=spec, sr=sr)[0]
    rows, bright = [], []
    for b in range(n_bars):
        fa, fe = int(b * bar_s * fps), min(int((b + 1) * bar_s * fps), spec.shape[1])
        frames = np.arange(fa, max(fe, fa + STEPS))
        frames = frames[frames < spec.shape[1]]
        parts = np.array_split(frames, STEPS)
        v = np.concatenate([np.concatenate([mfcc[:, p].mean(1), chroma[:, p].mean(1)]) for p in parts])
        seg = mono[int(b * bar_s * sr) : int((b + 1) * bar_s * sr)]
        level = 20 * np.log10(np.sqrt(np.mean(seg**2)) + 1e-9) if len(seg) else -120.0
        rows.append(np.append(v, level / 3.0))
        bright.append(float(np.median(cent[fa:fe])) if fe > fa and level > SILENT_DB else None)
    f = np.nan_to_num(np.array(rows, dtype=np.float64))
    return (f - f.mean(0)) / (f.std(0) + 1e-9), bright


def shape(
    mono: Floats, sr: int, bpm: float, first_bar: int = 1, beats_per_bar: float = 4.0, same_pct: float = SAME_PCT
) -> dict[str, Any]:
    """The shape of `mono` (starting on a downbeat) bar by bar, and a summary. See the module's docstring."""
    bar_s = sections.bar_seconds(bpm) * beats_per_bar / 4.0
    n = int(len(mono) / sr / bar_s + 0.5)
    n = max(1, min(n, int(np.ceil(len(mono) / sr / bar_s))))
    table = sections.bar_table(mono, sr, bpm)["bands"]
    feats, bright = fingerprints(mono, sr, bar_s, n)
    dist = np.sqrt(((feats[:, None, :] - feats[None, :, :]) ** 2).mean(axis=2))
    levels = []
    for b in range(n):
        seg = mono[int(b * bar_s * sr) : int((b + 1) * bar_s * sr)]
        levels.append(float(20 * np.log10(np.sqrt(np.mean(seg**2)) + 1e-9)) if len(seg) else -120.0)
    live = np.array([v > SILENT_DB for v in levels])
    heard_idx = np.flatnonzero(live)
    sub = dist[np.ix_(heard_idx, heard_idx)]
    pairs = sub[np.triu_indices(len(heard_idx), 1)] if len(heard_idx) > 1 else np.array([0.0])
    same = float(np.percentile(pairs, same_pct))
    bars: list[dict[str, Any]] = []
    types: list[int] = []
    for i in range(n):
        row: dict[str, Any] = {
            "bar": first_bar + i,
            "rms_db": round(levels[i], 1),
            "bands_db": {k: round(float(v[i]), 1) for k, v in table.items() if i < len(v)},
            "bright_hz": None if bright[i] is None else round(bright[i] or 0.0),
        }
        if not live[i]:
            row.update(kind="silent", type=None)
            bars.append(row)
            continue
        earlier = [j for j in range(i) if live[j]]
        if earlier:
            j = min(earlier, key=lambda k: dist[i, k])
            d = float(dist[i, j])
            row.update(like=first_bar + j, distance=round(d, 2))
            row["kind"] = "repeat" if d <= same else "variation" if d <= same * VARIATION else "new"
        else:
            row["kind"] = "new"
        t = next((k for k, m in enumerate(types) if dist[i, m] <= same), None)
        if t is None:
            types.append(i)
            t = len(types) - 1
        row["type"] = letter(t)
        bars.append(row)
    novelty = [0.0] * n
    k = KERNEL
    for i in range(k, n - k + 1):
        across = dist[i - k : i, i : i + k].mean()
        within = (dist[i - k : i, i - k : i].mean() + dist[i : i + k, i : i + k].mean()) / 2
        novelty[i] = round(float(across - within), 2)
    cut = float(np.percentile(novelty, 85)) if n > 2 else 0.0
    turns = [
        first_bar + i
        for i in range(1, n - 1)
        if novelty[i] > 0 and novelty[i] >= cut and novelty[i] >= novelty[i - 1] and novelty[i] >= novelty[i + 1]
    ]
    lag = {}
    for g in LAGS:
        ds = [float(dist[i, i + g]) for i in range(n - g) if live[i] and live[i + g]]
        lag[str(g)] = round(float(np.mean(ds)), 2) if ds else None
    kinds = [b["kind"] for b in bars if b["kind"] != "silent"]
    heard = [v for v, on in zip(levels, live, strict=True) if on]
    summary = {
        "bpm": bpm,
        "bars": n,
        "heard_bars": len(kinds),
        "share": {w: round(kinds.count(w) / max(1, len(kinds)), 2) for w in ("new", "variation", "repeat")},
        "types": len(types),
        "lag": lag,
        "turns": turns,
        "energy_range_db": round(max(heard) - min(heard), 1) if heard else 0.0,
        "same_distance": round(same, 2),
    }
    return {"summary": summary, "bars": bars, "novelty": novelty}


def of_file(
    path: Path, bpm: float, start_s: float = 0.0, end_s: float | None = None, first_bar: int = 1
) -> dict[str, Any]:
    mono, sr = read(path, start_s, end_s)
    return shape(mono, sr, bpm, first_bar)
