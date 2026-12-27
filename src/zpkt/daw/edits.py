"""Edits to a project, one line each. The project is ours to change; Live's set is not touched.

    Fills 4.volume=-6dB        a fader: a level in dB, or a plain gain (0.5); -inf is silence
    Fills 4.pan=-0.3           the balance, -1 (left) to 1 (right)
    Fills 3.on=false           the track's switch
    Fills 4.send1=-12dB        the level into the first return
    Kick bus/desk Sat.on=false a device's switch: by its name on the track, or by its place (Kick bus/3)

`apply` makes an edited copy for a render to work from (a variant); `keep` writes the edits into the project,
where they are also listed (`project.data["edits"]`), so that importing the set again can make them once more.
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

from zpkt.daw.model import Project, ProjectError

AS_IS = "as is"


def _gain(text: str) -> float:
    text = text.strip().lower().replace(" ", "")
    if text in ("-inf", "-infdb", "off"):
        return 0.0
    if text.endswith("db"):
        return float(10.0 ** (float(text[:-2]) / 20.0))
    return float(text)


def _switch(text: str) -> bool:
    word = text.strip().lower()
    if word in ("true", "on", "yes", "1"):
        return True
    if word in ("false", "off", "no", "0"):
        return False
    raise ProjectError(f"{text!r} is not on or off")


def parse(line: str) -> dict[str, Any]:
    """One edit as {"track", "device" (None for the track itself), "field", "value"}."""
    left, eq, value = line.partition("=")
    target, dot, field = left.strip().rpartition(".")
    if not (eq and dot and target and field):
        raise ProjectError(f"{line!r} is not an edit: write <track>.<field>=<value>")
    track, _slash, device = target.partition("/")
    return {"track": track.strip(), "device": device.strip() or None, "field": field.strip(), "value": value.strip()}


def _device(track: dict[str, Any], key: str) -> dict[str, Any]:
    found = [d for d in track["devices"] if d["name"] == key or str(d["index"]) == key]
    if len(found) != 1:
        names = ", ".join(f"{d['index']} {d['name']}" for d in track["devices"])
        raise ProjectError(f"{track['name']} has {len(found)} devices called {key!r}: {names}")
    return found[0]


def change(project: Project, line: str) -> None:
    """Make one edit in the project's data."""
    edit = parse(line)
    track = next((t for t in project.data["tracks"] if t["name"] == edit["track"]), None)
    if track is None:
        raise ProjectError(f"{line!r}: no track {edit['track']!r}")
    field, value = edit["field"], edit["value"]
    if edit["device"] is not None:
        if field != "on":
            raise ProjectError(f"{line!r}: of a device only `on` can be edited yet")
        _device(track, edit["device"])["on"] = _switch(value)
    elif field == "volume":
        track["volume"] = _gain(value)
    elif field == "pan":
        track["pan"] = max(-1.0, min(1.0, float(value)))
    elif field == "on":
        track["on"] = _switch(value)
    elif field.startswith("send") and field[4:].isdigit() and 1 <= int(field[4:]) <= len(track["sends"]):
        track["sends"][int(field[4:]) - 1] = _gain(value)
    else:
        raise ProjectError(f"{line!r}: {field!r} is not volume, pan, on or send<N>")


def apply(project: Project, lines: Sequence[str]) -> Project:
    """A copy of the project with the edits made. It shares the folder (blobs and cache) and is never saved."""
    variant = Project(project.dir, copy.deepcopy(project.data))
    for line in lines:
        change(variant, line)
    return variant


def keep(project: Project, lines: Sequence[str]) -> None:
    """Make the edits in the project itself, list them in it and save it."""
    for line in lines:
        change(project, line)
    project.data.setdefault("edits", []).extend(lines)
    project.save()


def variants(vary: Sequence[str], variant: Sequence[str]) -> list[tuple[str, list[str]]]:
    """The variants a render was asked for, as (label, edits). `variant` is one variant each ("a.volume=-6dB;
    b.on=false", or "as is" for the project unchanged); `vary` is one edit with several values
    ("a.volume=-6dB,-3dB,0dB"): a variant per value."""
    out: list[tuple[str, list[str]]] = []
    for text in variant:
        lines = [] if text.strip().lower() == AS_IS else [part.strip() for part in text.split(";") if part.strip()]
        out.append(("; ".join(lines) or AS_IS, lines))
    for text in vary:
        left, _eq, values = text.partition("=")
        for value in values.split(","):
            line = f"{left.strip()}={value.strip()}"
            out.append((line, [line]))
    for _label, lines in out:
        for line in lines:
            parse(line)
    return out
