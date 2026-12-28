"""A collage: sounds placed as audio clips on lanes of the Arrangement, the bed of a Short.

    collage.read(live)                         # tempo, beats_per_bar, has_collage, lanes with their clips, song_beats
    collage.add(live, 5, "/x/pad.wav", 32.0)   # a clip of the file at beat 32 of lane 5 (a track index), unwarped
    collage.move(live, 5, 32.0, 36.5)          # the clip that starts at beat 32 to beat 36.5 (any beat: "smooth")
    collage.move(live, 5, 32.0, 36.0, 6)       # ... onto lane 6
    collage.delete(live, 5, 32.0)
    collage.swap(live, 5, 32.0, cut, 33.0, 2.0)   # an edit: the clip plays the file `cut` now, from beat 33
    collage.set_gain(live, 5, 32.0, -3.0)      # its gain in dB (Live's own clip gain)
    collage.split(live, 5, 32.0, 34.0, left, right)  # two clips of two files, cut at beat 34
    collage.put_lane(live, 5, pieces)          # the lane holds exactly these clips (zpkt.ableton_live.lane.plan's)
    collage.duplicate(live, 5, 32.0)           # a copy right after it (on lane 6: duplicate(live, 5, 32.0, 6))
    collage.fx_device(live, 5, "Reverb")       # the lane's name, chain and its Reverb's parameters, for a move
    collage.prepare(src, folder, 0.5, 1.5, 0.1, 0.2)  # the file an edited clip plays: cut, faded (offline: no Live)
    collage.edit_of(file, folder)              # what a clip's file is cut from: source, in, out, fades, reversed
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

An edit never trims a clip in Live: a clip always plays a whole file, unwarped, and an edited clip plays a file of
its own that `prepare` cut from the source (content-addressed, with a sidecar that says how it was cut). The LOM has
no clip fades and no automation for arrangement clips, and Live 12 crashed after a native trim (3 December 2026).

Every function that talks to Live takes the connection (the app hands it in) and makes one call: the code is
zpkt.ableton_live.inlive.collage with one line under it. What was measured on Live 12 says so there; what is still taken
on trust is marked GUESS.
Arrangement view only.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import math
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, NotRequired, TypedDict, cast

from zpkt.ableton_live.inlive import with_source
from zpkt.ableton_live.transport import McpTransport

NEAR = 1e-6  # beats: two starts closer than this are the same clip
PEAKS = 256  # min/max pairs `peaks` gives by default
MAX_PEAKS = 2048
MAX_LANES = 64  # lanes one snapshot takes
# Live's warp modes by name (Clip.warp_mode; Live 12's available_warp_modes for an audio clip, measured)
WARP_MODES = {"beats": 0, "tones": 1, "texture": 2, "repitch": 3, "complex": 4, "pro": 6}
MODE_NAMES = {v: k for k, v in WARP_MODES.items()}
BPM = (20.0, 999.0)  # the tempos a sound can be warped as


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
    gain_db: float | None  # as Live shows it; None: -inf
    warping: bool
    bpm: float | None  # a warped clip: the tempo it takes its sound to have (it plays song tempo / bpm as fast)
    warp_mode: str  # Live's warp mode, by name (WARP_MODES)
    midi: NotRequired[bool]  # a MIDI lane's clip: no file; its notes say what it plays
    notes: NotRequired[list[list[Any]]]  # [pitch, beat into the clip, duration, velocity, mute]
    seconds: float | None  # the whole file
    color: str  # "#rrggbb", or ""
    muted: bool


class Lane(TypedDict):
    index: int
    name: str
    role: str
    color: str
    midi: bool  # a MIDI track: its clips are notes (inlive.collage.midi_info)
    clips: list[Clip]
    devices: dict[str, Any]  # the devices `read` was asked for: {name: {"on", "params": {name: {...}}}}


class Changed(TypedDict):
    """A change that brings its own undo: the clip as it is now, and the lanes it touched before and after."""

    clip: Clip
    before: list[LaneSnap]
    after: list[LaneSnap]


class Collage(TypedDict):
    tempo: float
    beats_per_bar: float
    has_collage: bool
    lanes: list[Lane]
    song_beats: float
    metronome: bool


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
    lost: list[str]


def role_of(name: str) -> str:
    """A lane's role: its name without a trailing number ("Synths 2" is "Synths"), as inlive.collage.role_of."""
    return re.sub(r"\s*\d+\s*$", "", str(name)).strip() or str(name).strip()


