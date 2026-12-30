"""The project zpkt.daw owns: one folder, a project.json and the blobs it names.

    <dir>/project.json     tempo, tracks (clips, devices, fader, balance, sends, where each plays into), returns, main
    <dir>/blobs/<sha256>   what a device or track is made of: a plug-in's saved state, a Live device's or track's XML
    <dir>/cache/           rendered audio, each file named by the fingerprint of everything that made it (on the
                           rig's fast disk instead, with the files of the trips to Live, when it names one: places.py)
    <dir>/renders/         what `zpkt daw render` was asked for

The project is plain data (dicts and lists, as the JSON holds them) behind a thin class, so an agent can read and edit
it without Live. The classes below (`Track`, `Clip`, `Device`) say what is in it: they are `TypedDict`s, so a track
is still the plain dict that project.json holds, and mypy knows its keys. A blob never changes: an edit writes a new
blob and names it, and the fingerprints follow.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

PROJECT = "project.json"
VERSION = 10  # raise it when an import would read a set differently: older projects are then imported again
MAIN_ID = -2  # the main track's id. Live gives it none, and a track of the set may well have the id 0
EMPTY = 32.0  # how many beats of silence a song without any clip is
PLUGIN_KINDS = ("vst2", "vst3", "au")


class _ClipBase(TypedDict):
    """What both kinds of clip have."""

    name: str
    start: float  # beats
    end: float
    off: NotRequired[bool]  # switched off in Live; the importer leaves such a clip out of the project


class AudioClip(_ClipBase):
    """A sound file on a track."""

    kind: Literal["audio"]
    file: str
    warped: bool
    mode: int  # Live's warp mode
    from_s: float  # the part of the file that plays, in seconds
    to_s: float
    gain: float
    pitch: float  # semitones
    fade_in: float  # the length of a drawn fade, in seconds
    fade_out: float
    edge_in: NotRequired[bool]  # Live's default 4 ms edge, not a drawn fade; true in projects from before it was kept
    edge_out: NotRequired[bool]
    plain: bool  # the renderer plays it itself
    # Projects from before 27 December 2026 have none of these seven:
    fades: NotRequired[bool]  # Live's fades are on
    loop: NotRequired[bool]
    rel: NotRequired[float]  # where in the loop it starts
    bpm: NotRequired[float | None]  # a warped clip whose markers lie on one line: the tempo they give its file
    at_s: NotRequired[float]  # and the file's time at the clip's beat 0
    free: NotRequired[bool]  # `plain`, but not exact to the sample (render.free_clip)
    stretchable: NotRequired[bool]  # Live's own warping, which a stretcher of ours can stand in for
    # Of a render:
    stretch: NotRequired[bool]  # play it with that stand-in (zpkt.daw.substitute)
    butt: NotRequired[bool]  # it starts where another clip ends, so the two are crossfaded
    met: NotRequired[bool]  # another clip starts where it ends


class MidiClip(_ClipBase):
    """Notes on a track."""

    kind: Literal["midi"]
    loop_start: float
    loop_end: float
    start_rel: float
    loop_on: bool
    notes: list[list[float]]  # [pitch, beat, beats, velocity]


Clip = AudioClip | MidiClip


class Key(TypedDict):
    """The track that a sidechain listens to, and where on it (Live's name for the tap)."""

    track: int
    tap: str


class Move(TypedDict):
    """One envelope of a device."""

    path: str | None  # the parameter's place in the device's XML; None when the place is not one of a kind
    events: list[list[Any]]  # [beat, value]
    step: bool  # it only ever jumps
    fade: NotRequired[float]  # of the device's own switch: the seconds that it comes and goes in (Live's: 1 ms)
    # A plug-in's own parameter:
    param: NotRequired[int]  # its number (VST2) or id (VST3)
    range: NotRequired[list[float]]  # the scale the values are on, as the plug-in shows it


class Simpler(TypedDict):
    """A drum pad's instrument: one sample, played from start to end."""

    file: str
    start: int
    end: int
    root: int
    transpose: float
    volume_db: float
    velocity: float
    fade_out_ms: float
    snap: bool


class Played(TypedDict, total=False):
    """What a pad plays its notes on: one of the two."""

    simpler: Simpler
    rack: Rack


class Pad(Played):
    """A Drum Rack's pad: an instrument (or a rack of its own), then devices, then a fader."""

    name: str
    note: int | None  # the note it hears; None: every note
    plays: int
    volume: float
    switch: NotRequired[list[list[Any]]]  # its own switch as the song goes: [beat, on]
    devices: list[Device]


class Rack(TypedDict):
    """A Drum Rack that the renderer plays (zpkt.daw.drumrack)."""

    pads: list[Pad]


# "vst2", "vst3" and "au" are hosted by the renderer; "pass" is a meter (the sound goes through untouched); "live" is one
# of Live's own, rendered by Live unless `native` or `rack` is there; "parallel" is chains side by side (a substitute).
DeviceKind = Literal["vst2", "vst3", "au", "pass", "live", "parallel"]


class Device(TypedDict):
    """A device of a track's chain."""

    kind: DeviceKind
    tag: str  # Live's name for the kind of device, as the set's XML has it
    name: str
    on: bool
    index: int  # its place in the Live track's chain
    xml: str  # its blob
    print: NotRequired[str]  # its XML less what Live changes on every save: what a fingerprint is made of
    automated: bool
    role: NotRequired[str]  # "instrument", "midi" or "audio" (importer.role)
    path: NotRequired[str]  # a plug-in's file ...
    state: NotRequired[str]  # ... and the blobs of what it saved
    controller: NotRequired[str]  # vst3
    state_kind: NotRequired[str]  # vst2
    program: NotRequired[int]  # vst2
    pdc_rate: NotRequired[int]  # the rate its delay is asked at, when that is not Live's own; nothing sets it now
    missing: NotRequired[bool]  # a plug-in that is not installed where we look
    native: NotRequired[dict[str, Any]]  # the settings of the renderer's own version (zpkt.daw.native)
    automation: NotRequired[list[Move]]  # every envelope it has
    followed: NotRequired[bool]  # the renderer plays all of them itself (importer._followed) ...
    switch: NotRequired[list[list[Any]]]  # ... its own switch's: [beat, on]
    fade_s: NotRequired[float]  # ... in so many seconds, where that is not Live's own time (zpkt.daw.parts)
    moves: NotRequired[list[Move]]  # ... and its other settings'
    knobs: NotRequired[list[dict[str, Any]]]  # a plug-in's knobs that are turned in the project (zpkt.daw.turns)
    rack: NotRequired[Rack]
    key: NotRequired[Key]
    parallel: NotRequired[list[list[Device]]]
    added: NotRequired[bool]  # made in the project (zpkt.daw.parts): the set has no such device
    drawn: NotRequired[list[str]]  # what has an envelope drawn in the project (edits.draw)
    substitute: NotRequired[str | bool]  # it stands in for this device of Live's (zpkt.daw.substitute)


TrackKind = Literal["audio", "midi", "group", "return", "main"]


class Track(TypedDict):
    """A track, with everything on it."""

    id: int
    name: str
    kind: TrackKind
    group: int  # the group's id, or -1
    out: str  # where it plays into: "main", "group", "track:<id>" or "none"
    volume: float  # a plain gain: 1 is 0 dB
    pan: float  # -1 to 1
    on: bool
    sends: list[float]  # a gain per return
    clips: list[Clip]
    devices: list[Device]
    xml: str  # the blob of the whole Live track
    print: NotRequired[str]  # as a device's
    flags: list[str]  # what the importer could not carry over
    pre: NotRequired[bool]  # of a return: it takes what is sent to it before the sender's fader
    added: NotRequired[bool]  # made in the project (zpkt.daw.parts): the set has no such track
    was: NotRequired[str]  # what the Live set calls it, when it got another name in the project (edits.NAMES)
    bare: NotRequired[bool]  # its instrument was taken off in the project: its notes are silent
    clips_edited: NotRequired[bool]  # its clips are no longer the set's own (edits.arrange)
    moves: NotRequired[dict[str, list[list[Any]]]]  # its fader, balance and switch as the song goes, by name
    drawn: NotRequired[list[str]]  # as a device's
    send_moves: NotRequired[dict[str, list[list[Any]]]]  # its sends as the song goes, by the return's number


class ProjectError(RuntimeError):
    """The folder is not a project, or the project names something it does not hold."""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(*parts: object) -> str:
    """One name for a list of things: the same things in the same order always give the same name."""
    return sha(json.dumps(parts, sort_keys=True, separators=(",", ":"), default=str).encode())[:32]


class Project:
    """A project folder, loaded."""

    def __init__(self, folder: str | Path, data: dict[str, Any]) -> None:
        self.dir = Path(folder)
        self.data = data

    # ---- on disk -----------------------------------------------------------------------------------------------------

    @classmethod
    def new(cls, folder: str | Path, name: str, tempo: float) -> Project:
        project = cls(folder, {"version": VERSION, "name": name, "tempo": tempo, "tracks": [], "source": {}})
        for sub in ("blobs", "cache", "renders"):
            (project.dir / sub).mkdir(parents=True, exist_ok=True)
        return project

    @classmethod
    def load(cls, folder: str | Path) -> Project:
        file = Path(folder) / PROJECT
        if not file.is_file():
            raise ProjectError(f"{folder} holds no {PROJECT}: make one with `zpkt daw new` or `zpkt daw import`")
        return cls(folder, json.loads(file.read_text()))

    def save(self) -> Path:
        file = self.dir / PROJECT
        tmp = file.with_name(f"{PROJECT}.{os.getpid()}.{threading.get_ident()}.tmp")  # nobody else writes this one
        tmp.write_text(json.dumps(self.data, indent=1))
        tmp.replace(file)
        return file

    def put(self, data: bytes) -> str:
        name = sha(data)
        file = self.dir / "blobs" / name
        if not file.exists():
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)
        return name

    def blob(self, name: str) -> bytes:
        file = self.dir / "blobs" / name
        if not file.is_file():
            raise ProjectError(f"the project names blob {name[:12]} and does not hold it")
        return file.read_bytes()

    # ---- what is in it -----------------------------------------------------------------------------------------------

    @property
    def tempo(self) -> float:
        return float(self.data["tempo"])

    @property
    def _tracks(self) -> list[Track]:
        found: list[Track] = self.data["tracks"]
        return found

    @property
    def tracks(self) -> list[Track]:
        return list(self._tracks)

    def track(self, key: int | str) -> Track:
        """A track by its id or its name."""
        for t in self._tracks:
            if t["id"] == key or t["name"] == key or str(t["id"]) == str(key):
                return t
        raise ProjectError(f"no track {key!r}: {', '.join(t['name'] for t in self.data['tracks'])}")

    @property
    def main(self) -> Track:
        return next(t for t in self._tracks if t["kind"] == "main")

    @property
    def returns(self) -> list[Track]:
        return [t for t in self._tracks if t["kind"] == "return"]

    def feeders(self, track: Track) -> list[Track]:
        """The tracks that play into this one: a group's members, a bus's senders, everything routed to the main."""
        out = []
        for t in self._tracks:
            if t is track or t["kind"] == "main":
                continue
            target = t["out"]
            if (
                (target == "main" and track["kind"] == "main")
                or (target == "group" and t["group"] == track["id"])
                or target == f"track:{track['id']}"
            ):
                out.append(t)
        return out

    def end_beat(self) -> float:
        """Where the song ends: behind its last clip, and not before the length that somebody gave it (`beats`). A song
        with neither is EMPTY long."""
        ends = [c["end"] for t in self._tracks for c in t["clips"]]
        return max([float(self.data.get("beats") or 0.0), *ends]) or EMPTY
