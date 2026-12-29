"""An edit in plain words: `zpkt daw say SONG "drop the hats 3 dB in bars 17 to 24"`.

A small model on this machine says what kind of edit a sentence means. Three things stay with plain code, because a
small model is not sure of them:

- **What the words say for certain** (`zpkt.daw.words`): which tracks, which numbers, which bars.
- **Every sum.** The model is shown each fader at 0 dB. So for "3 dB less" it answers -3, and the new level is worked
  out here from the project's own fader (`lines`).
- **A no.** The model always answers something. An answer is taken only if the sentence says each of its numbers, and
  if nothing the sentence names is left over (`steps`). Everything else is refused, with what is missing.

What comes out are lines of `zpkt.daw.edits`, tried on a copy of the project. They are rendered as a variant. Nothing
is kept: `zpkt daw set` does that, with the lines that are printed.

**The model** is a GGUF file that `llama-completion` runs (llama.cpp; `brew install llama.cpp`). Neither is part of
zpkt. In `rig.toml`: `edit_model` is the file, `edit_model_prompt` the sentence that the model was trained to read
first, and `edit_model_runner` the program when it is not on the PATH. With `edit_model_url` a `llama-server` that
runs already is asked instead, which saves reading the file each time. The model has to be trained on the song spec of
zpkt.engine: it reads the spec as short JSON and answers `{"ops": [...]}` with the commands of `COMMANDS`. A project is
no spec, so it is shown one with only the tracks that the sentence names (`spec`). That also keeps it short.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import edits, native, runs, substitute
from zpkt.daw.model import MAIN_ID, Project, ProjectError, Track
from zpkt.daw.words import BAR, Number, Said, Unclear, read

# The prompt and the JSON schema of the answer; the answer. The third form's prompt is a list of messages, which the
# server puts into the words of the model it holds.
Model = Callable[[Any, dict[str, Any]], str]
SHOWN_TEMPO = 120
RETURNS = ("space", "echo")  # what the spec calls the first two returns
TOP = 2.0  # a fader's top, as a gain: +6 dB


class CannotYet(ProjectError):
    """The sentence is clear, and zpkt daw has no edit for it."""


# ---- the model's commands ----------------------------------------------------------------------------------------------

_BARS = {"type": "array", "items": {"type": "integer"}, "minItems": 2, "maxItems": 2}
_POINTS = {
    "type": "array", "minItems": 1,
    "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
}  # fmt: skip
_EQS = ("peak", "low_shelf", "high_shelf", "low_pass", "high_pass")
_EFFECTS = {  # an effect's numbers; "?" may be left out
    "eq": "eq_type hz gain_db? q?",
    "compress": "threshold_db ratio attack_ms? release_ms? makeup_db? key?",
    "saturate": "drive_db mix",
    "delay": "time_ms feedback mix",
    "reverb": "size damping mix",
    "limit": "ceiling_db release_ms",
}
# Each command's fields in the order of the training data, which the model needs: "?" may be left out, "#" is a whole
# number. A name in _KINDS is what is said there, any other field is a number.
COMMANDS: tuple[tuple[str, str], ...] = (
    ("set_tempo", "tempo"),
    ("set_bars", "bars#"),
    ("set_mix", "track volume_db? pan? send_space? send_echo?"),
    *(("add_effect", f"owner kind={kind} {fields}") for kind, fields in _EFFECTS.items()),
    ("edit_effect", "owner effect_index# eq_type? hz? gain_db? q? threshold_db? ratio? attack_ms? release_ms? makeup_db?"
                    " key? drive_db? mix? time_ms? feedback? size? damping? ceiling_db?"),
    ("remove_effect", "owner effect_index#"),
    ("set_pad", "track pitch# tune? volume_db? pan?"),
    ("set_steps", "track bar# pitch# steps velocity#?"),
    ("set_pattern_repeat", "track bar# repeat"),
    ("set_line_transpose", "track bar# transpose"),
    ("add_automation", "owner effect_index# param span points shape?"),
    ("add_mixer_automation", "track mixer span points shape?"),
    ("add_track", "name role kit? instrument? group?"),
    ("set_bounce", "span? stems?"),
)  # fmt: skip
_FIELD = {"owner": "track", "mixer": "param", "span": "bars", "role": "kind"}  # what the answer calls it
_WHY_NOT = {
    "set_bars": "change a song's length",
    "edit_effect": "turn a device's knob from words",
    "remove_effect": "take a device out",
    "set_pad": "change a drum pad",
    "set_steps": "write drum steps from words",
    "set_pattern_repeat": "repeat a pattern from words",
    "set_line_transpose": "transpose a line",
    "add_automation": "move a device's knob from words",
    "add_track": "add a track with an instrument from words",
    "set_bounce": "set up a bounce from words",
}


def schema(said: Said, most: int = 4) -> dict[str, Any]:
    """The JSON schema of the model's answer: only its commands, and only the tracks the sentence names."""
    text, whole, number = {"type": "string"}, {"type": "integer"}, {"type": "number"}
    shown = _shown(said)
    names = {**text, "enum": shown or ["Main"]}
    kinds: dict[str, dict[str, Any]] = {
        "track": names, "owner": {**text, "enum": list(dict.fromkeys([*shown, "Main"]))},
        "key": names, "eq_type": {**text, "enum": list(_EQS)}, "span": _BARS, "points": _POINTS, "param": text,
        "shape": {**text, "enum": ["ramp", "steps"]}, "mixer": {**text, "enum": ["Volume", "Pan", *RETURNS]},
        "steps": {"type": "array", "items": whole}, "repeat": {"type": "array", "items": whole},
        "transpose": {"type": "array", "items": whole}, "name": text, "kit": text, "instrument": text,
        "role": {**text, "enum": ["kit", "instrument", "group"]}, "group": {"type": "array", "items": names},
        "stems": {"type": "array", "items": names},
    }  # fmt: skip
    variants = []
    for command, fields in COMMANDS:
        held: dict[str, Any] = {"op": {"const": command}}
        needed = ["op"]
        for one in fields.split():
            name = one.rstrip("#?")
            if name.startswith("kind="):
                held["kind"] = {"const": name[5:]}
                needed.append("kind")
                continue
            key = _FIELD.get(name, name)
            held[key] = kinds.get(name, whole if "#" in one else number)
            needed += [] if one.endswith("?") else [key]
        variants.append({"type": "object", "properties": held, "required": needed, "additionalProperties": False})
    return {
        "type": "object",
        "properties": {"ops": {"type": "array", "minItems": 1, "maxItems": most, "items": {"anyOf": variants}}},
        "required": ["ops"],
        "additionalProperties": False,
    }


