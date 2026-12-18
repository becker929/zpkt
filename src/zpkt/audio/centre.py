"""The voice in the middle of a stereo take, without what is panned or wide beside it (HW003, 17 December 2026: a
second voice saying "yeah" at the sides of the take sat under "up", "I'm" and "us" and pulled every aligner's cuts).

A sound in the middle is the same in both channels, so it is all in mid (L+R) and none of it in side (L-R). A
sound panned or widened is in both. `strip` turns each moment of each pitch of mid down by how much side there is
at that moment and pitch; `wide` says where in time the sides are loud, which is where a second sound is.

    centre.write(take, out, strength=2.0)   # same length and rate, both channels the middle voice
    centre.wide(x, sr)                      # [(from_s, to_s)] where something sits beside the middle
"""

from __future__ import annotations

import os
from typing import Any

import numpy as np

SIZE, HOP = 2048, 512


def strip(x: np.ndarray[Any, Any], sr: int, strength: float = 2.0) -> np.ndarray[Any, Any]:
    """The middle of a stereo sound (frames x 2), one channel, as long as `x`. `strength` 0 is plain mono; 1 takes
    out as much mid as there is side; 2 also takes out a sound panned half way."""
    import scipy.signal as ss

    if x.ndim != 2 or x.shape[1] != 2:
        raise ValueError("strip needs a stereo sound, frames x 2")
    mid, side = (x[:, 0] + x[:, 1]) / 2, (x[:, 0] - x[:, 1]) / 2
    _, _, zm = ss.stft(mid, sr, nperseg=SIZE, noverlap=SIZE - HOP)
    _, _, zs = ss.stft(side, sr, nperseg=SIZE, noverlap=SIZE - HOP)
    keep = np.clip(1.0 - strength * np.abs(zs) / (np.abs(zm) + 1e-9), 0.0, 1.0)
    _, y = ss.istft(zm * keep, sr, nperseg=SIZE, noverlap=SIZE - HOP)
    out = np.zeros(len(mid))
    n = min(len(out), len(y))
    out[:n] = y[:n]
    return out


def wide(
    x: np.ndarray[Any, Any], sr: int, within_db: float = 8.0, floor_db: float = -45.0, hop_s: float = 0.02
) -> list[tuple[float, float]]:
    """[(from_s, to_s)]: the stretches where side is within `within_db` of mid and above `floor_db`."""
    mid, side = (x[:, 0] + x[:, 1]) / 2, (x[:, 0] - x[:, 1]) / 2
    h = max(1, int(hop_s * sr))
    out: list[tuple[float, float]] = []
    for i in range(0, len(mid) - h + 1, h):
        m = 10 * np.log10(float(np.mean(mid[i : i + h] ** 2)) + 1e-12)
        s = 10 * np.log10(float(np.mean(side[i : i + h] ** 2)) + 1e-12)
        if s > floor_db and m - s < within_db:
            a, b = i / sr, (i + h) / sr
            if out and a - out[-1][1] < hop_s * 1.5:
                out[-1] = (out[-1][0], b)
            else:
                out.append((a, b))
    return out


def write(path: str | os.PathLike[str], out: str | os.PathLike[str], strength: float = 2.0) -> str:
    """Write the middle of `path` to `out` (16-bit WAV, two equal channels, same length and rate), and give `out`."""
    import soundfile as sf

    x, sr = sf.read(os.fspath(path), always_2d=True)
    y = strip(x, sr, strength)
    sf.write(os.fspath(out), np.stack([y, y], axis=1), sr, subtype="PCM_16")
    return os.fspath(out)
