"""An agent's song spec (zpkt.app.songbuild) as a project for MotL's `engine` (its brief: targets/engine/README.md in
the MotL repo): lines of tempo, bars, tracks, samples, chokes, notes, automation and the bounce.

    made = project.project(spec, {"909 Core Kit": kit})
    made.text        # the project file
    made.samples     # {"samples/kick-909-tune11-1a2b3c4d.wav": Sample}: what the project's sample lines read
    made.report      # names, kits, notes dropped, what was mapped and what was skipped

The spec's steps are played as the app plays them into Live, with no Live:

- **Notes.** A pattern is `steps.to_notes`, placed at the start of its bar ((bar - 1) * 4 beats), and stamped onto
  each bar of its `repeat` as `steps.paint` does; a line is `steps.line_across` (each pass after the one before,
  transposed by its entry of `transpose`), as `steps.line` writes it. The clips behave as Live's Arrangement does for
  those commands: a write or a line replaces a clip that covers exactly its span and is refused when another clip
  reaches into it; a paint skips a target another clip reaches into, and the source's own bar. Beats are rounded to
  thousandths, half up; a note that starts at or past the song's end is dropped and counted.
- **Tracks.** A track's name becomes the engine's: lower case, anything not a-z, 0-9, `_` or `-` turned into `_`, at
  most 40 bytes, never `space` or `echo` (the returns), unique (`_2`, `_3` after a name already taken). A `kit` track
  plays its kit's samples (zpkt.engine.kits) with the kit's chokes; every `instrument` (Operator, Serum 2, any) is the
  engine's synth: two detuned saws through a low-pass.
- **The bounce** is the spec's `bounce.bars`, the stems its `bounce.stems`.
- **Automation.** The engine automates a track's volume, pan, its sends to `space` and `echo`, and a synth's cutoff.
  Mapped, and listed in the report: the Mixer's Volume (raw is Live's linear gain, shown is dB; the engine takes dB),
  Pan, Sends 0 and 1 (Live's returns A and B, as `space` and `echo`), Operator's Globals/FilterFreq (Hz) and Serum 2's
  "Filter 1 Freq" (0..1, as Hz on Serum's curve: a GUESS, see SERUM_CUTOFF). Each is written over its bars as
  zpkt.live.als.automate.write writes it: the value before the range is held up to the range's start, the points
  ramp (or step), and the value from before comes back at the range's end. Anything else is skipped and listed.
- **Skipped, and listed:** Serum 2's preset, mods and params (the synth has no presets), automation the engine has
  no setting for, and values outside a setting's range (clamped, and said).
"""

from __future__ import annotations

import bisect
import itertools
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, NamedTuple

from zpkt.engine.kits import Kit, Sample
from zpkt.live import steps

BEATS_PER_BAR = 4  # the engine's bar, and the songs the builder makes (4/4)
RETURNS = ("space", "echo")
MAX_NAME = 40
MAX_NOTES = 65536
MAX_POINTS = 65536
SAMPLES = "samples"  # the folder beside the project that holds the converted samples
LIMITS = {"volume": (-70.0, 6.0), "pan": (-1.0, 1.0), "space": (0.0, 1.0), "echo": (0.0, 1.0), "cutoff": (20.0, 6000.0)}
DEFAULTS = {"volume": 0.0, "pan": 0.0, "space": 0.0, "echo": 0.0, "cutoff": 6000.0}  # the engine's, with no line
SERUM = "serum 2"
# GUESS: Serum's filter cutoff is a 0..1 knob that runs exponentially from MIDI note 0 (8.18 Hz) to 22.05 kHz, so
# its middle reads about 425 Hz, as Serum shows a new filter's cutoff. Not measured against Serum 2.
SERUM_CUTOFF = (8.176, 22050.0)
SERUM_CUTOFF_PARAM = "Filter 1 Freq"
OPERATOR_CUTOFF_PARAM = "Globals/FilterFreq"
SEND = re.compile(r"Sends/TrackSendHolder(?:\.(\d+))?/Send")
SYNTH = "the engine's synth: two detuned saws through a low-pass"