def _shown(said: Said) -> list[str]:
    """The tracks the model hears of: of "hats and clap" only the first."""
    return [name for name in said.tracks if not any(name in others for others in said.alike.values())]


def spec(said: Said) -> str:
    """The song as the model is shown it: the tracks the sentence names, each fader at 0 dB and each pan in the middle.
    It is not told what they really are, so it cannot do sums with them."""
    tracks = [{"name": name, "instrument": "Operator", "volume_db": 0.0, "pan": 0.0} for name in _shown(said)]
    return json.dumps({"tempo": SHOWN_TEMPO, "bars": said.bars, "tracks": tracks}, separators=(",", ":"))


def _place(said: Said) -> tuple[int, int] | None:
    if len(said.places) > 1:
        raise Unclear("it names two places. Say one edit at a time")
    return said.places[0] if said.places else None


BARS = re.compile(r"\s*\b(?:(?:in|on|at|for|over|during|from|between|across|through)\s+)?bars \d+ to \d+", re.I)
FADE = re.compile(r"\b(?:automate|fade|ramp|sweep|glide|slowly|gradually|from\s+(?:\S+\s+){1,4}to)\b", re.I)


def _gradual(said: Said) -> bool:
    return FADE.search(BARS.sub("", said.text)) is not None


def prompt(project: Project, said: Said, first: str) -> str:
    """What the model reads. Bars are left out of the sentence, because only its fades have some, and those begin at
    bar 1 in all it was trained on. `steps` puts the real ones back."""
    text, place = said.text, _place(said)
    if place:
        over = f" over bars 1 to {place[1] - place[0] + 1}" if _gradual(said) else ""
        text = BARS.sub(over, text).strip(" ,:")
    for name in said.returns:
        at = [t["name"] for t in project.returns].index(name)
        if at >= len(RETURNS):
            raise CannotYet(f"the model knows a song's first two returns, and {name} is number {at + 1}")
        text = text.replace(name, RETURNS[at])
    text = text.replace("<|", "< |")  # the sentence cannot end its own turn
    return (
        f"<|im_start|>system\n{first}\nSPEC:{spec(said)}<|im_end|>\n"
        f"<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n"
    )


# ---- what was meant ----------------------------------------------------------------------------------------------------


@dataclass
class Step:
    """One edit that was understood. `to` is a new value and `by` a change of the old one: dB for "volume" (and for a
    send with `db`), -1 to 1 for "pan"."""

    do: str  # volume, pan, send, fade, eq, mute, unmute, cut, move or copy
    track: str
    to: float | None = None
    by: float | None = None
    bars: tuple[int, int] | None = None  # both included; None: the whole song
    send: int = 0  # the number of the return, from 1
    db: bool = True
    begin: float | None = None  # of a fade: where it comes from, when the sentence says so
    what: str = "volume"  # what a fade moves
    band: str = ""  # of an EQ: the words `edits` has for it
    back: str = ""  # a send's return, by its name instead of its number
    goal: int | None = None  # the bar that something is moved or copied to


