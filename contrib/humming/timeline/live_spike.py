"""The Live half of the spike: the same plans as Live warp markers, rendered by Live, judged by the same facts.

    python -m timeline.live_spike SPIKE_DIR CLIP.wav [CLIP.wav ...]   (Live open on a lab_ set, the app running)

For each clip and each warp mode it puts the clip on the lab set's 3-Audio track at a bar, warps it with the
markers `spike.py` wrote (SPIKE_DIR/<clip>/markers.json, the grid plan), exports that track over the clip's span
and judges the file like the offline variants. Writes SPIKE_DIR/<clip>/live_<mode>.wav and adds to report.json.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

from timeline import features as F
from timeline import validate as V
from zpkt.ableton_live import bounce
from zpkt.ableton_live.app_transport import AppTransport, make_client

BPM = 153.0
AT = 16.0  # the clip's place in the arrangement, beats (bar 5)
MODES = {"complex": 4, "complex_pro": 6}
TRACK = 2  # the lab set's third track (Live names it after the clip it holds)

PUT = """import Live
t = list(song.tracks)[{track}]
for c in list(t.arrangement_clips):
    t.delete_clip(c)
song.tempo = {bpm}
c = t.create_audio_clip({path!r}, {at})
c.warping = True
c.warp_mode = {mode}
for m in list(c.warp_markers)[1:]:
    try:
        c.remove_warp_marker(m.beat_time)
    except Exception:
        pass  # Live keeps a marker just after the first that it will not delete
for s, b in {markers!r}:
    c.add_warp_marker(Live.Clip.WarpMarker(s, b))
result = [c.start_time, c.end_time, c.start_marker, len(list(c.warp_markers)), [[w.sample_time, w.beat_time] for w in list(c.warp_markers)][:4]]"""


def main() -> None:
    root = Path(sys.argv[1])
    live = AppTransport(client=make_client("cli"))
    spb = 60.0 / BPM
    for p in map(Path, sys.argv[2:]):
        d = root / p.stem
        plan = json.loads((d / "markers.json").read_text())["starts_raw"]
        # Live keeps its first marker at (0 s, beat 0): the plan's beats move so sample 0 is beat 0 at the first
        # segment's speed, and the clip goes where its anchors fall on the arrangement's sixteenths
        (s0, b0), (s1, b1) = plan[0], plan[1]
        slope = (b1 - b0) / (s1 - s0)
        markers = [(round(s, 6), round(s0 * slope + (b - b0), 6)) for s, b in plan]
        at = AT + (b0 - math.floor(b0)) - s0 * slope
        y = F.load(str(p))
        before = F.measure(y, F.SR, BPM)
        report = json.loads((d / "report.json").read_text())
        expected = [(b - math.floor(b0)) * spb for _, b in plan]
        for name, mode in MODES.items():
            got = live.run(PUT.format(track=TRACK, bpm=BPM, path=str(p), at=at, mode=mode, markers=markers))
            end = float(got[1])
            out = d / f"live_{name}.wav"
            out.unlink(missing_ok=True)
            name_now = live.run(f"result = list(song.tracks)[{TRACK}].name")
            bounce.bounce(live, out, AT, end - AT, track=name_now)  # from the beat the first anchor's bar starts on
            z = F.load(str(out))
            after = F.measure(z, F.SR, BPM)
            j = V.judge(before, after, z, F.SR, BPM, pitch_fixed=False, expected=expected)
            report["variants"][f"live_{name}"] = j
            ok = " ".join(f"{k}:{'ok' if v else ('-' if v is None else 'FAIL')}" for k, v in j["pass"].items())
            print(
                f"{p.stem[:20]:20} live_{name:12} markers {got[3]} | {ok}\n   { ({k: v for k, v in j.items() if k != 'pass'}) }"
            )
        (d / "report.json").write_text(json.dumps(report, indent=1, default=float))
    np.seterr(all="ignore")


if __name__ == "__main__":
    main()