def clip_id(index: int, start: float) -> str:
    """A clip's id: its lane and its start, "5@32" or "5@36.125"."""
    return f"{index}@{format(round(start, 6), '.6f').rstrip('0').rstrip('.')}"


def _colour(value: object) -> str:
    return f"#{value & 0xFFFFFF:06x}" if isinstance(value, int) and value else ""


def _clip(index: int, c: Mapping[str, Any]) -> Clip:
    if c.get("midi"):  # a MIDI lane's clip: its notes, and the audio fields as a clip that plays no file has them
        return {
            "id": clip_id(index, float(c["start"])),
            "start": float(c["start"]),
            "end": float(c["end"]),
            "name": str(c["name"]),
            "file": "",
            "start_marker": 0.0,
            "end_marker": float(c["end"]) - float(c["start"]),
            "loop_start": 0.0,
            "loop_end": float(c["end"]) - float(c["start"]),
            "gain": 0.4,
            "gain_db": 0.0,
            "warping": False,
            "bpm": None,
            "warp_mode": "beats",
            "seconds": None,
            "color": _colour(c["color"]),
            "muted": bool(c["muted"]),
            "midi": True,
            "notes": [list(n) for n in c.get("notes") or []],
        }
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
        "gain_db": None if c.get("gain_db") is None else float(c["gain_db"]),
        "warping": bool(c["warping"]),
        "bpm": None if c.get("bpm") is None else float(c["bpm"]),
        "warp_mode": MODE_NAMES.get(int(c.get("warp_mode") or 0), "beats"),
        "seconds": None if c.get("seconds") is None else float(c["seconds"]),
        "color": _colour(c["color"]),
        "muted": bool(c["muted"]),
    }


def _run(live: McpTransport, call: str, **args: Any) -> Any:
    """One call to Live: `call`, an expression over the arguments `_a`, with zpkt.ableton_live.inlive.collage above it."""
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


def read(live: McpTransport, fx: Mapping[str, Sequence[str]] | None = None) -> Collage:
    """The collage as Live has it: tempo, beats per bar, whether the set has a collage (a lane or a Collage group), its lanes (index,
    name, role, colour) with their audio clips in beats, and how long the song is in beats. `fx` ({device name:
    [parameter names]}) asks for each lane's first device of those names too ("devices": its switch and those
    parameters' raw value, range, shown text and items). One call."""
    found = _run(live, "collage_look(song, _a['fx'])", fx={str(k): [str(n) for n in v] for k, v in (fx or {}).items()})
    lanes: list[Lane] = [
        {
            "index": int(lane["index"]),
            "name": str(lane["name"]),
            "role": str(lane["role"]),
            "color": str(lane["color"]),
            "midi": bool(lane.get("midi")),
            "clips": [_clip(int(lane["index"]), c) for c in lane["clips"]],
            "devices": dict(lane.get("devices") or {}),
        }
        for lane in found["lanes"]
    ]
    return {
        "tempo": float(found["tempo"]),
        "beats_per_bar": float(found["beats_per_bar"]),
        "has_collage": bool(found["has_collage"]),
        "lanes": lanes,
        "song_beats": float(found["song_beats"]),
        "metronome": bool(found.get("metronome", False)),
    }


def lane_indexes(live: McpTransport) -> list[int]:
    """The indexes of the set's collage lanes, the tracks the lane editor can edit. One short call."""
    return [int(i) for i in _run(live, "lane_indexes(song)")]


