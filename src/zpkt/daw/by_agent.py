"""Edits that an agent can make and the small edit model cannot: notes, clips, a new track, a device and its knobs.

A plan may hold any of them. "Add a riser before the drop" is a right step, though no small model writes notes. So an
edit of zpkt.daw.orders may be of these kinds too, and `who` says who can make each:

    {"do": "notes", "track": "Bass", "bars": [1, 8]}                    notes were written there
    {"do": "clips", "track": "Hats", "bars": [17, 32]}                  audio was placed, repeated, tuned or trimmed there
    {"do": "track", "track": "Riser"}                                   a new track
    {"do": "device", "track": "Kick", "device": "Saturator"}            a new device or sound on a track
    {"do": "knob", "track": "Kick", "device": "Comp", "knob": "Threshold", "to": -18}
    {"do": "device_off", "track": "Kick", "device": "Comp"}             and "device_on"
    {"do": "draw", "track": "Lead", "what": "level", "bars": [9, 16]}   a move that is drawn over time
    {"do": "agent", "wants": "a new part", "part": "add a riser"}       in a person's words: what is asked for, not how
    {"do": "remove", "track": "Pad", "device": "Reverb"}                a track or a device is gone: no step of a plan yet

An edit that came from an edit line of zpkt daw (zpkt.daw.edits, zpkt.daw.parts) keeps it as `line`, and can be made
again. The others say what was done, and an agent has to work out how.
"""

from __future__ import annotations

import re
from typing import Any

from zpkt.daw.words import BAR

Edit = dict[str, Any]
FIELDS: dict[str, tuple[set[str], set[str]]] = {  # what each must have, and what it may have
    "notes": ({"track"}, {"bars", "line"}), "clips": ({"track"}, {"bars", "line"}), "track": ({"track"}, {"line"}),
    "device": ({"track", "device"}, {"line"}), "knob": ({"track", "device", "knob"}, {"by", "to", "unit", "bars", "line"}),
    "device_on": ({"track", "device"}, {"bars", "line"}), "device_off": ({"track", "device"}, {"bars", "line"}),
    "draw": ({"track", "what"}, {"bars", "line"}), "agent": ({"part"}, {"wants", "track"}), "remove": ({"track"}, {"device"}),
}  # fmt: skip
IS = {  # each kind in a few words, for "only the agent can do this: ..."
    "notes": "other notes", "clips": "other audio", "track": "a new track", "device": "a new device", "knob": "a device's knob",
    "device_on": "a device's switch", "device_off": "a device's switch", "draw": "a move over time", "line": "a drawn edit",
}  # fmt: skip
NOBODY = {"remove", "cannot", "other"}  # zpkt daw has no edit for these, or nobody could read what is meant
FADERS = {"volume": "level", "pan": "pan", "on": "mute"}


def who(edit: Edit) -> str:
    """Who can make an edit: "model", the small edit model. "agent", only an agent. "nobody", nobody yet."""
    do = edit["do"]
    return "nobody" if do in NOBODY else "agent" if do in FIELDS or do == "line" else "model"


def plain(edit: Edit) -> str | None:
    """An edit of these kinds as a person would say it, or None for the other kinds."""
    do, track = edit["do"], edit.get("track")
    if do not in FIELDS:
        return None
    first, last = edit.get("bars") or (0, 0)
    place = "" if not first else f" in bar {first}" if first == last else f" in bars {first} to {last}"
    if do == "agent":
        return f"“{edit['part']}”"
    if do == "notes":
        return f"New notes on {track}{place}"
    if do == "clips":
        return f"Audio of {track} changed{place}"
    if do == "track":
        return f"A new track, {track}"
    if do == "draw":
        return f"{track}: {edit['what']} drawn over time{place}"
    if do == "remove":
        return f"{edit['device']} taken off {track}" if edit.get("device") else f"The track {track} deleted"
    device = edit["device"]
    if do == "device":
        return f"{device} added to {track}"
    if do in ("device_on", "device_off"):
        return f"{device} on {track} switched {do[7:]}{place}"
    unit = {"%": "%", "db": " dB"}.get(edit.get("unit", ""), "")
    if "by" in edit:
        size = f" {'up' if edit['by'] > 0 else 'down'} by {abs(edit['by']):g}{unit}"
    else:
        size = f" at {edit['to']:g}{unit}" if "to" in edit else " changed"
    return f"{edit['knob']} of {device} on {track}{size}{place}"


def of_line(line: str) -> Edit | None:
    """An edit line of zpkt daw as one of these edits, with the line itself."""

    def number(text: str) -> dict[str, float]:
        hit = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*(?:dB)?\s*", text)
        return {"to": float(hit[1])} if hit else {}

    def over(first: float, last: float) -> dict[str, list[int]]:
        return {"bars": bars} if (bars := around(first, last)) else {}

    if m := re.fullmatch(r"(.+?): notes ([\d.]+) ([\d.]+)(?: .*)?", line):
        return {"do": "notes", "track": m[1], **over(float(m[2]), float(m[3])), "line": line}
    if m := re.fullmatch(r"(.+?): audio ([\d.]+) (.+)", line):
        return {"do": "clips", "track": m[1], "line": line}
    if m := re.fullmatch(r"\+track (.+?) (?:audio|midi)(?: (?:after|out)=.*)?", line):
        return {"do": "track", "track": m[1].strip(), "line": line}
    if m := re.fullmatch(r"(.+?)/\+device (?:from=([^/]+)/(\S.*?)|(\w+).*?)(?: at=\d+)?", line):
        named = {"utility": "Utility", "eq": "EQ Eight", "comp": "Compressor", "drive": "Saturator"}.get(
            m[4] or "", m[4]
        )
        return {"do": "device", "track": m[1], "device": named or f"{m[2]}'s {m[3]}", "line": line}
    if m := re.fullmatch(r"([^@=]+?)@(?:\s+(.*))?", line):
        owner, _dot, field = m[1].partition(".") if "/" in m[1] else m[1].rpartition(".")
        track, _slash, device = owner.partition("/")
        beats = [float(b) for b in re.findall(r"(?:^|\s)([\d.]+):", m[2] or "")]
        what = f"{field.split('/')[-1]} of {device}" if device else FADERS.get(field, field)
        bars = over(beats[0], beats[-1]) if len(beats) > 1 else {}
        return {"do": "draw", "track": track, "what": what, **bars, "line": line} if track and field else None
    if m := re.fullmatch(r"([^/=]+)/([^=]+?)\.([^.=]+)=(.+)", line):
        if m[3] == "on":
            on = m[4].strip().lower() in ("true", "on", "yes", "1")
            return {"do": "device_on" if on else "device_off", "track": m[1], "device": m[2], "line": line}
        return {"do": "knob", "track": m[1], "device": m[2], "knob": m[3], **number(m[4]), "line": line}
    return None


def around(first: float, last: float) -> list[int] | None:
    """The bars that a stretch of beats touches."""
    return [int(first // BAR) + 1, max(int(first // BAR) + 1, int(-(-last // BAR)))] if 0 <= first <= last else None
