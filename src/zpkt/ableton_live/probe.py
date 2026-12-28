"""Probes of Live's sound: does Live think it is making sound, as numbers.

`meters` reads the output meters of Main and of the tracks asked for (the peak the mixer's meters show, 0 to 1,
where 1 is full scale) with the transport's state, in one call; `listen` reads them a few times over a stretch and
keeps the highest, since a meter is a moment. `hold` and `put_back` keep and restore the transport (playing or not,
the playhead, the loop) around a check, and `loop_play` plays a stretch round. `free_lane` finds a collage lane with
nothing at a place, where a check can put its test tone (zpkt.ableton_live.collage.add) without touching a clip.

Every function takes the connection the app hands in and makes one call to Live, except `listen`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from itertools import pairwise
from typing import Any, TypedDict

from zpkt.ableton_live.transport import McpTransport


class Meter(TypedDict):
    index: int  # -1: Main
    name: str
    left: float
    right: float
    mute: bool
    solo: bool


class Meters(TypedDict):
    playing: bool
    pos: float
    main: Meter
    tracks: list[Meter]
    main_devices: list[str]


class Held(TypedDict):
    playing: bool
    pos: float
    loop: bool
    loop_start: float
    loop_length: float
    start_time: float


# What Live's meters say for a sine of a known peak, measured on Live 12.2 (3 December 2026) with tones of 400 Hz on
# an audio track at 0 dB: (the meter's 0..1, the peak in dBFS). The scale is the drawn meter's, not amplitude: even
# steps of dB below -18, and squeezed above it, so a reading near the top is only good to a decibel or two.
METER_DB = (
    (0.2393, -60.0),
    (0.3700, -50.0),
    (0.5001, -40.0),
    (0.6312, -30.0),
    (0.7090, -24.0),
    (0.7840, -18.0),
    (0.8491, -12.0),
    (0.8797, -8.0),
    (0.8897, -6.0),
    (0.8985, -3.0),
    (0.9018, 0.0),
)


def db(level: float) -> float:
    """A meter's 0..1 as dBFS, by the measured table (between its points, a straight line); -120 for nothing and
    for anything under the table, 0 at its top and above."""
    if level < METER_DB[0][0] / 2:
        return -120.0
    if level <= METER_DB[0][0]:
        return METER_DB[0][1]
    for (a, da), (b, dbb) in pairwise(METER_DB):
        if level <= b:
            return round(da + (dbb - da) * (level - a) / (b - a), 1)
    return 0.0


def _run(live: McpTransport, body: str, **args: Any) -> Any:
    return json.loads(
        live.run(f"import json\n_a = json.loads({json.dumps(args)!r})\n{body}\nresult = json.dumps(result)")
    )


_METERS = """
def _m(i, t):
    main = i < 0  # Main has no mute and no solo: asking raises
    return {"index": i, "name": t.name, "left": float(t.output_meter_left), "right": float(t.output_meter_right),
            "mute": False if main else bool(t.mute), "solo": False if main else bool(t.solo)}
_ts = list(song.tracks)
result = {"playing": bool(song.is_playing), "pos": float(song.current_song_time), "main": _m(-1, song.master_track),
          "tracks": [_m(i, _ts[i]) for i in _a["tracks"] if 0 <= i < len(_ts)],
          "main_devices": [d.name for d in song.master_track.devices]}
"""


def meters(live: McpTransport, tracks: Sequence[int] = ()) -> Meters:
    """Main's meter, the meters of `tracks` (indexes among the set's tracks) and the transport, as they are now."""
    found: Meters = _run(live, _METERS, tracks=[int(i) for i in tracks])
    return found


def listen(live: McpTransport, tracks: Sequence[int] = (), seconds: float = 2.0, every: float = 0.25) -> Meters:
    """The highest each meter showed over `seconds`, read every `every` seconds. "playing" is whether Live played at
    every read, and "pos" is the last playhead."""
    best: Meters | None = None
    until = time.monotonic() + seconds
    while True:
        now = meters(live, tracks)
        if best is None:
            best = now
        else:
            best["playing"] = best["playing"] and now["playing"]
            best["pos"] = now["pos"]
            for mine, theirs in zip([best["main"], *best["tracks"]], [now["main"], *now["tracks"]], strict=True):
                mine["left"], mine["right"] = max(mine["left"], theirs["left"]), max(mine["right"], theirs["right"])
        if time.monotonic() >= until:
            return best
        time.sleep(every)


def hold(live: McpTransport) -> Held:
    """The transport as it is, for `put_back`."""
    held: Held = _run(
        live,
        'result = {"playing": bool(song.is_playing), "pos": float(song.current_song_time), "loop": bool(song.loop),'
        ' "loop_start": float(song.loop_start), "loop_length": float(song.loop_length),'
        ' "start_time": float(song.start_time)}',
    )
    return held


_LOOP_PLAY = """
song.stop_playing()
song.loop = False
song.loop_start = min(song.loop_start, _a["start"])
song.loop_length = _a["length"]
song.loop_start = _a["start"]
song.loop = True
song.start_time = _a["start"]
song.current_song_time = _a["start"]
song.start_playing()
result = True
"""


def loop_play(live: McpTransport, start: float, length: float) -> None:
    """Play beats `start` to `start + length` round, from `start`."""
    _run(live, _LOOP_PLAY, start=float(start), length=float(length))


_PUT_BACK = """
song.stop_playing()
h = _a["held"]
song.loop = False
song.loop_start = min(song.loop_start, h["loop_start"])
song.loop_length = h["loop_length"]
song.loop_start = h["loop_start"]
song.loop = h["loop"]
song.start_time = h["start_time"]
song.current_song_time = h["pos"]
if h["playing"]:
    song.continue_playing()
result = True
"""


def put_back(live: McpTransport, held: Held) -> None:
    """The transport as `hold` found it. A song that was playing plays on from where it was."""
    _run(live, _PUT_BACK, held=dict(held))


_FREE = """
result = None
_end = _a["at"] + _a["length"]
for i, t in enumerate(song.tracks):
    g = t.group_track
    if g is None or not g.name.startswith("Collage") or not t.has_audio_input or t.is_foldable:
        continue
    if t.mute or g.mute:
        continue
    if all(c.end_time <= _a["at"] or c.start_time >= _end for c in t.arrangement_clips):
        result = {"index": i, "name": t.name}
        break
"""


def free_lane(live: McpTransport, at: float, length: float) -> dict[str, Any] | None:
    """The first collage lane (an audio track in a group named "Collage...") that is not muted and has no clip in
    beats `at` to `at + length`: {"index", "name"}, or None."""
    found: dict[str, Any] | None = _run(live, _FREE, at=float(at), length=float(length))
    return found
