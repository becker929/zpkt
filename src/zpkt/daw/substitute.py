"""Other plug-ins in the place of Live's devices, so a song renders with no trip to Live.

A project folder may hold `substitutes.json`: for a device of Live's that the engine cannot run, the plug-ins that
stand in for it (they also load in Live, so the same choice can be made there by hand), or nothing at all for a
device that does nothing in the song:

    [{"track": "Premaster", "index": 2, "tag": "Limiter",
      "with": [{"name": "kHs Limiter", "path": "/Library/.../kHs Limiter.vst3", "state": "/abs/Premaster_2_0.state"}]},
     {"track": "Main", "index": 1, "tag": "GlueCompressor", "with": []}]

`state` is a file: the plug-in's processor state, or the state a pedalboard plug-in gives (`raw_state`, which wraps
the processor's and the controller's). `applied(project)` answers a copy of the project with those devices in place;
it is never saved, and a device whose tag is no longer what the table says is left alone and named. The sound
changes: a substitute is fitted to Live's device, it is not that device (see the reports beside the fits).
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from zpkt.daw.model import Project, ProjectError, sha

FILE = "substitutes.json"
_B64 = ".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+"


def _unjuce(text: str) -> bytes:
    """The bytes of JUCE's own base64 ("<size>.<characters>", six bits a character, low bit first)."""
    size, _, chars = text.strip().partition(".")
    out = bytearray(int(size))
    for n, char in enumerate(chars):
        value = _B64.index(char)
        for j in range(6):
            bit = n * 6 + j
            if value & (1 << j) and bit >> 3 < len(out):
                out[bit >> 3] |= 1 << (bit & 7)
    return bytes(out)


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


def _device(
    project: Project, original: dict[str, Any], row: dict[str, Any], n: int, one: dict[str, Any]
) -> dict[str, Any]:
    state, controller = states(Path(one["state"]).expanduser().read_bytes())
    return {
        "kind": "vst3",
        "tag": "PluginDevice",
        "name": one["name"],
        "on": True,
        "index": 1000 + 10 * int(row["index"]) + n,  # a number no device of the set has
        "xml": original["xml"],
        "print": sha(one["path"].encode() + state + controller),
        "automated": False,
        "role": "audio",
        "path": one["path"],
        "state": project.put(state),
        "controller": project.put(controller),
        "substitute": f"{row['tag']} {row['index']}",
    }


def applied(project: Project, log: Any = print) -> Project:
    """A copy of the project with its table's substitutes in place of Live's devices. It shares the folder."""
    rows = table(project)
    if not rows:
        return project
    variant = Project(project.dir, copy.deepcopy(project.data))
    for row in rows:
        track = next((t for t in variant.data["tracks"] if t["name"] == row["track"]), None)
        at = next((i for i, d in enumerate(track["devices"]) if d["index"] == row["index"]), None) if track else None
        if track is None or at is None or track["devices"][at]["tag"] != row["tag"]:
            log(f"substitute left out: {row['track']} has no {row['tag']} at {row['index']} any more")
            continue
        original = track["devices"][at]
        track["devices"][at : at + 1] = [
            _device(variant, original, row, n, one) for n, one in enumerate(row["with"])
        ] or [{**original, "on": False}]
    return variant
