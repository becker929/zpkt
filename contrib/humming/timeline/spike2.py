"""Spike 2: beat sources, slice-and-shift, WORLD. See README.

python -m timeline.spike2 OUT CLIP.wav ...
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from timeline import features as F
from timeline import transforms as T
from timeline import validate as V

BPM = 153.0


def length_tempo(seconds: float, bpm: float, beats_per_bar: int = 4) -> float | None:
    """The song's tempo if the clip is a whole number of bars long at it (within 10 ms), else None."""
    bars = seconds * bpm / 60 / beats_per_bar
    return bpm if bars >= 1 and abs(bars - round(bars)) * beats_per_bar * 60 / bpm < 0.010 else None


def tempogram_tempo(y: np.ndarray, sr: int) -> float:
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=F.HOP)
    return float(
        np.atleast_1d(librosa.feature.tempo(onset_envelope=env, sr=sr, hop_length=F.HOP, aggregate=np.median))[0]
    )


def grid_beats(seconds: float, bpm: float) -> list[tuple[float, float]]:
    spb = 60 / bpm
    return [(k * spb, float(k)) for k in range(int(seconds / spb) + 1)]


def run(path: Path, out: Path) -> dict:
    y = F.load(str(path))
    sr = F.SR
    before = F.measure(y, sr, BPM)
    plan_b, own = T.beat_map(y, sr, BPM)
    sources = {
        "tracker": round(own, 1),
        "tempogram": round(tempogram_tempo(y, sr), 1),
        "length": length_tempo(len(y) / sr, BPM),
    }
    beats = grid_beats(len(y) / sr, BPM) if sources["length"] else plan_b
    plan = T.grid_map(before.starts, beats, BPM)
    variants = {"grid_quantize": T.segment_warp(y, sr, plan, BPM), "slice_shift": T.slice_shift(y, sr, plan, BPM)}
    try:
        import pyworld  # noqa: F401

        variants["world_tuned"] = T.world_tune(y, sr, before.notes, before.tuning_cents)
        variants["rb_tuned"] = T.segment_warp(
            y,
            sr,
            [(0.0, 0.0), (len(y) / sr - 0.01, (len(y) / sr - 0.01) * BPM / 60)],
            BPM,
            pitch=T.pitch_curve(before.notes, before.tuning_cents, len(y), sr),
        )
    except ImportError:
        pass
    spb = 60 / BPM
    expect = [(b - int(plan[0][1])) * spb for _, b in plan] if plan else []
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "clip": path.name,
        "sources": sources,
        "used": "length" if sources["length"] else "tracker",
        "variants": {},
    }
    for name, z in variants.items():
        sf.write(out / f"{name}.wav", z, sr, subtype="PCM_16")
        after = F.measure(z, sr, BPM)
        tuned = name.endswith("tuned")
        report["variants"][name] = V.judge(
            before, after, z, sr, BPM, pitch_fixed=tuned, expected=None if tuned else expect
        )
    (out / "report2.json").write_text(json.dumps(report, indent=1, default=float))
    (out / "markers2.json").write_text(json.dumps({"bpm": BPM, "starts_raw": plan}))
    return report


def main() -> None:
    out = Path(sys.argv[1])
    for p in sys.argv[2:]:
        r = run(Path(p), out / Path(p).stem)
        print(f"\n{r['clip']}  sources {r['sources']} used {r['used']}")
        for name, j in r["variants"].items():
            ok = " ".join(f"{k}:{'ok' if v else ('-' if v is None else 'FAIL')}" for k, v in j["pass"].items())
            print(f"  {name:14} {ok}\n  {'':14} { ({k: v for k, v in j.items() if k != 'pass'}) }", flush=True)


if __name__ == "__main__":
    main()
