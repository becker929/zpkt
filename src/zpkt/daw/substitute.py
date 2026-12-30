"""Other plug-ins in the place of Live's devices, so a song renders with no trip to Live.

A render uses them by default (`--no-substitutes` leaves them out). A project folder may hold `substitutes.json`: for a device of Live's that the renderer cannot run, the plug-ins that
stand in for it (they also load in Live, so the same choice can be made there by hand), or nothing at all for a
device that does nothing in the song:

    [{"track": "Premaster", "index": 2, "tag": "Limiter",
      "with": [{"name": "kHs Limiter", "path": "/Library/.../kHs Limiter.vst3", "state": "/abs/Premaster_2_0.state"}]},
     {"track": "Main", "index": 1, "tag": "GlueCompressor", "with": []}]

`state` is a file: the plug-in's processor state, or the state a pedalboard plug-in gives (`raw_state`, which wraps
the processor's and the controller's). Two more things can stand in `with`:

    {"name": "EQ Eight", "native": {"device": "Eq8", ...}}     a device of Live's in the renderer's own version, by its
                                                                settings (what `zpkt.daw.native.read` gives)
    {"name": "Rack", "parallel": [[...], [...]]}               chains side by side, each fed the same sound, summed:
                                                                in Live an Audio Effect Rack with these chains

Roar on HW003's kick needed the second: one band of it passes the highs on clean while the others distort, and no
row of plug-ins one after another does that. `applied(project)` answers a copy of the project with those devices in place;
it is never saved, a device that is switched off stays off, and one whose tag is no longer what the table says is left
alone and named. The sound
changes: a substitute is fitted to Live's device, it is not that device (see the reports beside the fits).
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypedDict

import numpy as np

from zpkt.daw import turns
from zpkt.daw.model import PLUGIN_KINDS, Device, Project, ProjectError, Track, sha

FILE = "substitutes.json"
_B64 = ".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+"
_VALUE = {char: value for value, char in enumerate(_B64)}


def _unjuce(text: str) -> bytes:
    """The bytes of JUCE's own base64 ("<size>.<characters>", six bits a character, low bit first)."""
    size, _, chars = text.strip().partition(".")
    values = np.array([_VALUE[char] for char in chars], dtype=np.uint8)
    bits = np.unpackbits(values[:, None], axis=1, bitorder="little")[:, :6].reshape(-1)
    held = np.packbits(bits, bitorder="little").tobytes()[: int(size)]
    return held.ljust(int(size), b"\0")


def states(data: bytes) -> tuple[bytes, bytes]:
    """(processor state, controller state) of a state file: pedalboard's wrapping taken off, or the bytes as they
    are when it is a processor state already."""
    if not data.startswith(b"VC2!"):
        return data, b""
    xml = data[8:].decode("utf-8", "replace")
    part = {tag: re.search(rf"<{tag}>([^<]*)</{tag}>", xml) for tag in ("IComponent", "IEditController")}
    if not part["IComponent"]:
        raise ProjectError("a pedalboard state without a processor state in it")
    controller = part["IEditController"]
    return _unjuce(part["IComponent"].group(1)), _unjuce(controller.group(1)) if controller else b""


def table(project: Project) -> list[dict[str, Any]]:
    try:
        rows: list[dict[str, Any]] = json.loads((project.dir / FILE).read_text())
    except OSError:
        return []
    return rows


class _Stands(TypedDict):
    """What every device that stands in for one of Live's has."""

    name: str
    on: bool
    index: int
    xml: str
    automated: bool
    role: str
    substitute: str


