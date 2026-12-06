"""Spike: put played-live tray clips on a 153 BPM grid (and in tune) by several tools, and judge each by the same facts.

    python -m timeline.spike OUT_DIR CLIP.wav [CLIP.wav ...]   (from contrib/humming, with zpkt's .venv)

For each clip it writes, to OUT_DIR/<clip>/: the variants as 16-bit WAVs, `report.json` (facts before, each
variant's judgement) and `markers.json` (the beat plan as Live warp markers, for the Live half of the spike).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

from timeline import features as F
from timeline import transforms as T
from timeline import validate as V

BPM = 153.0


def run(path: Path, out: Path) -> dict:
    y = F.load(str(path))
    sr = F.SR
    before = F.measure(y, sr, BPM)
    plan_b, own = T.beat_map(y, sr, BPM)
    plan_s = T.grid_map(before.starts, plan_b, BPM)
    pitch = T.pitch_curve(before.notes, before.tuning_cents, len(y), sr)
    variants = {
        "beat_warp": T.segment_warp(y, sr, plan_b, BPM),
        "start_quantize": T.segment_warp(y, sr, plan_s, BPM),
        "start_quantize_tuned": T.segment_warp(y, sr, plan_s, BPM, pitch=pitch),
        "curve_warp_tuned": T.offline_warp(y, sr, plan_b, BPM, pitch=pitch),
    }
    if plan_b:
        ratio = BPM / own
        vs = T.varispeed(y, sr, ratio)
        variants["varispeed_control"] = vs[int(plan_b[0][0] / ratio * sr) :]
    out.mkdir(parents=True, exist_ok=True)
    sf.write(out / "original.wav", y, sr, subtype="PCM_16")
    spb = 60.0 / BPM
    expect = {
        "beat_warp": [(b - int(plan_b[0][1])) * spb for _, b in plan_b] if plan_b else [],
        "start_quantize": [(b - int(plan_s[0][1])) * spb for _, b in plan_s] if plan_s else [],
    }
    expect["start_quantize_tuned"] = expect["start_quantize"]
    report = {"clip": path.name, "own_bpm": round(own, 1), "before": _brief(before), "variants": {}}
    for name, z in variants.items():
        sf.write(out / f"{name}.wav", z, sr, subtype="PCM_16")
        after = F.measure(z, sr, BPM)
        report["variants"][name] = V.judge(
            before, after, z, sr, BPM, pitch_fixed=name.endswith("tuned"), expected=expect.get(name)
        )
    (out / "report.json").write_text(json.dumps(report, indent=1, default=float))
    (out / "markers.json").write_text(
        json.dumps({"bpm": BPM, "beat": T.live_markers(plan_b), "starts": T.live_markers(plan_s), "starts_raw": plan_s})
    )
    return report


def _brief(f: F.Facts) -> dict:
    return {
        "seconds": round(f.seconds, 2),
        "starts": len(f.starts),
        "dev_ms_on_153": round(f.timing_error_ms()["mean"], 1),
        "notes": len(f.notes),
        "cents": round(f.pitch_error_cents()["mean"], 1),
        "tuning": round(f.tuning_cents, 1),
        "key": f"{f.key} ({f.key_strength:.2f})",
        "tempo": round(f.tempo_tracked, 1),
    }


def main() -> None:
    out = Path(sys.argv[1])
    for p in sys.argv[2:]:
        r = run(Path(p), out / Path(p).stem)
        print(f"\n{r['clip']}  own {r['own_bpm']} BPM  before {r['before']}")
        for name, j in r["variants"].items():
            ok = " ".join(f"{k}:{'ok' if v else ('-' if v is None else 'FAIL')}" for k, v in j["pass"].items())
            nums = {k: v for k, v in j.items() if k != "pass"}
            print(f"  {name:18} {ok}\n  {'':18} {nums}")
    np.seterr(all="ignore")


if __name__ == "__main__":
    main()