KINDS = {"volume": ("db", ""), "pan": ("%", ""), "send": ("db", "%", ""), "hz": ("hz", ""), "gain": ("db",)}
PANS = {"pan", "panned", "panning", "left", "right", "center", "centre", "middle"}
SENDS = {"send", "sends", *RETURNS}
OTHERS = set(  # a number of dB beside one of these is no fader's
    [
        "threshold",
        "ratio",
        "drive",
        "ceiling",
        "limiter",
        "limit",
        "compress",
        "compressor",
        "saturate",
        "saturation",
        "saturator",
        "distortion",
        "delay",
        "reverb",
        "width",
        "wide",
        "wider",
        "shelf",
        "bell",
        "pass",
        "peak",
        "eq",
        "hz",
        "khz",
        "k",
        "attack",
        "release",
        "feedback",
        "tune",
        "pad",
    ]
)


class _Asked:
    """The numbers of a sentence, taken one by one by the edits that need them."""

    def __init__(self, said: Said) -> None:
        self.said, self.left = said, list(said.numbers)

    def take(self, what: str, value: float, track: str, anywhere: bool = False) -> Number:
        """The number of the sentence that the model's one stands for. The model may only repeat what was said, of the
        track it was said of, and as what it was said."""
        fits = [
            n
            for n in self.said.numbers
            if n.unit in KINDS[what] and _same(what, n, value) and (anywhere or self._meant(what, n))
            and (track in n.about or not n.about - set(self.said.returns))
        ]  # fmt: skip
        if not fits:
            raise Unclear(f"I read no number for the {NAMES[what]} of {track} in this. Say it as in: {EXAMPLE[what]}")
        found = next((n for n in fits if any(n is m for m in self.left)), fits[0])
        self.left = [n for n in self.left if n is not found]
        return found

    def _meant(self, what: str, n: Number) -> bool:
        sends = bool(n.near & SENDS or n.about & set(self.said.returns))
        if what == "volume":
            return not sends and not n.near & (PANS | OTHERS) and (n.unit == "db" or n.value > 1 or "volume" in n.near)
        return bool(n.near & PANS) if what == "pan" else sends if what == "send" else True


NAMES = {"volume": "level", "pan": "pan", "send": "send", "hz": "EQ", "gain": "EQ"}
EXAMPLE = {
    "volume": "lower the hats by 3 dB", "pan": "pan the hats left to -0.3", "send": "send the hats to the reverb at -12 dB",
    "hz": "high-pass the hats at 200 Hz", "gain": "cut 3 dB at 300 Hz on the hats",
}  # fmt: skip


def _scaled(what: str, n: Number) -> list[float]:
    """The values that a number may stand for."""
    if what in ("pan", "send") and n.unit == "%":
        return [n.value / 100]
    return [n.value]


def _same(what: str, n: Number, value: float) -> bool:
    told = [*_scaled(what, n), n.value]
    return any(math.isclose(abs(value), one, rel_tol=1e-3, abs_tol=1e-6) for one in told)


def _level(asked: _Asked, value: float, track: str, what: str = "volume") -> dict[str, Any]:
    """A level in dB, as {"to": -6} or {"by": -3}."""
    n = asked.take(what, value, track)
    if n.step is None:
        raise Unclear(f"is {n.value:g} dB the new level, or a change? Say 'to {n.value:g} dB' or 'by {n.value:g} dB'")
    if not n.step:
        return {"to": -n.value if n.signed and n.way < 0 else n.value}
    if not n.way:
        raise Unclear(f"{n.value:g} dB more or less? Say 'up' or 'down'")
    return {"by": n.way * n.value}


def _pan(asked: _Asked, value: float, track: str) -> float:
    if value == 0 and asked.said.words & {"center", "centre", "middle", "centered", "centred"}:
        return 0.0
    if abs(value) == 1 and "hard" in asked.said.words and len({"left", "right"} & asked.said.words) == 1:
        return -1.0 if "left" in asked.said.words else 1.0
    n = asked.take("pan", value, track)
    (far,) = _scaled("pan", n)
    if far > 1:
        raise Unclear(f"a pan goes from -1 (left) to 1 (right), or in per cent. {far:g} is neither")
    if far and not n.way:
        raise Unclear("to the left or to the right?")
    if n.step and asked.said.words & {"more", "further"}:
        raise CannotYet("zpkt daw say sets a pan, and does not move one by a bit yet. Say where it should be")
    return n.way * far


def _send(asked: _Asked, value: float, track: str) -> dict[str, Any]:
    n = asked.take("send", value, track)
    if n.unit == "db":
        asked.left.append(n)
        return {**_level(asked, value, track, "send"), "db": True}
    if n.step and n.signed:
        raise Unclear("say the send's new level, as in: send the hats to the reverb at -12 dB")
    return {"to": _scaled("send", n)[0], "db": False}


def _eq(asked: _Asked, op: dict[str, Any], track: str) -> str:
    kind = {"high_pass": "hp", "low_pass": "lp", "peak": "bell", "low_shelf": "ls", "high_shelf": "hs"}[op["eq_type"]]
    hz = asked.take("hz", float(op["hz"]), track).value
    if kind in ("hp", "lp"):
        return f"{kind}={hz:g}"
    n = asked.take("gain", float(op.get("gain_db", 0.0)), track)
    if not n.way:
        raise Unclear(f"{n.value:g} dB more or less at {hz:g} Hz?")
    return f"{kind}={hz:g},{n.way * n.value:g}"