def metronome(live: McpTransport, on: bool) -> bool:
    """Switch Live's metronome; how it stands after. One call."""
    return bool(_run(live, "metronome(song, _a['on'])", on=bool(on))["metronome"])


def warp(
    live: McpTransport,
    track: int,
    start: float,
    *,
    on: bool | None = None,
    bpm: float | None = None,
    mode: str | None = None,
    expect: str = "",
) -> Changed | Blocked:
    """Warp the clip that starts at `start` on lane `track` with Live's own warping, or take the warp off.
    `bpm` is the tempo of the sound: the clip becomes file seconds * bpm / 60 beats long, so a sound of that tempo
    plays in time with the song. `on` False unwarps; `on` True alone warps without changing how it plays. `mode`
    is one of WARP_MODES. A clip that would grow over another comes back as Blocked. One call."""
    if bpm is not None and (isinstance(bpm, bool) or not isinstance(bpm, int | float) or not BPM[0] <= bpm <= BPM[1]):
        raise ValueError(f"a tempo is {BPM[0]:g} to {BPM[1]:g} BPM, not {bpm!r}")
    if mode is not None and mode not in WARP_MODES:
        raise ValueError(f"a warp mode is one of {', '.join(WARP_MODES)}, not {mode!r}")
    did = _run(
        live,
        "clip_warp(song, **_a)",
        index=_index(track),
        start=_beat(start, "the clip's start"),
        on=None if on is None else bool(on),
        bpm=None if bpm is None else float(bpm),
        mode=None if mode is None else WARP_MODES[mode],
        expect=str(expect),
    )
    return _changed(did, int(track))


def markers(
    live: McpTransport,
    track: int,
    start: float,
    put: Sequence[Sequence[float]] | None,
    *,
    mode: int | None = None,
    expect: str = "",
    fine: float | None = None,
) -> dict[str, Any]:
    """Put warp markers ([[source seconds, clip beat], ...]; the first moves the clip's own first marker) on the clip
    at `start` of audio track `track` (any audio track), warping it first when it is not (made anew, no question
    asked); `put` None unwarps it. `fine`: its detune in cents (Live's clip Detune). {"clip", "before" (clip_info), "markers"}. One call."""
    did = _run(
        live,
        "clip_markers(song, **_a)",
        index=_index(track, "a track"),
        start=_beat(start, "the clip's start"),
        markers=None if put is None else [[float(s), float(b)] for s, b in put],
        mode=None if mode is None else int(mode),
        expect=str(expect),
        fine=None if fine is None else float(fine),
    )
    if "error" in did:
        if did.get("why") == "stale":
            raise Stale(str(did["error"]))
        raise ValueError(str(did["error"]))
    return dict(did)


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
    if dest == _index(track) and abs(float(to) - float(start)) < 1e-9:  # already there: Live is left alone (its
        # copy-then-delete would lay the clip over itself)
        lanes = snapshot(live, [track])
        here = next((c for s in lanes for c in s["clips"] if abs(float(c["start"]) - float(start)) < 1e-6), None)
        if here is None:
            raise ValueError(f"no clip starts at beat {float(start):g}")
        return {"clip": _clip(dest, here)}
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
    return {"missing": [str(m) for m in found["missing"]], "lost": [str(m) for m in found.get("lost") or []]}


def _changed(did: Mapping[str, Any], index: int) -> Changed | Blocked:
    """An answer of a change that brings its lanes: as `_answer`, with "before" and "after"."""
    if "error" in did:
        if did.get("why") == "blocked":
            return {"error": str(did["error"]), "blocked": list(did["blocked"])}
        if did.get("why") == "stale":
            raise Stale(str(did["error"]))
        if "before" in did:  # Live refused partway and the lane is not as it was
            raise HalfDone(str(did["error"]), list(did["before"]), list(did["after"]))
        raise ValueError(str(did["error"]))
    return {"clip": _clip(index, did["clip"]), "before": list(did["before"]), "after": list(did["after"])}