class ProjectError(ValueError):
    """A step of the spec the app would refuse: a bad pattern or line, clips in the way, a limit passed."""


Note = tuple[int, float, float, int]  # pitch, start in beats from the clip's start, length in beats, velocity


class Project(NamedTuple):
    text: str
    samples: dict[str, Sample]  # a sample line's file (relative to the project) -> the library's sample
    report: dict[str, Any]


# ---- numbers as the engine reads them --------------------------------------------------------------------------------


def thousandths(x: float) -> int:
    """`x` in thousandths, rounded half up (away from zero), as written in decimal: 0.1665 is 167."""
    return int(Decimal(repr(float(x))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP) * 1000)


def decimal(th: int) -> str:
    """Thousandths as the engine's number: "-6.02", "0.5", "12"."""
    sign = "-" if th < 0 else ""
    whole, frac = divmod(abs(th), 1000)
    return f"{sign}{whole}" + (f".{frac:03d}".rstrip("0") if frac else "")


def tempo_text(bpm: float) -> str:
    """The tempo with at most two decimals, rounded half up."""
    h = int(Decimal(repr(float(bpm))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    whole, frac = divmod(h, 100)
    return f"{whole}" + (f".{frac:02d}".rstrip("0") if frac else "")


# ---- names ------------------------------------------------------------------------------------------------------------


def engine_names(names: Sequence[str]) -> dict[str, str]:
    """Each spec track's engine name, in order: lower case, [a-z0-9_-] (anything else is _), at most 40 bytes, unique,
    never a return's name."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    for name in names:
        base = re.sub(r"[^a-z0-9_-]", "_", name.strip().lower())[:MAX_NAME] or "_"
        candidate, n = base, 2
        while candidate in taken or candidate in RETURNS:
            suffix = f"_{n}"
            candidate, n = base[: MAX_NAME - len(suffix)] + suffix, n + 1
        taken.add(candidate)
        out[name] = candidate
    return out


# ---- the Arrangement, as the app's step commands leave it --------------------------------------------------------------


@dataclass
class Clip:
    bar: int
    bars: int
    notes: list[Note]


@dataclass
class Lane:
    """One track's clips, as steps.write, steps.paint and steps.line leave them in Live's Arrangement."""

    track: str
    clips: list[Clip] = field(default_factory=list)

    def _over(self, bar: int, bars: int) -> list[Clip]:
        return [c for c in self.clips if c.bar < bar + bars and bar < c.bar + c.bars]

    def put(self, bar: int, bars: int, notes: list[Note], what: str) -> None:
        """The span holds exactly these notes: a clip that covers it exactly is replaced, a free span gets a clip,
        and any other clip reaching in refuses the step (Live never cuts a clip)."""
        over = self._over(bar, bars)
        exact = [c for c in over if c.bar == bar and c.bars == bars]
        others = [c for c in over if c not in exact]
        if others:
            spans = ", ".join(f"bars {c.bar}-{c.bar + c.bars - 1}" for c in others)
            raise ProjectError(f"{what} on {self.track!r} at bar {bar}: clips are in the way ({spans})")
        if exact:
            exact[0].notes = list(notes)
        else:
            self.clips.append(Clip(bar, bars, list(notes)))

    def paint(self, bar: int, bars: int, targets: Sequence[int]) -> list[int]:
        """Stamp the clip of [bar, bar + bars) onto each target bar, in order; the targets skipped (the source's own
        bar, or another clip reaching in), as steps.paint reports them."""
        source = next((c for c in self.clips if c.bar == bar and c.bars == bars), None)
        if source is None:
            raise ProjectError(f"paint on {self.track!r}: no clip covers bars {bar}-{bar + bars - 1} exactly")
        skipped: list[int] = []
        for t in dict.fromkeys(targets):
            over = self._over(t, bars)
            exact = [c for c in over if c.bar == t and c.bars == bars]
            if t == bar or len(over) > len(exact):
                skipped.append(t)
            elif exact:
                exact[0].notes = list(source.notes)
            else:
                self.clips.append(Clip(t, bars, list(source.notes)))
        return skipped

    def notes(self) -> list[Note]:
        """Every note in beats from the song's start, in order of start, then pitch."""
        out = [
            (p, (c.bar - 1) * BEATS_PER_BAR + s, d, v) for c in self.clips for p, s, d, v in c.notes
        ]  # fmt: skip
        return sorted(out, key=lambda n: (n[1], n[0]))


def lane_of(track: Mapping[str, Any]) -> tuple[Lane, list[str]]:
    """A spec track's patterns and lines as its clips; and the targets a paint skipped, in words."""
    lane = Lane(str(track["name"]))
    said: list[str] = []
    for i, pat in enumerate(track.get("patterns") or [], 1):
        try:
            checked = steps.check(pat["pattern"])
            notes = steps.to_notes(checked, float(BEATS_PER_BAR))
        except ValueError as exc:
            raise ProjectError(f"{lane.track!r}, pattern {i}: {exc}") from exc
        lane.put(int(pat["bar"]), checked["bars"], notes, "a pattern")
        if pat.get("repeat"):
            skipped = lane.paint(int(pat["bar"]), checked["bars"], [int(b) for b in pat["repeat"]])
            if skipped:
                said.append(f"{lane.track}, pattern {i}: not stamped onto bars {skipped} (clips in the way)")
    for i, line in enumerate(track.get("lines") or [], 1):
        shifts = line.get("transpose", [0])
        if not isinstance(shifts, list) or not all(isinstance(t, int) and not isinstance(t, bool) for t in shifts):
            raise ProjectError(f"{lane.track!r}, line {i}: 'transpose' is a list of semitones, one per pass")
        try:
            checked_line = steps.check_line(line["line"])
            notes = steps.line_across(checked_line, shifts, float(BEATS_PER_BAR))
        except ValueError as exc:
            raise ProjectError(f"{lane.track!r}, line {i}: {exc}") from exc
        lane.put(int(line["bar"]), checked_line["bars"] * len(shifts), notes, "a line")
    return lane, said


# ---- automation ------------------------------------------------------------------------------------------------------

Event = tuple[float, float]  # beat from the song's start, value in the engine's units


def value_at(events: Sequence[Event], default: float, beat: float) -> float:
    """The value at `beat` as the engine plays a line: the first point's value before it, the last's after, straight
    between neighbours, and of two points on one beat the later from that beat on."""
    if not events:
        return default
    beats = [t for t, _ in events]
    i = bisect.bisect_right(beats, beat) - 1
    if i < 0:
        return events[0][1]
    if i == len(events) - 1:
        return events[i][1]
    (t0, v0), (t1, v1) = events[i], events[i + 1]
    return v0 + (v1 - v0) * (beat - t0) / (t1 - t0)


def write(
    events: list[Event], default: float, start: float, end: float, points: Sequence[Event], shape: str
) -> list[Event]:
    """The line with `points` (beats from the song's start) written between `start` and `end`, as
    zpkt.live.als.automate.write writes an envelope: pinned at both edges, the points in between."""
    v_in, v_out = value_at(events, default, start), value_at(events, default, end)
    inner: list[Event] = []
    if shape == "steps":
        for i, (t, v) in enumerate(points):
            prev = inner[-1][1] if inner else v_in
            inner += [(t, prev), (t, v)]
            if i + 1 == len(points):
                inner += [(end, v), (end, v_out)]
    else:
        inner = [(start, v_in), *points, (end, points[-1][1]), (end, v_out)]
    squashed = [e for k, e in enumerate(inner) if k == 0 or inner[k - 1] != e]
    return [e for e in events if e[0] < start] + squashed + [e for e in events if e[0] > end]


def _device_name(device: Any) -> str:
    if isinstance(device, list | tuple) and device:
        return str(device[1] if str(device[0]).lower() == "plugin" and len(device) > 1 else device[0])
    return str(device)


def setting(a: Mapping[str, Any], kind: str) -> tuple[str, str] | str:
    """(the engine's setting, how the value is mapped, in words) for an automation of the spec, or why it is
    skipped."""
    device, param, units = _device_name(a.get("device")), str(a.get("param")), a.get("units", "raw")
    if device == "Mixer":
        if param == "Volume":
            return "volume", "Live's fader as dB" if units == "raw" else "dB"
        if param == "Pan":
            return ("pan", "Live's pan, -1 to 1") if units == "raw" else "Pan has no shown units (raw: -1 to 1)"
        m = SEND.fullmatch(param)
        if m and int(m.group(1) or 0) < len(RETURNS):
            n = int(m.group(1) or 0)
            return RETURNS[n], f"Live's send {'AB'[n]} ({'linear gain' if units == 'raw' else 'dB'}) as a level"
        return f"the mixer's {param!r} has no setting in the engine"
    if kind == "synth" and device.lower() == SERUM and param == SERUM_CUTOFF_PARAM and units == "raw":
        return "cutoff", "Serum 2's cutoff knob as Hz (Serum's curve guessed: 8.18 Hz to 22.05 kHz, exponential)"
    if kind == "synth" and device.lower() == "operator" and param == OPERATOR_CUTOFF_PARAM:
        return "cutoff", "Operator's filter frequency, Hz"
    return f"{device} {param!r} has no setting in the engine (it automates volume, pan, space, echo and cutoff)"


def mapped_value(what: str, a: Mapping[str, Any], value: float) -> float:
    """A spec value in the engine's units, before clamping."""
    raw = a.get("units", "raw") == "raw"
    if what == "volume":  # at or under -70 dB the engine's fader is silent, as Live's is at its bottom
        db = value if not raw else (20.0 * math.log10(value) if value > 0 else -math.inf)
        return max(db, LIMITS["volume"][0])
    if what in RETURNS:
        return value if raw else 10.0 ** (value / 20.0)
    if what == "cutoff" and _device_name(a.get("device")).lower() == SERUM:
        lo, hi = SERUM_CUTOFF
        return lo * (hi / lo) ** min(1.0, max(0.0, value))
    return value


# ---- the project -----------------------------------------------------------------------------------------------------


def project(spec: Mapping[str, Any], kits: Mapping[str, Kit]) -> Project:
    """The engine's project for a spec that songbuild.check passes; `kits` has each of its kit names, resolved
    (zpkt.engine.kits.resolve). ProjectError for a step the app would refuse."""
    tracks: list[Mapping[str, Any]] = list(spec["tracks"])
    names = engine_names([str(t["name"]) for t in tracks])
    bars = int(spec["bars"])
    end_th = bars * BEATS_PER_BAR * 1000
    report: dict[str, Any] = {
        "tracks": names,
        "kits": {},
        "dropped_notes": 0,
        "notes": 0,
        "mapped": [],
        "skipped": [],
        "said": [],
    }
    tempo = tempo_text(float(spec["tempo"]))
    if float(tempo) != float(spec["tempo"]):
        report["said"].append(f"tempo {spec['tempo']} is {tempo}: the engine takes two decimals")
    title = " ".join(str(spec.get("title") or spec["id"]).split())  # one line, whatever the title holds
    bounce = spec.get("bounce") or {}
    first, last = bounce.get("bars", [1, bars])
    head = [
        f"# {title}: made from the song spec {spec['id']} by zpkt.engine",
        f"tempo {tempo}",
        f"bars {bars}",
        f"bounce {int(first)} {int(last)}",
    ]
    body: list[str] = []
    note_lines: list[str] = []
    samples: dict[str, Sample] = {}
    kinds: dict[str, str] = {}
    for t in tracks:
        name, engine = str(t["name"]), names[str(t["name"])]
        kind = "kit" if t.get("kit") else "synth"
        kinds[name] = kind
        body.append(f"track {engine} {kind}")
        lane, said = lane_of(t)
        report["said"] += said
        notes = lane.notes()
        kept: list[tuple[int, int, int, int]] = []
        for p, s, d, v in notes:
            start = thousandths(s)
            if start >= end_th:
                report["dropped_notes"] += 1
                continue
            kept.append((p, start, max(1, thousandths(d)), v))
        if kind == "kit":
            kit = kits[str(t["kit"])]
            played = sorted({p for p, _, _, _ in kept})
            report["kits"][name] = {"kit": kit.name, "pads_played": played}
            silent = [p for p in played if p not in kit.pads or kit.pads[p].sample is None]
            if silent:
                report["said"].append(f"{name}: no sample in {kit.name} for pitches {silent}: those notes are silent")
            for p in played:
                pad = kit.pads.get(p)
                if pad is None or pad.sample is None:
                    continue
                file = f"{SAMPLES}/{pad.sample.file_name()}"
                samples[file] = pad.sample
                body.append(f"sample {engine} {p} {file}")
            for group in kit.chokes(played):
                body.append(f"choke {engine} {' '.join(str(p) for p in group)}")
        else:
            report["mapped"].append(f"{name}: {t['instrument']} as {SYNTH}")
            if t.get("preset"):
                report["skipped"].append(f"{name}: the Serum 2 preset {t['preset']!r} (the engine's synth has none)")
            for k in ("mod", "param"):
                for x in t.get(k) or []:
                    report["skipped"].append(f"{name}: the Serum 2 {k} {x!r}")
        report["notes"] += len(kept)
        note_lines += [f"note {engine} {decimal(s)} {decimal(d)} {p} {v}" for p, s, d, v in kept]
    if report["notes"] > MAX_NOTES:
        raise ProjectError(f"{report['notes']} notes: the engine takes at most {MAX_NOTES}")
    if report["dropped_notes"]:
        report["said"].append(f"{report['dropped_notes']} notes start at or past the song's end (bar {bars}): dropped")
    auto_lines = _automation(spec, names, kinds, report)
    text = "\n".join([*head, "", *body, "", *note_lines, *(["", *auto_lines] if auto_lines else [])]) + "\n"
    return Project(text=text, samples=samples, report=report)


def _automation(
    spec: Mapping[str, Any], names: Mapping[str, str], kinds: Mapping[str, str], report: dict[str, Any]
) -> list[str]:
    lines: dict[tuple[str, str], list[Event]] = {}
    for i, a in enumerate(spec.get("automation") or [], 1):
        track = str(a["track"])
        where = f"automation {i} ({track}, {_device_name(a.get('device'))} {a.get('param')!r}, bars {a['bars']})"
        got = setting(a, kinds[track])
        if isinstance(got, str):
            report["skipped"].append(f"{where}: {got}")
            continue
        what, how = got
        shape = a.get("shape", "ramp")
        first, last = int(a["bars"][0]), int(a["bars"][1])
        start, end = float((first - 1) * BEATS_PER_BAR), float(last * BEATS_PER_BAR)
        pts = [(start + float(t), float(v)) for t, v in a["points"]]
        if shape not in ("ramp", "steps"):
            raise ProjectError(f"{where}: shape is 'ramp' or 'steps'")
        if any(not start <= t <= end for t, _ in pts):
            raise ProjectError(f"{where}: points are beats 0..{end - start:g} from bar {first}'s start")
        if any(b[0] < a_[0] for a_, b in itertools.pairwise(pts)):
            raise ProjectError(f"{where}: point beats must be non-decreasing")
        lo, hi = LIMITS[what]
        values = [mapped_value(what, a, v) for _, v in pts]
        clamped = [min(hi, max(lo, v)) for v in values]
        if any(c != v for c, v in zip(clamped, values, strict=True)):
            report["said"].append(f"{where}: values outside {what}'s {lo:g} to {hi:g} were clamped")
        key = (track, what)
        lines[key] = write(
            lines.get(key, []), DEFAULTS[what], start, end, list(zip([t for t, _ in pts], clamped, strict=True)), shape
        )
        report["mapped"].append(f"{where}: as {what} ({how})")
    out: list[str] = []
    count = 0
    for (track, what), events in lines.items():
        for t, v in events:
            out.append(f"automate {names[track]} {what} {decimal(thousandths(t))} {decimal(thousandths(v))}")
            count += 1
    if count > MAX_POINTS:
        raise ProjectError(f"{count} automation points: the engine takes at most {MAX_POINTS}")
    return out
