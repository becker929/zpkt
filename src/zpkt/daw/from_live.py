"""What an agent did to a song in Ableton Live, as edits of zpkt daw where there is one that does the same.

Most of the edits in old transcripts were made in Live: a batch of steps, or a few lines of Python for Live's own
interpreter. A person who approves examples (zpkt.daw.examples) should see them as "Hats 3 dB quieter" and not as code.

    read('t = find_track("Hats")\\nt.mixer_device.volume.value -= 0.05')  ->  [Hats 2 dB quieter], nothing left

The code is never run. It is read as text: names of tracks, faders, pans, mutes and the tempo, numbers, and loops over
a list that stands in the code. Everything else it changes is counted under a name of ours (`left`), so that nobody
takes a part of what the agent did for all of it.
"""

from __future__ import annotations

import ast
import contextlib
import itertools
import json
import math
import re
import shlex
from collections import Counter
from collections.abc import Iterable
from typing import Any

from zpkt.daw import native

Edit = dict[str, Any]
Found = tuple[list[Edit], Counter[str]]
LEFT = {  # what else a call changes, by what its code or its step says
    "notes": r"add_new_notes|set_notes|remove_notes|apply_note_modifications|create_midi_clip|\bnotes?\b",
    "clips": r"\bclip\b|delete_clip|duplicate_clip|create_audio_clip|start_marker|end_marker|loop_(?:start|end)|warp",
    "a new device or sound": r"load_item|browser|load_device|insert_device|device load",
    "a device's knob": r"\.parameters\b|device set",
    "a new track": r"create_(?:midi|audio|return)_track|duplicate_track|delete_track",
    "drawn moves": r"envelope|insert_step|automat",
}
MIXER = {"volume": "level", "panning": "pan"}
CODE_OF_MIXER = r"mixer_device|\.mute\b|\.tempo\b"
MOST_ROUNDS = 40  # of one loop


def read(text: str) -> Found:
    """The edits in one call to Live, and what else it changed."""
    left = Counter[str]()
    with contextlib.suppress(ValueError):
        got = json.loads(text)
        if isinstance(got, dict):
            return _steps(got, left)
    out = list[Edit]()
    for code in _codes(text):
        reader = _Reader()
        reader.block(code.body)
        out += reader.out
        left += reader.left
    for name, rule in LEFT.items():
        if re.search(rule, text, re.I):
            left[name] += 1
    return last(out), left


def last(edits: Iterable[Edit]) -> list[Edit]:
    """Without the edits that a later one wrote over."""
    out = list[Edit]()

    def about(edit: Edit) -> tuple[Any, ...]:
        return "mute" if edit["do"] == "unmute" else edit["do"], edit.get("track")

    for edit in edits:
        if "by" not in edit:  # a change adds to what was there before
            out = [e for e in out if about(e) != about(edit)]
        out.append(edit)
    return out


# ---- steps -------------------------------------------------------------------------------------------------------------


def _steps(got: dict[str, Any], left: Counter[str]) -> Found:
    """The steps of `change_live` and `propose_live` (zpkt.app.change)."""
    out = list[Edit]()
    for step in got.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if isinstance(step.get("code"), str):
            more, rest = read(step["code"])
            out += more
            left += rest
            continue
        track, _slash, what = str(step.get("set") or "").rpartition("/")
        value = step.get("to")
        edit = _mixer(track, what, float(value)) if track and isinstance(value, int | float) else None
        if edit and "/" not in track:
            out.append(edit)
        elif "clips" in step or "warp" in step:
            left["clips"] += 1
        elif "new_track" in step:
            left["a new track"] += 1
        else:
            left["a device's knob" if "set" in step else "a new device or sound"] += 1
    return last(out), left


def _mixer(track: str, what: str, value: float) -> Edit | None:
    """A fader, a pan or a mute as Live holds it: 0.85 is 0 dB."""
    what = {"pan": "panning"}.get(what, what)
    if what == "volume":
        db = 20.0 * math.log10(max(1e-9, float(native.fader_gain(value))))
        return (
            {"do": "level", "track": track, "to": round(db, 1) + 0.0} if value > 0 else {"do": "mute", "track": track}
        )
    if what == "panning":
        side = "left" if value < 0 else "right"
        return {"do": "pan", "track": track, "side": side, "far": round(abs(value), 2)} if value else {
            "do": "pan", "track": track, "side": "center"}  # fmt: skip
    if what == "mute":
        return {"do": "mute" if value else "unmute", "track": track}
    return None


# ---- code --------------------------------------------------------------------------------------------------------------


