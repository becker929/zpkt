"""A collage: sounds placed as audio clips on lanes of the Arrangement, the bed of a Short.

    collage.read(live)                         # tempo, beats_per_bar, has_collage, lanes with their clips, song_beats
    collage.add(live, 5, "/x/pad.wav", 32.0)   # a clip of the file at beat 32 of lane 5 (a track index), unwarped
    collage.move(live, 5, 32.0, 36.5)          # the clip that starts at beat 32 to beat 36.5 (any beat: "smooth")
    collage.move(live, 5, 32.0, 36.0, 6)       # ... onto lane 6
    collage.delete(live, 5, 32.0)
    collage.snapshot(live, [5, 6])             # each lane's clips, enough to make them again
    collage.restore(live, snap)                # the lanes hold exactly those clips again (the app's undo)
    collage.peaks("/x/pad.wav", 256)           # min/max pairs to draw a waveform (offline: no Live)

A collage lane is an audio track inside a group track whose name starts with "Collage" (any case). Its role is its
name without a trailing number: "Synths 2" is a lane of "Synths". Nothing here reads or writes a track outside such
a group, or a monitor track ("mon ..."). Lanes are named by their index among the set's tracks, as the Song's
regions are; a clip by its lane and its start in beats ("5@32"), matched within a millionth of a beat.

Clips on a lane never overlap: an add or a move that would lie over another clip answers {"error", "blocked"} and
changes nothing (Live would cut the clip that was there). A clip of another lane, or no clip at that start, or a
track that is no lane, is a ValueError.

Every function that talks to Live takes the connection (the app hands it in) and makes one call: the code is
zpkt.live.inlive.collage with one line under it. What was measured on Live 12 says so there; what is still taken
on trust is marked GUESS.
Arrangement view only.
"""

from __future__ import annotations

import itertools
import json
import math
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, TypedDict

from zpkt.live.inlive import with_source
from zpkt.live.transport import McpTransport

NEAR = 1e-6  # beats: two starts closer than this are the same clip
PEAKS = 256  # min/max pairs `peaks` gives by default
MAX_PEAKS = 2048
MAX_LANES = 64  # lanes one snapshot takes


class Clip(TypedDict):
    id: str  # "<track index>@<start beat>"
    start: float
    end: float
    name: str
    file: str
    start_marker: float
    end_marker: float
    loop_start: float  # an unwarped clip: seconds into the file where the part that plays starts (Live 12)
    loop_end: float
    gain: float
    warping: bool
    color: str  # "#rrggbb", or ""
    muted: bool


class Lane(TypedDict):
    index: int
    name: str
    role: str
    color: str
    clips: list[Clip]


class Collage(TypedDict):
    tempo: float
    beats_per_bar: float
    has_collage: bool
    lanes: list[Lane]
    song_beats: float


class Blocked(TypedDict):
    error: str
    blocked: list[dict[str, Any]]


class Done(TypedDict):
    clip: Clip


class LaneSnap(TypedDict):
    """A lane as `snapshot` keeps it. Its clips are as Live gives them (colour as a number), for `restore`."""

    index: int
    name: str
    clips: list[dict[str, Any]]


class Restored(TypedDict):
    missing: list[str]


def role_of(name: str) -> str:
    """A lane's role: its name without a trailing number ("Synths 2" is "Synths"), as inlive.collage.role_of."""
    return re.sub(r"\s*\d+\s*$", "", str(name)).strip() or str(name).strip()


def clip_id(index: int, start: float) -> str:
    """A clip's id: its lane and its start, "5@32" or "5@36.125"."""
    return f"{index}@{format(round(start, 6), '.6f').rstrip('0').rstrip('.')}"


def _colour(value: object) -> str:
    return f"#{value & 0xFFFFFF:06x}" if isinstance(value, int) and value else ""


def _clip(index: int, c: Mapping[str, Any]) -> Clip:
    return {
        "id": clip_id(index, float(c["start"])),
        "start": float(c["start"]),
        "end": float(c["end"]),
        "name": str(c["name"]),
        "file": str(c["file"]),
        "start_marker": float(c["start_marker"]),
        "end_marker": float(c["end_marker"]),
        "loop_start": float(c["loop_start"]),
        "loop_end": float(c["loop_end"]),
        "gain": float(c["gain"]),
        "warping": bool(c["warping"]),
        "color": _colour(c["color"]),
        "muted": bool(c["muted"]),
    }


def _run(live: McpTransport, call: str, **args: Any) -> Any:
    """One call to Live: `call`, an expression over the arguments `_a`, with zpkt.live.inlive.collage above it."""
    code = f"import json\n_a = json.loads({json.dumps(args)!r})\nresult = json.dumps({call})"
    return json.loads(live.run(with_source(code, "collage")))


def _index(value: object, what: str = "a lane") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 10_000:
        raise ValueError(f"{what} is a track's index from 0, not {value!r}")
    return value