STEREO = {"side", "sides", "stereo", "wide", "wider", "width", "narrow", "narrower", "mono", "hard"}


def _pan_is_nobodys(project: Project, said: Said, op: dict[str, Any]) -> bool:
    """Whether the model only repeats a pan that it was shown: the sentence asks for none, the answer changes something
    else, and the track is panned there as it is. A pan that would move the track is still asked about."""
    asks = said.words & (PANS | STEREO)
    if asks or len(op.keys() - {"op", "track", "pan"}) == 0:
        return False
    track = project.track(str(op["track"]))
    still = not (track.get("moves") or {}).get("pan")
    return still and math.isclose(float(op["pan"]), float(track["pan"]), abs_tol=5e-4)


def steps(project: Project, said: Said, answer: str) -> list[Step]:
    """The model's answer, held against the sentence. Raises `Unclear` where it says more than the sentence does, or
    less, and `CannotYet` for a command that zpkt daw has no edit for."""
    try:
        ops = json.loads(answer)["ops"]
        names = [op["op"] for op in ops]
    except (ValueError, KeyError, TypeError):
        raise Unclear("the model gave no edit for this. Say it in other words") from None
    asked, place, out = _Asked(said), _place(said), list[Step]()
    for op, name in zip(ops, names, strict=True):
        if name == "set_tempo":
            raise CannotYet(f"zpkt daw cannot change a song's tempo yet{_tempo(said, project.tempo)}")
        if name == "add_effect" and op["kind"] != "eq":
            raise CannotYet(f"zpkt daw cannot add a {op['kind']} device from words yet, only an EQ")
        if name in _WHY_NOT:
            raise CannotYet(f"zpkt daw cannot {_WHY_NOT[name]} yet")
        track = str(op["track"])
        if name == "set_mix":
            if place and _gradual(said):
                raise Unclear("the model took this for a jump. Say it as in: fade the pad to -20 dB over bars 9 to 16")
            if "volume_db" in op:
                out.append(Step("volume", track, bars=place, **_level(asked, float(op["volume_db"]), track)))
            if "pan" in op and not _pan_is_nobodys(project, said, op):
                out.append(Step("pan", track, to=_pan(asked, float(op["pan"]), track), bars=place))
            for number, field in enumerate(("send_space", "send_echo"), 1):
                if field in op:
                    out.append(Step("send", track, bars=place, send=number, **_send(asked, float(op[field]), track)))
        elif name == "add_effect":
            if place:
                raise CannotYet("a new EQ is there for the whole song. zpkt daw cannot add one for some bars yet")
            out.append(Step("eq", track, band=_eq(asked, op, track)))
        elif name == "add_mixer_automation":
            out.append(_fade(asked, op, place))
        else:
            raise Unclear(f"the model answered with a command that is not one of its own: {name}")
    out += [replace(step, track=name) for step in out for name in said.alike.get(step.track, [])]
    _whole(said, asked, out)
    return out


def _tempo(said: Said, now: float) -> str:
    """What the tempo would be, worked out here like any other sum."""
    n = next((n for n in said.numbers if n.unit in ("bpm", "")), None)
    if n is None or (n.step and not n.way):
        return ""
    return f" (from {now:g} to {now + n.way * n.value if n.step else n.value:g} BPM)"


SILENT_END = re.compile(r"\bfade\b.*\bout\b|\bto (?:silence|nothing)\b", re.I)
SILENT_START = re.compile(r"\bfade\b.*\bin\b|\bfrom (?:silence|nothing)\b", re.I)


def _fade(asked: _Asked, op: dict[str, Any], place: tuple[int, int] | None) -> Step:
    if place is None:
        raise Unclear("over which bars? As in: over bars 9 to 16")
    what = {"Volume": "volume", "Pan": "pan"}.get(op["param"], "send")
    ends = [float(point[1]) for point in (op["points"][0], op["points"][-1])]
    if len(op["points"]) != 2:
        raise Unclear("say where the fade begins and where it ends, as in: from -12 dB to 0 dB over bars 9 to 16")
    track, values = str(op["track"]), list[float | None]()
    for k, value in enumerate(ends):
        try:
            n = asked.take(what, value, track, anywhere=True)
        except Unclear:
            quiet = SILENT_END if k else SILENT_START
            if quiet.search(asked.said.text):
                values.append(-math.inf)
            elif k and not (what == "volume" and SILENT_START.search(asked.said.text)):
                raise
            else:
                values.append(None)  # it does not say: where it stands now
            continue
        minus = n.way < 0 if what == "pan" else n.signed and n.way < 0
        values.append(-_scaled(what, n)[0] if minus else _scaled(what, n)[0])
    send = 1 + RETURNS.index(op["param"]) if what == "send" else 0
    db = what == "volume" or (what == "send" and any(n.unit == "db" for n in asked.said.numbers))
    by = None if values[1] is not None else 0.0
    return Step("fade", track, to=values[1], by=by, begin=values[0], bars=place, send=send, db=db, what=what)


