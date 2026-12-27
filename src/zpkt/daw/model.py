"""The project zpkt.daw owns: one folder, a project.json and the blobs it names.

    <dir>/project.json     tempo, tracks (clips, devices, fader, balance, sends, where each plays into), returns, main
    <dir>/blobs/<sha256>   what a device or track is made of: a plug-in's saved state, a Live device's or track's XML
    <dir>/cache/           rendered audio, each file named by the fingerprint of everything that made it (on the
                           rig's fast disk instead, with the files of the trips to Live, when it names one: places.py)
    <dir>/renders/         what `zpkt daw render` was asked for

The project is plain data (dicts and lists, as the JSON holds them) behind a thin class, so an agent can read and edit
it without Live. A blob never changes: an edit writes a new blob and names it, and the fingerprints follow.

A track:   id, name, kind (audio, midi, group, return, main), group (the group's id, or -1), out ("main", "group",
           "track:<id>", "none"), volume (a plain gain, 1 = 0 dB), pan (-1 to 1), on, sends (a gain per return),
           clips, devices, xml (the blob of the whole Live track), flags (what the importer could not carry over).
A clip:    kind "audio" (file, start, end in beats, warped, mode, from_s, to_s, gain, pitch, fades, plain: true when
           the engine plays it itself) or "midi" (start, end, loop, notes as [pitch, beat, beats, velocity]).
A device:  kind "vst2", "vst3", "au" (hosted by the engine), "pass" (a meter: the sound goes through untouched) or
           "live" (one of Live's own, rendered by Live); name, tag, on, index (its place in the Live track's chain),
           xml (its blob); a plug-in also has path and state; a Live device may have key (the track that keys it).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

PROJECT = "project.json"
VERSION = 10  # raise it when an import would read a set differently: older projects are then imported again
MAIN_ID = -2  # the main track's id. Live gives it none, and a track of the set may well have the id 0
PLUGIN_KINDS = ("vst2", "vst3", "au")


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
            raise ProjectError(f"{folder} holds no {PROJECT}: make one with `zpkt daw import`")
        return cls(folder, json.loads(file.read_text()))

    def save(self) -> Path:
        file = self.dir / PROJECT
        tmp = file.with_suffix(".tmp")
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
    def tracks(self) -> list[dict[str, Any]]:
        return list(self.data["tracks"])

    def track(self, key: int | str) -> dict[str, Any]:
        """A track by its id or its name."""
        for t in self.data["tracks"]:
            if t["id"] == key or t["name"] == key or str(t["id"]) == str(key):
                return dict_ref(t)
        raise ProjectError(f"no track {key!r}: {', '.join(t['name'] for t in self.data['tracks'])}")

    @property
    def main(self) -> dict[str, Any]:
        return next(t for t in self.data["tracks"] if t["kind"] == "main")

    @property
    def returns(self) -> list[dict[str, Any]]:
        return [t for t in self.data["tracks"] if t["kind"] == "return"]

    def feeders(self, track: dict[str, Any]) -> list[dict[str, Any]]:
        """The tracks that play into this one: a group's members, a bus's senders, everything routed to the main."""
        out = []
        for t in self.data["tracks"]:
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
        return max((c["end"] for t in self.data["tracks"] for c in t["clips"]), default=0.0)


def dict_ref(t: dict[str, Any]) -> dict[str, Any]:
    return t
