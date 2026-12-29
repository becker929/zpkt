"""A knob of a plug-in, turned for the whole song (`Kick bus/Dist.param12=0.4123 (Drive: 40 %)`).

The device keeps it as `knobs`, beside the state that the set saved for it. zpkt in Rust finds a knob by its name, since it
can open the plug-in, and its host tells the plug-in the new value. Here only the kept line is read, with the plug-in's own
number for the knob, so that both read and write the same project. The renderer in Python plays no such song.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from zpkt.daw.model import PLUGIN_KINDS, Device, Project, ProjectError, Rack, Track

NUMBER = r"\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?"
KEPT = re.compile(rf"^(?P<at>{NUMBER}|saved)(?:\s*\((?P<name>.*?)(?:: (?P<shows>[^:]*))?\))?$")


class Turned(NamedTuple):
    """A knob's new place. `at` None: where the saved state has it."""

    param: int
    name: str
    at: float | None
    shows: str


def as_kept(name: str, value: str) -> Turned | None:
    """`param12=0.4 (Drive: 40 %)`: the place itself. It needs no plug-in."""
    param, hit = re.fullmatch(r"param([0-9]+)", name), KEPT.match(value)
    if param is None or hit is None:
        return None
    if hit["at"] == "saved":
        return Turned(int(param[1]), hit["name"] or name, None, "")
    at = float(f"{float(hit['at']):.6f}")
    if at > 1.0:
        raise ProjectError(f"{name} is set by its place: 0 to 1")
    return Turned(int(param[1]), hit["name"] or name, at, hit["shows"] or f"{at:g}")


def shown(at: float) -> str:
    """The place in a kept line, as Rust writes it."""
    return f"{at:.6f}".rstrip("0").rstrip(".") if at else "0"


def _spots(project: Project, track: Track, key: str) -> list[tuple[Device, int | None, Device]]:
    """Every device of the track that `key` names: which device keeps its knobs, the number of the stand-in, and the
    plug-in itself. By its name or place, one on a pad, or a plug-in that stands in for one of Live's."""
    from zpkt.daw import edits, substitute

    def stands(device: Device) -> list[tuple[Device, int | None, Device]]:
        return [(device, one["index"], one) for one in substitute.plugins_for(project, track["name"], device)]

    found = [d for d in track["devices"] if key in (d["name"], str(d["index"]), edits.SHOWN.get(d["tag"]))]
    if len(found) == 1:
        return stands(found[0]) or [(found[0], None, found[0])]
    if found:
        return []
    out: list[tuple[Device, int | None, Device]]
    out = [(d, None, d) for _holder, name, d in edits._on_pads(track) if key in (d["name"], name)]
    return out + [spot for device in track["devices"] for spot in stands(device) if spot[2]["name"] == key]


def turn(project: Project, track: Track, line: str, rest: str, value: str) -> str:
    """Turn a knob: `rest` is `<device>.param<N>`. Answers the line that is kept."""
    from zpkt.daw import edits, plan

    why = ""
    hits: list[tuple[str, Device, int | None, Device, Turned]] = []
    for at in (i for i, c in enumerate(rest) if c == "."):  # a device's name may hold a dot, and so may a knob's
        key, field = rest[:at].strip(), rest[at + 1 :].strip()
        there = _spots(project, track, key)
        plugs = [spot for spot in there if spot[2]["kind"] in PLUGIN_KINDS]
        if there and not plugs:
            why = why or "of a device only `on` can be edited yet"
        for holder, of, device in plugs:
            try:
                turned = as_kept(field, value)
            except ProjectError as error:
                why = why or str(error)
                continue
            if turned is None:
                why = why or "nobody here can open a plug-in to read its knobs"
            else:
                hits.append((key, holder, of, device, turned))
        if hits:
            break
    if len(hits) > 1:
        names = ", ".join(device["name"] for _key, _holder, _of, device, _turned in hits)
        raise ProjectError(f"{line!r}: {hits[0][0]} is {len(hits)} plug-ins with such a knob: {names}")
    if not hits:
        known = [f"{d['index']} {d['name']}" for d in track["devices"]] + [n for _h, n, _d in edits._on_pads(track)]
        raise ProjectError(f"{line!r}: {why or track['name'] + ' has no such device: ' + ', '.join(known)}")
    ((key, holder, of, device, turned),) = hits
    if device["kind"] == "au" or not plan.hosted({**device, "substitute": True}):
        raise ProjectError(f"{line!r}: {key} is played by Live, as the set has it")
    if any(move.get("param") == turned.param for move in [*device.get("automation", []), *device.get("moves", [])]):
        raise ProjectError(f"{line!r}: an envelope moves {turned.name}. Draw another, or take it away")
    row: dict[str, Any] = {"param": turned.param, "value": turned.at, "name": turned.name, "shows": turned.shows}
    if of is not None:
        row["of"] = of
    rows = [one for one in holder.get("knobs", []) if whose(one) != whose(row)]
    keep(holder, sorted(rows if turned.at is None else [*rows, row], key=whose))
    said = f"saved ({turned.name})" if turned.at is None else f"{shown(turned.at)} ({turned.name}: {turned.shows})"
    return f"{track['name']}/{key}.param{turned.param}={said}"


def whose(row: dict[str, Any]) -> tuple[int, int]:
    """Which knob a row of `knobs` is of: the plug-in that stands in, if one does, and the plug-in's own number."""
    return row.get("of", -1), row["param"]


def keep(device: Device, rows: list[dict[str, Any]]) -> None:
    """The knobs that are turned on a device: none of them leaves no trace."""
    device.pop("knobs", None)
    if rows:
        device["knobs"] = rows


def handed(original: Device, index: int) -> list[dict[str, Any]]:
    """The knobs that are turned on the plug-in with this number that stands in for `original`."""
    rows = [row for row in original.get("knobs", []) if row.get("of") == index]
    return [{key: value for key, value in row.items() if key != "of"} for row in rows]


def on(device: Device) -> Iterator[Device]:
    """The device and those inside of it that have a turned knob."""
    if device.get("knobs"):
        yield device
    for chain in device.get("parallel", []):
        for one in chain:
            yield from on(one)
    if "rack" in device:
        yield from on_pads(device["rack"])


def on_pads(rack: Rack) -> Iterator[Device]:
    for pad in rack["pads"]:
        for one in pad["devices"]:
            yield from on(one)
        if "rack" in pad:
            yield from on_pads(pad["rack"])


def refuse(project: Project) -> None:
    """The renderer in Python tells no plug-in a turned knob, so it does not play a song that has some."""
    for track in project.data["tracks"]:
        for device in track["devices"]:
            for one in on(device):
                raise ProjectError(
                    f"{track['name']}: {one['name']} has knobs that are turned in the project, and only zpkt in Rust"
                    " renders those (`zpkt daw render`, not `zpkt-python`)"
                )