def _whole(said: Said, asked: _Asked, made: Sequence[Step], negated: bool = True) -> None:
    """Is all that the sentence says in what was understood? `negated`: the model does not know "don't"."""
    if negated and said.words & {"don't", "dont", "not", "except", "without", "unless", "undo"}:
        raise Unclear("say only what should change, one edit at a time")
    missing = [name for name in said.tracks if name not in {step.track for step in made}]
    if missing:
        raise Unclear(f"what should happen to {', '.join(missing)}? Say one edit at a time")
    if asked.left:
        n = asked.left[0]
        raise Unclear(f"what is the {n.value:g}{' ' + n.unit if n.unit else ''} for? Say one edit at a time")
    if said.goal is not None and not any(step.goal for step in made):
        raise CannotYet(
            "the model did not take this for a move or a copy. Say it as in: copy the clap in bars 9 to 16 to bar 25"
        )
    if any(sum((s.do, s.track, s.send, s.back) == (o.do, o.track, o.send, o.back) for o in made) > 1 for s in made):
        raise Unclear("two of the edits change the same thing. Say one edit at a time")


# ---- the edit lines ----------------------------------------------------------------------------------------------------


def _db(gain: float) -> float:
    return 20.0 * math.log10(gain) if gain > 0 else -math.inf


def _said_gain(gain: float) -> str:
    return "-inf" if gain <= 0 else f"{round(_db(gain), 2) + 0.0:g}dB"


@dataclass
class _Control:
    """A track's fader, pan or send: where it stands, and what is drawn on it."""

    field: str
    now: float
    drawn: list[list[Any]]
    way: Callable[[Any], Any]  # onto the scale on which it glides, and back
    back: Callable[[Any], Any]
    text: Callable[[float], str]

    def at(self, beat: float, after: bool) -> float:
        past = [e for e in self.drawn if e[0] < beat or (after and e[0] == beat)]
        rest = self.drawn[len(past) :]
        if not self.drawn:
            return self.now
        if not past or not rest:
            return float((past[-1] if past else rest[0])[1])
        (t0, v0), (t1, v1) = past[-1], rest[0]
        one, other = float(self.way(v0)), float(self.way(v1))
        return float(self.back(one + (other - one) * (beat - t0) / (t1 - t0)))


def _control(track: Track, step: Step) -> _Control:
    what = step.what if step.do == "fade" else step.do

    def flat(value: Any) -> Any:
        return value

    moves = track.get("moves") or {}
    if what == "volume":
        return _Control(
            "volume", track["volume"], moves.get("volume", []), native.fader_way, native.fader_gain, _said_gain
        )
    if what == "pan":
        return _Control("pan", track["pan"], moves.get("pan", []), flat, flat, lambda v: f"{round(v, 3) + 0.0:g}")
    if not 1 <= step.send <= len(track["sends"]):
        raise Unclear(f"{track['name']} has no send {step.send}: it has {len(track['sends'])}")
    drawn = (track.get("send_moves") or {}).get(str(step.send - 1), [])
    return _Control(
        f"send{step.send}", track["sends"][step.send - 1], drawn, native.send_way, native.send_gain, _said_gain
    )


def _new(step: Step, control: _Control) -> Callable[[float], float]:
    """What a step makes of a value."""
    decibels = control.field != "pan" and step.db

    def worked(value: float) -> float:
        if step.by is not None:
            if value <= 0:
                raise Unclear(f"{step.track} is silent there, so there is no level to change. Say 'to -12 dB'")
            new = value * 10.0 ** (step.by / 20.0)
        else:
            assert step.to is not None
            new = 10.0 ** (step.to / 20.0) if decibels else step.to
        top = 1.0 if control.field != "volume" else TOP
        if new > top * 1.0005:
            raise Unclear(
                f"that would be {_said_gain(new)}, and the {control.field} of {step.track} ends at {_said_gain(top)}"
            )
        return min(new, top)

    return worked


def _points(points: Sequence[tuple[float, float]], text: Callable[[float], str]) -> str:
    kept = [p for k, p in enumerate(points) if k == 0 or points[k - 1] != p]
    return " ".join(f"{beat:g}:{text(value)}" for beat, value in kept)


def _moved(step: Step) -> str:
    assert step.bars is not None
    span = f"{(step.bars[0] - 1) * BAR:g} {step.bars[1] * BAR:g}"
    return f"{step.track}: {step.do} {span}" + (f" to {(step.goal - 1) * BAR:g}" if step.goal else "")


