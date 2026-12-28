"""Bounce HW002's loops from Live: one Main export per solo state, to DATA/raw/stems.

Each state solos one or more tracks, so the file is what the set plays when only they sound: through their own
devices, their group's devices and Main. Run from zpkt.ableton_live' environment, one state at a time or all:

    uv run python contrib/arranger/bounce.py [state ...]

Exports go through zpkt.ableton_live.ops (menu clicks and accessibility, no keystrokes: a macOS
permission prompt on screen takes every key). Stops at the first surprise.
"""

from __future__ import annotations

import sys
import time
from typing import Any

import hw002

OUT = hw002.DATA / "raw"

SONG = (0.0, 720.0)  # beats: the 176 bars and a 4-bar tail
BREAK = (320.0, 80.0)  # the break (bars 81-96) and a 4-bar tail
# state -> (track indices soloed, (start beat, length in beats)); no solo = the mix
STATES: dict[str, tuple[tuple[int, ...], tuple[float, float]]] = {
    "mix": ((), SONG),
    "kick-rumble": ((2, 3), SONG),
    "kick": ((2,), SONG),
    "rumble": ((3,), SONG),
    "crash": ((5,), SONG),
    "perc1": ((6,), SONG),
    "perc2": ((7,), SONG),
    "splash": ((9,), SONG),
    "chord": ((11,), SONG),
    "break": ((13, 14, 15, 16, 17), BREAK),
    "break-hit": ((13,), BREAK),
    "break-stab": ((14,), BREAK),
    "break-horn": ((15,), BREAK),
    "break-chop": ((16,), BREAK),
    "break-beatbox": ((17,), BREAK),
}
# one drum-rack pad alone: state -> (track index, chain index in its Drum Rack). The hat layers.
PADS = {
    "p1-oh": (6, 0),
    "p1-ch": (6, 1),
    "p1-rd": (6, 2),
    "p1-oh66": (6, 3),
    "p2-rd2": (7, 0),
    "p2-rd1": (7, 1),
    "p2-oh": (7, 3),
    "p2-ch27": (7, 4),
    "p2-ch1": (7, 5),  # chain 2, "OH layer", is muted in the set
}
STATES.update({name: ((track,), SONG) for name, (track, _) in PADS.items()})


def solo_chain(live: Any, track: int | None, chain: int | None) -> None:
    """Solo one chain of a track's Drum Rack, or clear every chain solo on the racks in PADS."""
    for t in sorted({t for t, _ in PADS.values()}):
        want = chain if t == track else None
        live.run(
            f"for i, c in enumerate(song.tracks[{t}].devices[0].chains):\n    c.solo = i == {want!r}\nresult = 'ok'"
        )
        time.sleep(0.2)
        got = live.run(f"result = [i for i, c in enumerate(song.tracks[{t}].devices[0].chains) if c.solo]")
        if list(got) != ([] if want is None else [want]):
            sys.exit(f"STOP: track {t} has chains {got} soloed, wanted {want}")


def solo(live: Any, indices: tuple[int, ...]) -> None:
    """Solo exactly these tracks (none: clear every solo), and check."""
    wanted = repr(set(indices)) if indices else "()"
    live.run(f"for i, t in enumerate(song.tracks):\n    t.solo = i in {wanted}\nresult = 'ok'")
    time.sleep(0.3)
    got = tuple(live.run("result = [i for i, t in enumerate(song.tracks) if t.solo]"))
    if got != tuple(indices):
        sys.exit(f"STOP: soloed {got}, wanted {indices}")


def main(names: list[str]) -> None:
    unknown = [n for n in names if n not in STATES]
    if unknown:
        sys.exit(f"no such state {unknown}; states: {', '.join(STATES)}")
    live = hw002.live_ops(OUT, renders=OUT)
    for name in names or list(STATES):
        indices, (start, length) = STATES[name]
        out = OUT / "stems" / f"{name}.wav"
        if out.exists():
            print(f"{name}: already there", flush=True)
            continue
        hw002.stop_unless_front(live, f"bounce {name}", hw002.LOOPS_SET)
        solo(live, indices)
        solo_chain(live, *PADS.get(name, (None, None)))
        t0 = time.time()
        live.export(out, start, length, bits=24, timeout_s=600)
        print(f"{name}: {out.stat().st_size / 1e6:.1f} MB in {time.time() - t0:.0f} s", flush=True)
    solo(live, ())
    solo_chain(live, None, None)


if __name__ == "__main__":
    main(sys.argv[1:])
