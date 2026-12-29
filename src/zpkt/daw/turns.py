"""The knobs of plug-ins that are turned in a project (`Kick bus/Dist.Drive=40%`).

Only the program in Rust can open a plug-in, find a knob by its name and tell it its new value (`zpkt-project/src/turns.rs`), so
Python asks it to make such an edit (`in_rust.py`). The device then has its turned knobs as `knobs`. Python reads such a song,
and does not render it.
"""

from __future__ import annotations

from collections.abc import Iterator

from zpkt.daw.model import Device, Project, ProjectError, Rack


def hand_on(original: Device, made: Device) -> None:
    """Give a device that stands in for `original` the knobs that are turned on it."""
    rows = [row for row in original.get("knobs", []) if row.get("of") == made["index"]]
    if rows:
        made["knobs"] = [{key: value for key, value in row.items() if key != "of"} for row in rows]


def on(device: Device) -> Iterator[Device]:
    """The device and those inside of it that have a turned knob."""
    if device.get("knobs"):
        yield device
    for chain in device.get("parallel", []):
        for one in chain:
            yield from on(one)
    if "rack" in device:
        yield from _on_pads(device["rack"])


def _on_pads(rack: Rack) -> Iterator[Device]:
    for pad in rack["pads"]:
        for one in pad["devices"]:
            yield from on(one)
        if "rack" in pad:
            yield from _on_pads(pad["rack"])


def refuse(project: Project) -> None:
    """The renderer in Python tells no plug-in a turned knob, so it does not play a song that has some."""
    for track in project.data["tracks"]:
        for device in track["devices"]:
            for one in on(device):
                raise ProjectError(
                    f"{track['name']}: {one['name']} has knobs that are turned in the project, and only zpkt in Rust"
                    " renders those (`zpkt daw render`, not `zpkt-python`)"
                )