def _switched(project: Project, track: Track, step: Step) -> list[str]:
    """A mute, or its end. What is drawn on the switch elsewhere in the song stays. A mute of the whole song has no place
    for it, so the track then plays everywhere once it is back."""
    new, drawn = step.do == "unmute", (track.get("moves") or {}).get("on") or []
    take_away = [f"{step.track}.on@"] if drawn else []
    if step.bars is None:
        return [*take_away, f"{step.track}.on={'true' if new else 'false'}"]
    begin, end, last = (step.bars[0] - 1) * BAR, step.bars[1] * BAR, project.end_beat()

    def was(beat: float) -> bool:
        past = [on for at, on in drawn if at <= beat]
        return bool(past[-1] if past else drawn[0][1] if drawn else track["on"])

    beats = {0.0, begin, *([end] if end < last else []), *(float(at) for at, _on in drawn if at > 0)}
    points = list[tuple[float, bool]]()
    for beat in sorted(beats):
        on = new if begin <= beat < end else was(beat)
        if not points or points[-1][1] != on:
            points.append((beat, on))
    if len(points) == 1:  # there is nothing to draw
        return [*take_away, f"{step.track}.on={'true' if points[0][1] else 'false'}"]
    return [f"{step.track}.on@ " + " ".join(f"{beat:g}:{'on' if on else 'off'}" for beat, on in points)]


def lines(project: Project, made: Sequence[Step]) -> list[str]:
    """The steps as lines of `zpkt.daw.edits`, with each sum done from the project's own values."""
    out = []
    for step in made:
        track = project.track(step.track)
        if step.do == "eq":
            beats = f" beats={(step.bars[0] - 1) * BAR:g}-{step.bars[1] * BAR:g}" if step.bars else ""
            out.append(f"{step.track}/+device eq {step.band}{beats}")
            continue
        if step.do in ("mute", "unmute", "cut", "move", "copy"):
            out += _switched(project, track, step) if step.do.endswith("mute") else [_moved(step)]
            continue
        if step.back:
            step = replace(step, send=1 + [t["name"] for t in project.returns].index(step.back))
        c = _control(track, step)
        new = _new(step, c)
        drawn = [(max(0.0, float(e[0])), float(e[1])) for e in c.drawn]
        if step.bars is None:
            if not drawn:
                out.append(f"{step.track}.{c.field}={c.text(new(c.now))}")
            elif step.by is None:
                raise Unclear(
                    f"the {c.field} of {step.track} moves in this song. Say the bars, or a change like 'by -3 dB'"
                )
            else:
                out.append(f"{step.track}.{c.field}@ {_points([(b, new(v)) for b, v in drawn], c.text)}")
            continue
        begin, end = (step.bars[0] - 1) * BAR, step.bars[1] * BAR
        into, onward = c.at(begin, False), c.at(end, True)
        points = [p for p in drawn if p[0] < begin] or [(0.0, into)] * (begin > 0)
        points += [(begin, into)] * (begin > 0)
        if step.do == "fade":
            first = _new(replace(step, to=step.begin, by=None), c)(1.0) if step.begin is not None else c.at(begin, True)
            points += [(begin, first), (end, new(c.at(end, False)))]  # and there it stays, unless more is drawn
        else:
            inner = [p for p in drawn if begin < p[0] < end]
            points += [(begin, new(c.at(begin, True))), *((b, new(v)) for b, v in inner), (end, new(c.at(end, False)))]
        if (drawn or step.do != "fade") and end < project.end_beat():
            points += [(end, onward), *(p for p in drawn if p[0] > end)]
        out.append(f"{step.track}.{c.field}@ {_points(points, c.text)}")
    return out


# ---- is it the same edit? --------------------------------------------------------------------------------------------


def plainly(points: list[list[Any]]) -> list[list[Any]]:
    """An envelope without the points that change nothing: one that stands as high as both its neighbours."""
    out: list[list[Any]] = []
    for k, (beat, value) in enumerate(points):
        sides = [points[i][1] for i in (k - 1, k + 1) if 0 <= i < len(points)]
        if k == 0 or not all(alike(value, side) for side in sides):
            out.append([0.0 if k == 0 else beat, value])
    return out


def mix_of(project: Project) -> dict[str, Any]:
    """The song's real mix, to be written down beside what the model read, which has stand-ins for it (`spec`)."""

    def db(gain: float) -> float | None:
        return round(_db(gain), 2) + 0.0 if gain > 0 else None  # None: silent

    return {
        "tempo": project.tempo,
        "bars": math.ceil(project.end_beat() / BAR),
        "tracks": [
            {"name": t["name"], "kind": t["kind"], "db": db(t["volume"]), "pan": round(t["pan"], 3) + 0.0,
             "sends": [db(gain) for gain in t["sends"]],
             "moves": sorted([*(t.get("moves") or {}), *(f"send{int(k) + 1}" for k in t.get("send_moves") or {})])}
            for t in project.tracks
        ],
    }  # fmt: skip