class Stale(ValueError):
    """The clip plays another file than the asker thought: read the lanes again."""


def swap(
    live: McpTransport,
    track: int,
    start: float,
    file: str | os.PathLike[str],
    to: float,
    length: float,
    expect: str = "",
    gain_db: float | None = None,
) -> Changed | Blocked:
    """An edit: the clip that starts at `start` on lane `track` goes, and a clip of the whole of `file` comes at
    beat `to`, unwarped, with the old one's name, colour, mute and gain (`gain_db`: that gain instead). `length`
    is the file's length in beats: what is in the way of it refuses the edit and nothing changes. `expect` is the
    file the clip should be playing now (Stale when it plays another). One call; the lane before and after comes
    back."""
    did = _run(
        live,
        "clip_swap(song, **_a)",
        index=_index(track),
        start=_beat(start, "the clip's start"),
        file=str(file),
        to=_beat(to, "where the clip goes"),
        length=max(NEAR, _beat(length, "the clip's length")),
        expect=str(expect),
        gain_db=None if gain_db is None else _db(gain_db),
    )
    return _changed(did, int(track))


def _db(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"a gain is a number of decibels, not {value!r}")
    if not GAIN_DB[0] <= float(value) <= GAIN_DB[1]:
        raise ValueError(f"a gain is {GAIN_DB[0]:g} to +{GAIN_DB[1]:g} dB, not {value!r}")
    return float(value)


def set_gain(live: McpTransport, track: int, start: float, gain_db: float, expect: str = "") -> Changed:
    """Set the gain of the clip that starts at `start` on lane `track`, in decibels (Live's own clip gain, as its
    clip view shows it). One call."""
    did = _run(
        live,
        "clip_gain(song, **_a)",
        index=_index(track),
        start=_beat(start, "the clip's start"),
        gain_db=_db(gain_db),
        expect=str(expect),
    )
    return cast(Changed, _changed(did, int(track)))


class HalfDone(ValueError):
    """Live refused a lane's clips partway and the lane could not be put back: `before` and `after` are its snapshots,
    so the caller can keep a History row whose undo puts it back."""

    def __init__(self, message: str, before: list[LaneSnap], after: list[LaneSnap]):
        super().__init__(message)
        self.before, self.after = before, after


