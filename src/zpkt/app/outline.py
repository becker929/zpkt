"""The outline of a sound file, for the pages that draw what plays in a clip (static/shell/timeline.js)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np


def outline(path: Path, rate: int) -> dict[str, Any]:
    """The loudest sample of each 1/rate s of the file (all channels), 0..255, and the file's length in seconds."""
    import soundfile

    with soundfile.SoundFile(str(path)) as f:
        sr, frames = f.samplerate, f.frames
        step = max(1, sr // rate)
        out: list[int] = []
        block = step * 4096
        while True:
            x = f.read(block, dtype="float32", always_2d=True)
            if not len(x):
                break
            a = np.abs(x).max(axis=1)
            n = len(a) // step * step
            if n:
                out.extend(np.minimum(255, np.round(a[:n].reshape(-1, step).max(axis=1) * 255)).astype(int).tolist())
            if len(a) > n:
                out.append(int(min(255, round(float(a[n:].max()) * 255))))
    return {"rate": sr / step, "seconds": frames / sr, "peaks": out}