def heard_as(project: Project, lines: list[str]) -> list[Track]:
    """The project's tracks with these edits, each envelope in its shortest form."""
    tracks = edits.apply(project, lines).tracks
    for track in tracks:
        for moves in (track.get("moves"), track.get("send_moves")):
            for what, points in (moves or {}).items():
                (moves or {})[what] = plainly(points)
    return tracks


def alike(one: Any, other: Any) -> bool:
    """The same project, up to the last bit of a sum."""
    if isinstance(one, dict) and isinstance(other, dict):
        skip = {"drawn", "name", "xml", "print"}
        return all(k in skip or alike(one.get(k), other.get(k)) for k in {*one, *other})
    if isinstance(one, list) and isinstance(other, list):
        return len(one) == len(other) and all(map(alike, one, other))
    if isinstance(one, float | int) and isinstance(other, float | int):
        return math.isclose(one, other, rel_tol=2e-3, abs_tol=1e-3)
    return bool(one == other)


# ---- all of it ---------------------------------------------------------------------------------------------------------


def understood(project: Project, asked: str, model: Model, first: str) -> list[str]:
    """The edit lines a sentence stands for. They are tried on a copy of the project, which stays as it is. `first` is
    the first form's opening sentence; without one the model is taken for the second form (zpkt.daw.say_daw), and with
    the third form's own for that one (zpkt.daw.say_several)."""
    from zpkt.daw import say_daw, say_several

    if first == say_several.FIRST:
        return _new_ones(project, say_several.or_nothing(say_several.understood(project, asked, model)))
    said = read(project, asked)
    if not said.tracks and not said.words & {"tempo", "bpm", "faster", "slower", "speed"}:
        names = [t["name"] for t in project.tracks if t["kind"] not in ("return", "main")]
        more = f" and {len(names) - 12} more" if len(names) > 12 else ""
        raise Unclear(f"which track? This song has {', '.join(names[:12])}{more}")
    _place(said)  # two places are asked about before the model is
    if first:
        meant = steps(project, said, model(prompt(project, said, first), schema(said)))
    else:
        meant = say_daw.steps(said, model(say_daw.prompt(project, said), say_daw.schema(said)), project.tempo)
    return _new_ones(project, lines(project, meant))


def _new_ones(project: Project, made: list[str]) -> list[str]:
    """The lines, if they change the song."""
    if any(";" in line for line in made):
        raise CannotYet("a track with ';' in its name cannot be edited this way")
    tried = substitute.edited(project, made, lambda _line: None)
    if tried.data["tracks"] == substitute.applied(project, lambda _line: None).data["tracks"]:
        raise Unclear("it is like that already")
    return made


TRIED = {  # orders that a model of any form was trained on. The first form has no muting, and only the third two places
    "lower the Hats by 3 dB": "Hats.volume=-9dB",
    "set the Clap to -7 dB": "Clap.volume=-7dB",
    "pan the Hats 30% left": "Hats.pan=-0.3",
    "mute the Clap": "Clap.on=false",
    "mute the Hats in bars 9 to 16 and the Clap in bars 33 to 40": "Hats.on@ 0:on 32:off 64:on; Clap.on@ 0:on 128:off 160:on",
}


def _two_tracks() -> Project:
    def track(ident: int, name: str, kind: str) -> dict[str, Any]:
        clip = {"kind": "midi", "name": name, "start": 0.0, "end": 256.0, "loop_start": 0.0, "loop_end": 256.0,
                "start_rel": 0.0, "loop_on": False, "notes": []}  # fmt: skip
        return {"id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 10 ** (-6 / 20), "pan": 0.0,
                "on": True, "xml": "", "flags": [], "sends": [], "devices": [],
                "clips": [clip] if kind == "midi" else []}  # fmt: skip

    tracks = [track(1, "Hats", "midi"), track(2, "Clap", "midi"), track(MAIN_ID, "Main", "main")]
    return Project("/nowhere", {"version": 1, "name": "tried", "tempo": 120.0, "tracks": tracks, "source": {}})


def form(rig: config.Rig, model: Model, name: str = "") -> str:
    """The opening sentence that the model at `edit_model_url` reads: `edit_model_prompt` for the first form, "" for the
    second, `say_several.FIRST` for the third. Somebody else may load another model there at any time, and in the wrong
    form its answers mean nothing. So each model is tried once on the orders above, in every form, and what it reads is
    written down. A model that reads none is no model for `zpkt daw`, and that is said."""
    from zpkt.daw import say_several

    if not rig.edit_model_url:
        return rig.edit_model_prompt  # a file of the rig's own, set beside its sentence
    name = name or whose(rig)
    file, held = runs.home() / "edit-model-forms.json", dict[str, str]()
    with contextlib.suppress(OSError):
        stamp = Path(name).stat()
        name = f"{name} {stamp.st_size} {stamp.st_mtime_ns}"  # trained again under the same name
    with contextlib.suppress(OSError, ValueError):
        held = json.loads(file.read_text())
    if name in held and held[name] in ("", rig.edit_model_prompt, say_several.FIRST):
        return held[name]
    song, right = _two_tracks(), dict[str, int]()
    for first in dict.fromkeys((rig.edit_model_prompt, "", say_several.FIRST)):
        right[first] = 0
        for asked, line in TRIED.items():
            with contextlib.suppress(Unclear, CannotYet):
                right[first] += understood(song, asked, model, first) == line.split("; ")
    best = max(right, key=lambda first: right[first])  # of two that are as good, the one that is set
    if right[best] < 2:
        raise ProjectError(f"the model there does not read what zpkt daw writes: {name.split(' ')[0]}")
    held[name] = best
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_name(f".{file.name}.{os.getpid()}")
    tmp.write_text(json.dumps(held, indent=1))
    os.replace(tmp, file)
    return best