def _codes(text: str) -> list[ast.Module]:
    """The pieces of Python in a call: it all, an argument of a command, or what stands between <<EOF and EOF."""
    tried = [text, *re.findall(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n(.*?)(?:\n\1\b|\Z)", text, re.S)]
    pieces = [piece if isinstance(piece, str) else piece[1] for piece in tried]
    for whole in (text, text + "'"):  # one that was cut short has lost its last quote
        with contextlib.suppress(ValueError):
            pieces += [word for word in shlex.split(whole) if "\n" in word or "=" in word or "(" in word]
            break
    out, seen = list[ast.Module](), set[str]()
    while pieces:
        piece = pieces.pop(0)
        if piece in seen or not re.search(CODE_OF_MIXER, piece):
            continue
        seen.add(piece)
        code = _parsed(piece)
        if code is None:
            continue
        inner = [n.value for n in ast.walk(code) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        found = [s for s in inner if re.search(CODE_OF_MIXER, s)]  # code for Live inside a script
        pieces += found
        if not found:
            return [*out, code]
        out.append(code)
    return out


def _parsed(text: str) -> ast.Module | None:
    """Long code was cut short when it was written down: then as many of its lines as make sense."""
    lines = text.splitlines()
    for end in range(len(lines), max(0, len(lines) - MOST_ROUNDS), -1):
        with contextlib.suppress(SyntaxError, ValueError, RecursionError, MemoryError):
            return ast.parse("\n".join(lines[:end]))
    return None


class _Reader:
    """Goes through the code from top to bottom and keeps what each name stands for: a number, a text, a list of those,
    or {"tracks": [names]} with the `field` of the mixer."""

    def __init__(self) -> None:
        self.names: dict[str, Any] = {}
        self.out: list[Edit] = []
        self.left: Counter[str] = Counter()

    def block(self, body: Iterable[ast.stmt]) -> None:
        for one in body:
            self.statement(one)

    def statement(self, one: ast.stmt) -> None:
        if isinstance(one, ast.Assign):
            for target in one.targets:
                self.assign(target, one.value)
        elif isinstance(one, ast.AugAssign) and isinstance(one.op, ast.Add | ast.Sub):
            step = self.value(one.value)
            if isinstance(step, int | float):
                self.write(one.target, by=-step if isinstance(one.op, ast.Sub) else step)
        elif isinstance(one, ast.For):
            rounds = self.value(one.iter)
            for item in rounds[:MOST_ROUNDS] if isinstance(rounds, list) else [None]:
                self.bind(one.target, item)
                self.block(one.body)
        elif isinstance(one, ast.If):
            was = dict(self.names)
            self.names |= self.named(one.test)
            self.block(one.body)
            self.names = was
            self.block(one.orelse)
        elif isinstance(one, ast.With | ast.Try):  # not a function: what it does depends on who calls it
            self.block(one.body)

    def bind(self, target: ast.expr, item: Any) -> None:
        if isinstance(target, ast.Name):
            self.names[target.id] = item
        elif isinstance(target, ast.Tuple) and isinstance(item, list):
            for one, part in zip(target.elts, item, strict=False):
                self.bind(one, part)

    def assign(self, target: ast.expr, given: ast.expr) -> None:
        if isinstance(target, ast.Name):
            self.names[target.id] = self.value(given)
            return
        while (
            isinstance(given, ast.Call)
            and isinstance(given.func, ast.Name)
            and given.func.id in ("min", "max", "float")
        ):
            moving = [a for a in given.args if not isinstance(self.value(a), int | float)]
            if len(moving) != 1:
                break
            given = moving[0]  # max(0.0, fader.value - 0.05)
        if isinstance(given, ast.BinOp) and isinstance(given.op, ast.Add | ast.Sub) and self.value(given.left) is None:
            step = self.value(given.right)
            if isinstance(step, int | float) and isinstance(given.left, ast.Attribute):
                return self.write(target, by=-step if isinstance(given.op, ast.Sub) else step)
        self.write(target, to=self.value(given), given=given)

    def write(self, target: ast.expr, to: Any = None, by: float | None = None, given: ast.expr | None = None) -> None:
        if not isinstance(target, ast.Attribute):
            return
        if target.attr == "tempo":
            if isinstance(to, int | float) and 20 <= to <= 999:
                self.out.append({"do": "tempo", "to": to})
            return
        spot = self.value(target.value)
        if target.attr == "mute" and isinstance(to, bool | int):
            field, tracks = "mute", spot.get("tracks") if isinstance(spot, dict) else None
        elif target.attr == "value" and isinstance(spot, dict) and "field" in spot:
            field, tracks = spot["field"], spot["tracks"]
        elif target.attr in ("mute", "value") and "mixer_device" in ast.unparse(target):
            field, tracks = "mixer", None
        else:
            return
        if not tracks:
            self.left["a track by its number"] += 1
            return
        in_db = isinstance(given, ast.Call) and re.search(r"db", ast.unparse(given.func), re.I) and len(given.args) == 1
        if (
            in_db and given and isinstance(given, ast.Call) and field == "volume"
        ):  # fader(-3), as a helper of the code's
            size = self.value(given.args[0])
            self.out += [{"do": "level", "track": t, "to": size} for t in tracks if isinstance(size, int | float)]
        elif by is not None and field == "volume":
            self.out += [{"do": "level", "track": t, "by": round(40.0 * by, 1) + 0.0} for t in tracks if by]
        elif by is None and isinstance(to, bool | int | float):
            self.out += [edit for t in tracks if (edit := _mixer(t, field, float(to)))]
        else:
            self.left["a value that the code works out"] += 1

    def value(self, given: ast.expr | None) -> Any:
        """What an expression stands for, or None."""
        match given:
            case ast.Constant(value=value):
                return value
            case ast.Name(id=name):
                return self.names.get(name)
            case ast.UnaryOp(op=ast.USub(), operand=inner):
                value = self.value(inner)
                return -value if isinstance(value, int | float) else None
            case ast.BinOp(left=left, op=op, right=right):
                one, other = self.value(left), self.value(right)
                if isinstance(one, int | float) and isinstance(other, int | float):
                    return _worked_out(one, op, other)
            case ast.List(elts=parts) | ast.Tuple(elts=parts) | ast.Set(elts=parts):
                return [self.value(part) for part in parts]
            case ast.Dict(keys=keys, values=values):
                return {"pairs": [[self.value(k), self.value(v)] for k, v in zip(keys, values, strict=True)]}
            case ast.Call(func=ast.Attribute(value=inner, attr="items")):
                held = self.value(inner)
                return held.get("pairs") if isinstance(held, dict) else None
            case ast.Call(func=ast.Name(id="next"), args=[ast.GeneratorExp() as some, *_]):
                return self.value(some)
            case ast.Call(args=[inner, *_]):  # find_track("Hats")
                name = self.value(inner)
                if isinstance(name, str) and not re.search(
                    r"param|device|print|getattr", ast.unparse(given)[:40], re.I
                ):
                    return {"tracks": [name]}
            case ast.GeneratorExp(generators=[one, *_]) | ast.ListComp(generators=[one, *_]):
                found = [name for test in one.ifs for held in self.named(test).values() for name in held["tracks"]]
                return {"tracks": found} if found and "track" in ast.unparse(one.iter) else None
            case ast.Subscript(value=inner, slice=index):
                held, at = self.value(inner), self.value(index)
                if isinstance(at, str):  # by_name["Hats"]
                    return {"tracks": [at]}
                if isinstance(held, list) and isinstance(at, int) and -len(held) <= at < len(held):
                    return held[at]
                return held if isinstance(held, dict) and at == 0 else None
            case ast.Attribute(value=inner, attr=field):
                if field == "master_track" or (isinstance(inner, ast.Name) and inner.id == "master"):
                    return {"tracks": ["Main"]}
                held = self.value(inner)
                if isinstance(held, dict) and "tracks" in held and field in ("mixer_device", *MIXER):
                    return held | ({"field": field} if field in MIXER else {})
        return {"tracks": ["Main"]} if isinstance(given, ast.Name) and given.id == "master" else None

    def named(self, test: ast.expr) -> dict[str, Any]:
        """`if t.name == "Hats"`: inside, t is that track."""
        out = dict[str, Any]()
        for one in ast.walk(test):
            if not isinstance(one, ast.Compare) or len(one.ops) != 1 or not isinstance(one.ops[0], ast.Eq | ast.In):
                continue
            for side, other in itertools.permutations([one.left, one.comparators[0]]):
                names = [n.value.id for n in ast.walk(side) if isinstance(n, ast.Attribute) and n.attr == "name"
                         and isinstance(n.value, ast.Name)]  # fmt: skip
                said = self.value(other)
                said = [s for s in (said if isinstance(said, list) else [said]) if isinstance(s, str) and s]
                if names and said:
                    out[names[0]] = {"tracks": said}
        return out


def _worked_out(one: float, op: ast.operator, other: float) -> float | None:
    with contextlib.suppress(ArithmeticError, ValueError):
        match op:
            case ast.Add():
                return one + other
            case ast.Sub():
                return one - other
            case ast.Mult():
                return one * other
            case ast.Div():
                return one / other
            case ast.Pow() if abs(one) <= 100 and abs(other) <= 10:
                return float(one**other)
    return None