def put_lane(live: McpTransport, track: int, pieces: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Make lane `track` hold exactly `pieces` (zpkt.ableton_live.lane.plan: the clips that play its regions, none over
    another): the clips already right stay, the others go, the missing are made. {"before", "after"}: the lane, for
    undo. One call."""
    keys = ("file", "start", "gain_db", "warping", "bpm", "warp_mode", "name", "color", "muted")
    midi = (
        "start",
        "end",
        "notes",
        "name",
        "color",
        "muted",
    )  # a MIDI lane's pieces (zpkt.ableton_live.lane.midi_plan)
    sent = [{k: p[k] for k in (midi if p.get("midi") else keys)} for p in pieces]
    did = _run(live, "lane_put(song, **_a)", index=_index(track), pieces=sent)
    if "error" in did and "before" in did:  # as in _changed
        raise HalfDone(str(did["error"]), list(did["before"]), list(did["after"]))
    if "error" in did:
        raise ValueError(str(did["error"]))
    return {"before": list(did["before"]), "after": list(did["after"])}


def split(
    live: McpTransport,
    track: int,
    start: float,
    at: float,
    left: str | os.PathLike[str],
    right: str | os.PathLike[str],
    expect: str = "",
) -> Changed:
    """Cut the clip that starts at `start` on lane `track` in two at beat `at`: it goes, a clip of the file `left`
    comes at `start` and one of `right` at `at`. "clip" is the right one. One call."""
    did = _run(
        live,
        "clip_split(song, **_a)",
        index=_index(track),
        start=_beat(start, "the clip's start"),
        at=_beat(at, "where the clip is cut"),
        left=str(left),
        right=str(right),
        expect=str(expect),
    )
    return cast(Changed, _changed(did, int(track)))


def duplicate(live: McpTransport, track: int, start: float, to_track: int | None = None) -> Changed | Blocked:
    """A copy of the clip that starts at `start` on lane `track`, right after it, on lane `to_track` (None: the
    same lane). A clip where the copy would lie refuses it. One call."""
    dest = _index(track if to_track is None else to_track)
    did = _run(
        live, "clip_duplicate(song, **_a)", index=_index(track), start=_beat(start, "the clip's start"), to_index=dest
    )
    return _changed(did, dest)


def fx_device(live: McpTransport, track: int, device: str) -> dict[str, Any]:
    """Lane `track` as a move needs it: {"track": its name, "same_name": how many tracks and returns have that
    name, "chain": its device names, "device": the first device called `device` ({"on", "params": {name:
    {"value", "min", "max", "shown", "items"}}}), or None}. One call."""
    did = _run(live, "fx_device(song, **_a)", index=_index(track), device=str(device))
    if "error" in did:
        raise ValueError(str(did["error"]))
    return dict(did)


# ---- prepared files, offline -------------------------------------------------------------------------------------

GAIN_DB = (-70.0, 24.0)  # decibels a clip's gain takes: Live's clip gain ends at +24 dB
MIN_SECONDS = 0.02  # the shortest clip an edit leaves
EDIT_KEYS = ("in", "out", "fade_in", "fade_out", "reversed")
_SECONDS: dict[tuple[str, int], float] = {}


def seconds_of(file: str | os.PathLike[str]) -> float:
    """A sound file's length in seconds, kept by path and modification time. OSError or RuntimeError when it
    cannot be read."""
    import soundfile as sf

    path = Path(file)
    key = (str(path), path.stat().st_mtime_ns)
    if key not in _SECONDS:
        if len(_SECONDS) > 2048:
            _SECONDS.clear()
        _SECONDS[key] = float(sf.info(str(path)).duration)
    return _SECONDS[key]


def edit_of(file: str | os.PathLike[str], folder: str | os.PathLike[str] | None) -> dict[str, Any]:
    """How the clip that plays `file` is cut: {"source", "in", "out", "fade_in", "fade_out", "reversed",
    "source_seconds"}. A file in `folder` (the song's prepared files) with its sidecar says so itself; any other
    file is its own source, whole, with no fades ("source_seconds" is None when it cannot be read)."""
    path = Path(file)
    if folder is not None and path.parent == Path(folder):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            kept = json.loads(path.with_suffix(".json").read_text())
            return {
                "source": str(kept["source"]),
                "in": float(kept["in"]),
                "out": float(kept["out"]),
                "fade_in": float(kept["fade_in"]),
                "fade_out": float(kept["fade_out"]),
                "reversed": bool(kept["reversed"]),
                "source_seconds": float(kept["source_seconds"]),
            }
    try:
        seconds: float | None = seconds_of(path)
    except (OSError, RuntimeError):
        seconds = None
    return {
        "source": str(path),
        "in": 0.0,
        "out": seconds or 0.0,
        "fade_in": 0.0,
        "fade_out": 0.0,
        "reversed": False,
        "source_seconds": seconds,
    }


def check_edit(edit: Mapping[str, Any]) -> None:
    """ValueError, in words, when an edit's numbers cannot be cut: 0 <= in < out <= the source's length, at least
    MIN_SECONDS long, fades from 0 that together fit in it."""
    for key in ("in", "out", "fade_in", "fade_out"):
        v = edit.get(key)
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or v < 0:
            raise ValueError(f"{key!r} is seconds from 0, not {v!r}")
    if not isinstance(edit.get("reversed"), bool):
        raise ValueError(f"'reversed' is true or false, not {edit.get('reversed')!r}")
    length, total = edit["out"] - edit["in"], float(edit["source_seconds"] or 0.0)
    if edit["out"] > total + 1e-6:
        raise ValueError(f"'out' {edit['out']:g} s is past the end of the sound ({total:g} s)")
    if length < MIN_SECONDS - 1e-9:
        raise ValueError(f"a clip is at least {MIN_SECONDS:g} s long: 'in' {edit['in']:g}, 'out' {edit['out']:g}")
    if edit["fade_in"] + edit["fade_out"] > length + 1e-6:
        raise ValueError(
            f"the fades ({edit['fade_in']:g} s in, {edit['fade_out']:g} s out) are longer than the clip ({length:g} s)"
        )


def is_whole(edit: Mapping[str, Any]) -> bool:
    """Is the edit the whole source as it is: nothing to cut?"""
    return (
        edit["in"] < 1e-6
        and abs(edit["out"] - float(edit["source_seconds"] or 0.0)) < 1e-6
        and edit["fade_in"] < 1e-6
        and edit["fade_out"] < 1e-6
        and not edit["reversed"]
    )


def prepare(
    source: str | os.PathLike[str],
    folder: str | os.PathLike[str],
    in_s: float,
    out_s: float,
    fade_in: float = 0.0,
    fade_out: float = 0.0,
    reversed: bool = False,
) -> Path:
    """The file an edited clip plays: `source` from `in_s` to `out_s` seconds, played backwards when `reversed`,
    with a raised-cosine fade in and fade out (seconds, on what is heard: after the reversal), at the source's
    sample rate and sample format. It is kept in `folder` under the SHA-1 of (source path, its modification
    time, in, out, fades, reversed), with a sidecar `<sha1>.json` of those values, so the same edit is cut once and
    a clip's file says how it was cut (`edit_of`). No Live. ValueError when the numbers do not fit the source."""
    import numpy as np
    import soundfile as sf

    src = Path(source)
    info = sf.info(str(src))
    edit: dict[str, Any] = {
        "source": str(src),
        "in": round(float(in_s), 6),
        "out": round(float(out_s), 6),
        "fade_in": round(float(fade_in), 6),
        "fade_out": round(float(fade_out), 6),
        "reversed": bool(reversed),
        "source_seconds": float(info.duration),
    }
    check_edit(edit)
    mtime = src.stat().st_mtime_ns
    said = json.dumps([str(src), mtime, *(edit[k] for k in EDIT_KEYS)])
    name = hashlib.sha1(said.encode(), usedforsecurity=False).hexdigest()
    out_dir = Path(folder)
    file, sidecar = out_dir / f"{name}.wav", out_dir / f"{name}.json"
    if file.is_file() and sidecar.is_file():
        return file
    sr = int(info.samplerate)
    a = min(info.frames, max(0, round(edit["in"] * sr)))
    b = min(info.frames, max(a + 1, round(edit["out"] * sr)))
    data, _ = sf.read(str(src), start=a, stop=b, dtype="float64", always_2d=True)
    if edit["reversed"]:
        data = data[::-1].copy()
    n_in, n_out = min(len(data), round(edit["fade_in"] * sr)), min(len(data), round(edit["fade_out"] * sr))
    if n_in > 0:
        data[:n_in] *= (0.5 - 0.5 * np.cos(np.pi * np.arange(n_in) / n_in))[:, None]
    if n_out > 0:
        data[len(data) - n_out :] *= (0.5 + 0.5 * np.cos(np.pi * (np.arange(n_out) + 1) / n_out))[:, None]
    subtype = info.subtype if sf.check_format("WAV", info.subtype) else "PCM_24"
    out_dir.mkdir(parents=True, exist_ok=True)
    part = out_dir / f"{name}.part.wav"
    sf.write(str(part), data, sr, subtype=subtype, format="WAV")
    part.replace(file)
    sidecar.write_text(json.dumps({**edit, "mtime_ns": mtime}, indent=1))
    return file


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