def the_rigs(rig: config.Rig, model: str = "", device: str = "", timeout: float = 60.0) -> Model:
    """The rig's model: the one a server holds in memory (`edit_model_url`), else a file that is read each time. A
    `model` that is named is always read from its file."""
    if rig.edit_model_url and not model:
        return served(rig.edit_model_url, timeout)
    return local(model or rig.edit_model, rig.edit_model_runner, device, timeout)


def whose(rig: config.Rig) -> str:
    """Which model answers: the file that the server at `edit_model_url` holds, else `edit_model`."""
    if not rig.edit_model_url:
        return rig.edit_model
    door = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with door.open(rig.edit_model_url.rstrip("/") + "/props", timeout=2) as answer:
            return str(json.loads(answer.read())["model_path"])
    except (OSError, ValueError, KeyError, TypeError):
        return rig.edit_model_url


def served(url: str, timeout: float = 60.0, timed: list[dict[str, float]] | None = None) -> Model:
    """The model that a `llama-server` on this machine holds open: no file is read, so it answers sooner. `timed` gets
    the server's own times for each answer of a chat: how many tokens it read and wrote, and for how long."""
    door = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # it is on this machine, behind no proxy

    def chat(said: list[dict[str, str]], form: dict[str, Any]) -> str:
        """Several messages: the server knows how its model is told them, and how it is told not to think first."""
        body = {"messages": said, "temperature": 0, "top_k": 1, "max_tokens": 1500, "cache_prompt": True,
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_schema", "json_schema": {"name": "edits", "schema": form}}}  # fmt: skip
        head = {"Content-Type": "application/json"}
        try:
            asked = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(), head)
            with door.open(asked, timeout=timeout) as answer:
                got = json.loads(answer.read())
                if timed is not None:
                    timed.append(got.get("timings", {}))
                return str(got["choices"][0]["message"]["content"]).strip()
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            raise ProjectError(f"no answer from the edit model at {url}: {exc}") from None

    def ask(text: Any, form: dict[str, Any]) -> str:
        if not isinstance(text, str):
            return chat(text, form)
        body = {"prompt": text, "json_schema": form, "temperature": 0, "top_k": 1, "n_predict": 256,
                "cache_prompt": True, "stop": ["<|im_end|>"]}  # fmt: skip
        head = {"Content-Type": "application/json"}
        try:
            asked = urllib.request.Request(url.rstrip("/") + "/completion", json.dumps(body).encode(), head)
            with door.open(asked, timeout=timeout) as answer:
                return str(json.loads(answer.read())["content"]).strip()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectError(f"no answer from the edit model at {url}: {exc}") from None

    return ask


def local(model: str, runner: str = "llama-completion", device: str = "", timeout: float = 60.0) -> Model:
    """The model on this machine: `runner` starts for each sentence, reads the file and answers."""
    if not model:
        raise ProjectError("no model: set edit_model or edit_model_url in rig.toml (see zpkt.daw.say)")
    file, program = Path(model).expanduser(), shutil.which(str(Path(runner).expanduser()))
    if not file.is_file():
        raise ProjectError(f"no model at {file}: edit_model in rig.toml names it")
    if program is None:
        raise ProjectError(f"{runner} is not there: it comes with llama.cpp (brew install llama.cpp)")

    def ask(text: Any, form: dict[str, Any]) -> str:
        if not isinstance(text, str):
            raise ProjectError("a model for several edits is asked through a llama-server: set edit_model_url")
        with tempfile.NamedTemporaryFile("w", suffix=".json") as held:
            json.dump(form, held)
            held.flush()
            asked = [program, "-m", str(file), "-jf", held.name, "-no-cnv", "--no-display-prompt", "--temp", "0",
                     "-n", "256", *(["-dev", device] if device else []), "-p", text]  # fmt: skip
            try:
                ran = subprocess.run(asked, capture_output=True, text=True, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                raise ProjectError(f"the model did not answer within {timeout:g} s") from None
        if ran.returncode:
            raise ProjectError(f"{runner} failed: {ran.stderr.strip()[-300:]}")
        return re.sub(r"(?:\[end of text\]|<\|im_end\|>)\s*$", "", ran.stdout.strip()).strip()

    return ask
