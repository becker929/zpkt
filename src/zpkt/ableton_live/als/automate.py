"""Arrangement automation as data (zpkt#226): ramps and step holds over a bounded range of bars, with read-back
and undo.

Live's object model cannot write Arrangement automation (zpkt.ableton_live.als.file says why), so this edits a saved set:
save the set, `write` into a copy of its .als, `zpkt ableton_live als check` it, load the copy. Live ramps a float
parameter linearly between two breakpoints at different beats; two at the same beat are a jump.

    got = automate.write(tree, "Bass", ("Operator", 0), "Globals/FilterFreq", 9, 16, [(0, 200), (8 * 4, 4000)])
    automate.read(tree, "Bass", ("Operator", 0), "Globals/FilterFreq", 32, 64)   # the points in beats 32-64
    automate.restore(tree, "Bass", ("Operator", 0), "Globals/FilterFreq", got["before"])   # undo

A target is (track, device, param) as zpkt.ableton_live.als.resolve takes it: device "Mixer" for a track's Volume, Pan and
Sends/TrackSendHolder.N/Send, (tag, index) for a Live device, ("plugin", name) for a plugin parameter.

Bounded: `write` changes the envelope only from the first bar's start to the last bar's end. At both edges the
value the envelope had there is pinned (a jump into the new shape at the start, a jump back at the end), so before
and after the range nothing moves. `before` is the whole envelope as it was (None: there was none), and `restore`
puts exactly that back.

Units: values are the parameter's .als (Manual) units: Hz for EQ Eight and Operator frequencies, a 0..1 fraction for
most knobs, linear gain for the mixer's Volume and Sends (1.0 is 0 dB). `units="shown"` takes Volume and Sends in dB
as Live shows them; other parameters have no shown conversion here and are refused in it.
"""

from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from typing import Any, TypedDict

from zpkt.ableton_live.als.file import (
    DEFAULT_TIME,
    _append,
    _envelope,
    _num,
    _value,
    depth,
    event_kind,
    param_element,
    resolve,
)

MAX_POINTS = 512  # breakpoints one write takes
Event = tuple[float, str]  # (beat, value as the .als stores it); the first is at DEFAULT_TIME


class Written(TypedDict):
    before: list[Event] | None  # the whole envelope before the write; None: there was none
    after: list[Event]
    range_beats: tuple[float, float]


def _target(tree: ET.ElementTree, track: str, device: Any, param: str) -> tuple[ET.Element, ET.Element, ET.Element]:
    if isinstance(device, list):  # from JSON
        device = tuple(device)
    tr, dev, path = resolve(tree, track, device, param)
    return tr, dev, param_element(dev, path)


def events(tree: ET.ElementTree, track: str, device: Any, param: str) -> list[Event] | None:
    """The parameter's whole Arrangement envelope as (beat, stored value), in order; None when it has none."""
    tr, _, p = _target(tree, track, device, param)
    env = _envelope(tr, p)
    if env is None:
        return None
    evs = sorted(env.find("Automation/Events"), key=lambda e: (float(e.get("Time")), int(e.get("Id"))))
    return [(float(e.get("Time")), str(e.get("Value"))) for e in evs]


def _as_float(v: str) -> float:
    return 1.0 if v == "true" else 0.0 if v == "false" else float(v)


def value_at(evs: Sequence[Event] | None, manual: str, beat: float) -> float:
    """The value at `beat` as Live plays it: linear between two points at different beats, the later of two at the
    same beat from that beat on, the last one after the end, and the default (first) event before the first."""
    if not evs:
        return _as_float(manual)
    got = _as_float(evs[0][1])
    prev: tuple[float, float] | None = None
    for t, v in evs[1:]:
        fv = _as_float(v)
        if t > beat:
            if prev is not None and t > prev[0]:
                return prev[1] + (fv - prev[1]) * (beat - prev[0]) / (t - prev[0])
            return got
        got, prev = fv, (t, fv)
    return got


def read(tree: ET.ElementTree, track: str, device: Any, param: str, start: float, end: float) -> dict[str, Any]:
    """What the parameter does from beat `start` to `end`: the value at each edge and the breakpoints inside, as
    floats (switches 0/1). {"automated", "at_start", "at_end", "points": [(beat, value)]}."""
    _, _, p = _target(tree, track, device, param)
    evs = events(tree, track, device, param)
    manual = str(p.find("Manual").get("Value"))
    inside = [(t, _as_float(v)) for t, v in (evs or [])[1:] if start <= t <= end]
    return {
        "automated": evs is not None,
        "at_start": value_at(evs, manual, start),
        "at_end": value_at(evs, manual, end),
        "points": inside,
    }


def _shown_to_raw(param: str, device: Any, v: float) -> float:
    if device == "Mixer" and (param == "Volume" or param.endswith("/Send")):
        return 10 ** (float(v) / 20) if v > -math.inf else 0.0
    raise ValueError(f"{param}: no shown units known here; give the .als (Manual) value with units='raw'")