def _device(project: Project, original: Device, row: dict[str, Any], n: int, one: dict[str, Any]) -> Device:
    base: _Stands = {
        "name": one["name"],
        "on": True,
        "index": 1000 + 10 * int(row["index"]) + n,  # a number no device of the set has
        "xml": original["xml"],
        "automated": False,
        "role": "audio",
        "substitute": f"{row['tag']} {row['index']}",
    }
    if "parallel" in one:
        chains = [
            [_device(project, original, row, 100 * (n + 1) + 10 * b + k, inner) for k, inner in enumerate(chain)]
            for b, chain in enumerate(one["parallel"])
        ]
        marks = json.dumps([[d["print"] for d in chain] for chain in chains])
        return {
            **base,
            "kind": "parallel",
            "tag": "AudioEffectGroupDevice",
            "parallel": chains,
            "print": sha(marks.encode()),
        }
    if "native" in one:
        settings = one["native"]
        mark = sha(json.dumps(settings, sort_keys=True).encode())
        return {**base, "kind": "live", "tag": settings["device"], "native": settings, "print": mark}
    state, controller = states(Path(one["state"]).expanduser().read_bytes())
    made: Device = {
        **base,
        "kind": "vst3",
        "tag": "PluginDevice",
        "print": sha(one["path"].encode() + state + controller),
        "path": one["path"],
        "state": project.put(state),
        "controller": project.put(controller),
    }
    turns.hand_on(original, made)
    return made


def in_set(project: Project, name: str) -> Track | None:
    """The track that the Live set calls so. The table names it like that, whatever it is called now (`was`)."""
    if name in project.data.get("deleted", []):
        return None
    return next((track for track in project.data["tracks"] if track.get("was", track["name"]) == name), None)


def plugs(project: Project) -> list[list[str]]:
    """The names of each track's plug-ins. One that stands in for a device of Live's goes by both names."""
    out = [[d["name"] for d in track["devices"] if d["kind"] in PLUGIN_KINDS] for track in project.tracks]
    places = {track["id"]: n for n, track in enumerate(project.tracks)}
    for row in table(project):
        track = in_set(project, row["track"])
        of = next((d for d in track["devices"] if d["index"] == row["index"]), None) if track else None
        stands = [one["name"] for one in row["with"] if "path" in one]
        if track is not None and of is not None and stands:
            out[places[track["id"]]] += [of["name"], *stands]
    return out


def applied(project: Project, log: Any = print, rows: list[dict[str, Any]] | None = None) -> Project:
    """A copy of the project with its table's substitutes in place of Live's devices, and with its stretched audio
    clips played by a stretcher of ours instead of Live's warping. It shares the folder. `rows`: another table than the one in the folder (a version's own)."""
    rows = table(project) if rows is None else rows
    stretched = [c for t in project.data["tracks"] for c in t["clips"] if c.get("stretchable")]
    if not rows and not stretched:
        return project
    variant = Project(project.dir, copy.deepcopy(project.data))
    for track in variant.data["tracks"]:
        for clip in track["clips"]:
            if clip.get("stretchable"):  # Live's warping stood in for by a stretcher of ours (render.free_clip)
                clip.update(plain=True, free=True, stretch=True)
    for row in rows:
        if row["track"] in project.data.get("deleted", []):
            continue
        track = in_set(variant, row["track"])
        at = next((i for i, d in enumerate(track["devices"]) if d["index"] == row["index"]), None) if track else None
        if track is None or at is None or track["devices"][at]["tag"] != row["tag"]:
            log(f"substitute left out: {row['track']} has no {row['tag']} at {row['index']} any more")
            continue
        original: Device = track["devices"][at]
        if not original["on"]:  # switched off, in the set or by an edit: so is what stands in for it
            continue
        try:
            stands = [_device(variant, original, row, n, one) for n, one in enumerate(row["with"])]
        except OSError as exc:
            log(f"substitute left out: {row['track']} has one for its {row['tag']}, but {exc.filename} is not there")
            continue
        if any("of" not in knob for knob in original.get("knobs", [])):
            log(f"{row['track']}: the knobs turned on its {original['name']} are not those of what stands in for it")
        track["devices"][at : at + 1] = stands or [{**original, "on": False}]
    return variant


def edited(project: Project, lines: Sequence[str], log: Any = print) -> Project:
    """The project with these edits made and then its substitutes put in, so a line can name a device of Live's that
    has one. A line that names a stand-in itself is made on the project with the substitutes."""
    from zpkt.daw import edits

    try:
        variant = edits.apply(project, lines)
    except (ProjectError, KeyError):
        return edits.apply(applied(project, log), lines)
    return applied(variant, log)