def _beat(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{what} is a beat, not {value!r}")
    if not 0.0 <= float(value) <= 1e6:
        raise ValueError(f"{what} is a beat from 0, not {value!r}")
    return float(value)


def _answer(did: Mapping[str, Any], index: int) -> Done | Blocked:
    """An answer of a change: the clip as it is now, or the clips in the way; a refusal of another kind raises."""
    if "error" in did:
        if did.get("why") == "blocked":
            return {"error": str(did["error"]), "blocked": list(did["blocked"])}
        raise ValueError(str(did["error"]))
    return {"clip": _clip(index, did["clip"])}


def read(live: McpTransport) -> Collage:
    """The collage as Live has it: tempo, beats per bar, whether the set has a Collage group, its lanes (index,
    name, role, colour) with their audio clips in beats, and how long the song is in beats. One call."""
    found = _run(live, "collage_look(song)")
    lanes: list[Lane] = [
        {
            "index": int(lane["index"]),
            "name": str(lane["name"]),
            "role": str(lane["role"]),
            "color": str(lane["color"]),
            "clips": [_clip(int(lane["index"]), c) for c in lane["clips"]],
        }
        for lane in found["lanes"]
    ]
    return {
        "tempo": float(found["tempo"]),
        "beats_per_bar": float(found["beats_per_bar"]),
        "has_collage": bool(found["has_collage"]),
        "lanes": lanes,
        "song_beats": float(found["song_beats"]),
    }


def add(
    live: McpTransport, track: int, file: str | os.PathLike[str], at: float, length: float, name: str = ""
) -> Done | Blocked:
    """A clip of `file` at beat `at` on lane `track`, warping off (the sounds are rendered at the song's tempo),
    named `name`. `length` is the file's length in beats at the song's tempo (seconds * tempo / 60): the lane is
    checked for clips in the way with it before anything is made. One call."""
    did = _run(
        live,
        "clip_add(song, **_a)",
        index=_index(track),
        file=str(file),
        at=_beat(at, "where the clip goes"),
        length=max(NEAR, _beat(length, "the clip's length")),
        name=str(name)[:80],
    )
    return _answer(did, int(track))


def move(live: McpTransport, track: int, start: float, to: float, to_track: int | None = None) -> Done | Blocked:
    """Move the clip that starts at beat `start` on lane `track` to beat `to`, on lane `to_track` (None: the same
    lane). The clip keeps its length, file, markers, gain, warping, name, colour and mute. One call."""
    dest = _index(track if to_track is None else to_track)
    did = _run(
        live,
        "clip_move(song, **_a)",
        index=_index(track),
        start=_beat(start, "the clip's start"),
        to=_beat(to, "where the clip goes"),
        to_index=dest,
    )
    return _answer(did, dest)


def delete(live: McpTransport, track: int, start: float) -> Clip:
    """Delete the clip that starts at beat `start` on lane `track`; what it was comes back. One call."""
    did = _run(live, "clip_delete(song, **_a)", index=_index(track), start=_beat(start, "the clip's start"))
    if "error" in did:
        raise ValueError(str(did["error"]))
    return _clip(int(track), did["clip"])


def snapshot(live: McpTransport, tracks: Iterable[int]) -> list[LaneSnap]:
    """Each listed lane's name and audio clips, with everything `restore` needs to make them again. A track that is
    no lane is left out. One call."""
    indexes = sorted({_index(t) for t in tracks})
    if len(indexes) > MAX_LANES:
        raise ValueError(f"at most {MAX_LANES} lanes in one snapshot")
    found = _run(live, "lanes_snapshot(song, _a['indexes'])", indexes=indexes)
    return [{"index": int(s["index"]), "name": str(s["name"]), "clips": list(s["clips"])} for s in found]


def restore(live: McpTransport, snap: Sequence[Mapping[str, Any]]) -> Restored:
    """Make each lane of `snap` (as `snapshot` gave it) hold exactly its clips again: a clip that is where the
    snapshot has it stays, the others go, the missing ones are made. "missing" names the lanes that are gone (by
    index and name). One call."""
    lanes = [{"index": _index(s["index"]), "name": str(s["name"]), "clips": list(s["clips"])} for s in snap]
    found = _run(live, "lanes_restore(song, _a['snapshot'])", snapshot=lanes)
    return {"missing": [str(m) for m in found["missing"]]}


# ---- waveforms, offline ------------------------------------------------------------------------------------------

_PEAKS: dict[tuple[str, int, int], list[list[float]]] = {}


def peaks(file: str | os.PathLike[str], n: int = PEAKS) -> list[list[float]]:
    """`n` [min, max] pairs across the file (its channels mixed), from -1 to 1, rounded to 3 places: enough to draw
    its waveform. Kept by path, modification time and `n`. No Live: the file is read here."""
    import numpy as np
    import soundfile as sf

    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_PEAKS:
        raise ValueError(f"n is 1 to {MAX_PEAKS}, not {n!r}")
    path = Path(file)
    key = (str(path), path.stat().st_mtime_ns, n)
    if key in _PEAKS:
        return _PEAKS[key]
    data, _ = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1) if len(data) else np.zeros(1, dtype="float32")
    edges = np.linspace(0, len(mono), n + 1).astype(int)
    out: list[list[float]] = []
    for a, b in itertools.pairwise(edges):
        part = mono[a : max(b, a + 1)] if a < len(mono) else mono[-1:]
        out.append([round(float(part.min()), 3), round(float(part.max()), 3)])
    if len(_PEAKS) > 512:
        _PEAKS.clear()
    _PEAKS[key] = out
    return out