def _put(tree: ET.ElementTree, tr: ET.Element, p: ET.Element, rows: Sequence[Event], kind: str) -> None:
    """Make the envelope hold exactly `rows` (stored values), creating it if needed."""
    env = _envelope(tr, p)
    envs = tr.find("AutomationEnvelopes/Envelopes")
    if env is None:
        ids = [int(e.get("Id")) for e in envs]
        env = ET.Element("AutomationEnvelope", Id=str(max(ids) + 1 if ids else 0))
        ET.SubElement(ET.SubElement(env, "EnvelopeTarget"), "PointeeId", Value=p.find("AutomationTarget").get("Id"))
        auto = ET.SubElement(env, "Automation")
        ET.SubElement(auto, "Events")
        view = ET.SubElement(auto, "AutomationTransformViewState")
        ET.SubElement(view, "IsTransformPending", Value="false")
        ET.SubElement(view, "TimeAndValueTransforms")
        _append(envs, env, depth(tree.getroot(), envs))
    evs = env.find("Automation/Events")
    for e in list(evs):
        evs.remove(e)
    for i, (t, v) in enumerate(rows):
        ET.SubElement(evs, f"{kind}Event", Id=str(i), Time=_num(t), Value=v)
    ET.indent(env, space="\t", level=depth(tree.getroot(), env))


def write(
    tree: ET.ElementTree,
    track: str,
    device: Any,
    param: str,
    first_bar: int,
    last_bar: int,
    points: Sequence[Sequence[float]],
    *,
    shape: str = "ramp",
    units: str = "raw",
    beats_per_bar: float = 4.0,
) -> Written:
    """Write `points` [(beat from the first bar's start, value), ...] between the start of `first_bar` and the end
    of `last_bar` (bars from 1). shape "ramp": Live ramps between points (float parameters only); "steps": each
    value holds until the next point, then the value from before comes back at the range's end. Points must lie
    inside the range, beats non-decreasing (a repeated beat is a jump). Returns the envelope `before` (for
    `restore`) and `after`. Nothing is changed if anything is wrong."""
    if shape not in ("ramp", "steps") or units not in ("raw", "shown"):
        raise ValueError("shape is 'ramp' or 'steps'; units is 'raw' or 'shown'")
    if not (isinstance(first_bar, int) and isinstance(last_bar, int) and 1 <= first_bar <= last_bar):
        raise ValueError(f"bars count from 1 and the last is not before the first: {first_bar}..{last_bar}")
    if not 1 <= len(points) <= MAX_POINTS:
        raise ValueError(f"a write takes 1 to {MAX_POINTS} points, not {len(points)}")
    tr, _, p = _target(tree, track, device, param)
    kind = event_kind(p)
    if shape == "ramp" and kind != "Float":
        raise ValueError(f"{param} is a {kind.lower()} parameter: it jumps, it cannot ramp; use shape='steps'")
    start, end = (first_bar - 1) * beats_per_bar, last_bar * beats_per_bar
    pts = [(start + float(t), float(v)) for t, v in points]
    if any(not start <= t <= end for t, _ in pts):
        raise ValueError(f"points are beats 0..{end - start:g} from bar {first_bar}'s start")
    if any(b[0] < a[0] for a, b in itertools.pairwise(pts)):
        raise ValueError("point beats must be non-decreasing")
    if units == "shown":
        pts = [(t, _shown_to_raw(param, device, v)) for t, v in pts]

    def stored(v: float) -> str:
        return _value(kind, bool(v) if kind == "Bool" else v, p)

    before = events(tree, track, device, param)
    manual = str(p.find("Manual").get("Value"))
    v_in, v_out = value_at(before, manual, start), value_at(before, manual, end)
    inner: list[Event] = []
    if shape == "steps":
        for i, (t, v) in enumerate(pts):
            prev = inner[-1][1] if inner else stored(v_in)
            inner += [(t, prev), (t, stored(v))]
            if i + 1 == len(pts):
                inner += [(end, stored(v)), (end, stored(v_out))]
    else:
        inner = [(start, stored(v_in))] + [(t, stored(v)) for t, v in pts] + [(end, stored(pts[-1][1]))]
        inner += [(end, stored(v_out))]
    kept_before = [(t, v) for t, v in (before or [])[1:] if t < start]
    arriving = [(t, v) for t, v in (before or [])[1:] if t == start][:1]  # what came before the range ends here
    kept_after = [(t, v) for t, v in (before or [])[1:] if t > end]
    default = (DEFAULT_TIME, before[0][1] if before else stored(_as_float(manual)))
    if not before and kind != "Float":
        default = (DEFAULT_TIME, manual)
    rows: list[Event] = [default, *kept_before, *_squash([*arriving, *inner]), *kept_after]
    _put(tree, tr, p, rows, kind)
    return {"before": before, "after": rows, "range_beats": (start, end)}


def _squash(rows: Sequence[Event]) -> list[Event]:
    """Drop exact repeats (same beat, same value) next to each other; a jump keeps its first and its last event."""
    out: list[Event] = []
    for r in rows:
        if len(out) > 1 and out[-2][0] == out[-1][0] == r[0]:
            out.pop()  # between the value that arrives and the one that leaves, nothing is ever played
        if not out or out[-1] != r:
            out.append(r)
    return out


def restore(tree: ET.ElementTree, track: str, device: Any, param: str, before: Sequence[Event] | None) -> None:
    """Undo a `write`: the envelope holds exactly `before` again, or is removed when `before` is None."""
    tr, _, p = _target(tree, track, device, param)
    if before is None:
        env = _envelope(tr, p)
        if env is not None:
            envs = tr.find("AutomationEnvelopes/Envelopes")
            i = list(envs).index(env)
            if i == len(envs) - 1:  # undo what _append did to the whitespace around it
                if i:
                    envs[i - 1].tail = env.tail
                else:
                    envs.text = None
            envs.remove(env)
        return
    _put(tree, tr, p, [(float(t), str(v)) for t, v in before], event_kind(p))
