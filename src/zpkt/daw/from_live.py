"""What an agent did to a song in Ableton Live, as edits of zpkt daw where there is one that does the same.

Most of the edits in old transcripts were made in Live: a batch of steps, or a few lines of Python for Live's own
interpreter. A person who approves examples (zpkt.daw.examples) should see them as "Hats 3 dB quieter" and not as code.

    read('t = find_track("Hats")\\nt.mixer_device.volume.value -= 0.05')  ->  [Hats 2 dB quieter], nothing left

    python -m zpkt.daw.from_live      reads every such call in <data_dir>/daw/transcripts.jsonl, and writes live-edits.jsonl
                                      beside it: {"id": fingerprint(text, tracks), "edits", "left"}. The pages of the zpkt
                                      program take the readings from there, since only Python can read this code

The code is never run. It is read as text: names of tracks and devices, faders, knobs, numbers, loops over a list that
stands in the code, and functions that it defines itself. Notes, clips, new tracks, new devices and drawn moves are told
too, as edits that only an agent can make (zpkt.daw.by_agent): where they were made, not each note. What else it changes is
counted under a name of ours (`left`), so that nobody takes a part of what the agent did for all of it.
"""

from __future__ import annotations

import ast
import contextlib
import itertools
import json
import math
import os
import re
import shlex
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from zpkt.daw import by_agent, native, runs
from zpkt.daw.model import fingerprint

Edit = dict[str, Any]
Found = tuple[list[Edit], Counter[str]]
NOTES, CLIPS, SOUND, KNOB, TRACK, DRAWN = (
    "notes", "clips", "a new device or sound", "a device's knob", "a new track", "drawn moves",
)  # fmt: skip
CALLS = {  # what a call changes, by the name of what is called
    NOTES: r"add_new_notes|set_notes\w*|remove_notes\w*|apply_note_modifications|replace_selected_notes|create_midi_clip"
           r"|create_clip|quantize\w*",
    CLIPS: r"delete_clip|duplicate_clip\w*|create_audio_clip|duplicate_loop|duplicate_region|crop|move_clip\w*",
    SOUND: r"load_item|load_device|insert_device|load_to|delete_device|duplicate_device|move_device",
    TRACK: r"create_(?:midi|audio|return)_track|duplicate_track|delete_track|delete_return_track",
    DRAWN: r"insert_step|clear_envelope|clear_all_envelopes",
}  # fmt: skip
OF_A_CLIP = {
    "start_marker", "end_marker", "loop_start", "loop_end", "looping", "warping", "warp_mode", "gain", "pitch_coarse",
    "pitch_fine", "muted", "ram_mode",
}  # fmt: skip
MIXER = {"volume": "level", "panning": "pan"}
SET_ON_A_CLIP = r"(?<!\bsong)\.(?:" + "|".join(sorted(OF_A_CLIP)) + r")\s*=(?!=)"
CODE_FOR_LIVE = re.compile(  # a text with none of these in it changes nothing that is told here
    r"mixer_device|\.mute\b|\.tempo\b|\.parameters\b|\b(?:" + "|".join(CALLS.values()) + r")\b|" + SET_ON_A_CLIP
)
COMMANDS = {("device", "load"): SOUND, ("device", "set"): KNOB, ("clip", "create"): NOTES}  # of `zpkt ableton_live`
MOST_ROUNDS = 40  # of one loop
MOST_STATEMENTS = 20_000  # of one call
DEEPEST = 4  # functions that call each other


class _Numbered(str):
    """A track that only its number tells. It has no name, so what was done to it is counted and not told."""


def read(text: str, tracks: Mapping[str, str] | None = None) -> Found:
    """The edits in one call to Live, and what else it changed. `tracks`: the names by their numbers, "0" the first, where
    they are known."""
    edits, left = _read(text, tracks or {})
    known = [edit for edit in edits if not isinstance(edit.get("track"), _Numbered)]
    left["a track by its number"] += len(edits) - len(known)
    return known, +left


def _track(number: str, tracks: Mapping[str, str]) -> str:
    return tracks.get(number) or _Numbered(f"track {int(number) + 1}")


def _read(text: str, tracks: Mapping[str, str]) -> Found:
    left = Counter[str]()
    with contextlib.suppress(ValueError):
        got = json.loads(text)
        if isinstance(got, dict):
            return _steps(got, left, tracks)
    command = _command(text, tracks)
    if command is not None:
        return command
    out, seen = list[Edit](), set[str]()
    for code in _codes(text):
        reader = _Reader(tracks)
        reader.block(code.body)
        reader.done()
        out += reader.out
        left += reader.left
        seen |= reader.seen
    for name, rule in CALLS.items():  # it stands in the text, but not where the reading came
        if name not in seen and re.search(rf"\b(?:{rule})\b", text):
            left[f"{name}, in code that is not read"] += 1
    if KNOB not in seen and re.search(r"\.parameters\b.*\.value\s*[-+]?=(?!=)", text, re.S):
        left[f"{KNOB}, in code that is not read"] += 1
    if CLIPS not in seen and re.search(SET_ON_A_CLIP, text):
        left[f"{CLIPS}, in code that is not read"] += 1
    return last(out), left


def last(edits: Iterable[Edit]) -> list[Edit]:
    """Without the edits that a later one wrote over."""
    out = list[Edit]()

    def about(edit: Edit) -> tuple[Any, ...]:
        do = {"unmute": "mute", "device_off": "device_on"}.get(edit["do"], edit["do"])
        return do, *(edit.get(name) for name in ("track", "return", "device", "knob", "what"))

    for edit in edits:
        old = [e for e in out if about(e) == about(edit)]
        if edit["do"] in ("notes", "clips", "draw") and old:  # many small ones on a track are one, over all their bars
            bars = [e["bars"] for e in (*old, edit) if e.get("bars")]
            over = {"bars": [min(a for a, _b in bars), max(b for _a, b in bars)]} if bars else {}
            out[out.index(old[0])] = {**old[0], **over}
            continue
        if "by" not in edit:  # a change adds to what was there before
            out = [e for e in out if about(e) != about(edit)]
        out.append(edit)
    return out


def _command(text: str, tracks: Mapping[str, str]) -> Found | None:
    """`device load`, `device set` and `clip create` of `zpkt ableton_live`, or None for anything else."""
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    kind = COMMANDS.get((words[0], words[1])) if len(words) > 2 else None
    if kind is None:
        return None
    plain, named = list[str](), list[tuple[str, str]]()
    rest = iter(words[2:])
    for word in rest:
        if word.startswith("--"):
            name, eq, value = word.partition("=")
            named.append((name, value if eq else next(rest, "")))
        else:
            plain.append(word)
    given, track = dict(named), plain[0] if plain else ""
    if not track:
        return [], Counter({kind: 1})
    track = _track(track, tracks) if track.isdigit() else track
    if kind == SOUND:
        return (
            ([{"do": "device", "track": track, "device": plain[1]}], Counter())
            if len(plain) > 1
            else ([], Counter({kind: 1}))
        )
    if kind == NOTES:
        with contextlib.suppress(ValueError):
            begin, size = float(given.get("--start", 0)), float(given.get("--beats", 32))
            return [{"do": "notes", "track": track, "bars": by_agent.around(begin, begin + size)}], Counter()
        return [{"do": "notes", "track": track}], Counter()
    pairs = [value.partition("=")[::2] for name, value in named if name == "--param"]
    with contextlib.suppress(ValueError, AttributeError):
        pairs += [(str(k), str(v)) for k, v in json.loads(given.get("--json", "{}")).items()]
    device = given.get("--device", "0")
    device = _numbered(int(device)) if device.isdigit() else device
    return [_knob(track, device, name, to=_number(value)) for name, value in pairs], Counter({} if pairs else {kind: 1})


def _number(text: str) -> float | None:
    with contextlib.suppress(ValueError):
        return float(text)
    return None


def _numbered(at: int) -> str:
    return f"device {at + 1}"


def _knob(track: str, device: str, knob: str, to: Any = None, by: Any = None) -> Edit:
    """A knob, and its value as Live holds it. The first one of every device is its switch."""
    if knob.lower() == "device on" and isinstance(to, bool | int | float):
        return {"do": "device_on" if to else "device_off", "track": track, "device": device}
    size = {"to": to} if isinstance(to, int | float) else {"by": by} if isinstance(by, int | float) and by else {}
    size = {name: round(float(value), 3) for name, value in size.items() if abs(value) <= 40_000}
    return {"do": "knob", "track": track, "device": device, "knob": knob, **size}


# ---- steps -------------------------------------------------------------------------------------------------------------


def _steps(got: dict[str, Any], left: Counter[str], tracks: Mapping[str, str]) -> Found:
    """The steps of `change_live` and `propose_live` (zpkt.app.change)."""
    out = list[Edit]()
    for step in got.get("steps") or []:
        if not isinstance(step, dict):
            continue
        if isinstance(step.get("code"), str):
            more, rest = _read(step["code"], tracks)
            out += more
            left += rest
            continue
        track, _slash, what = str(step.get("set") or "").rpartition("/")
        value = step.get("to")
        edit = _mixer(track, what, float(value)) if track and isinstance(value, int | float) else None
        if edit and "/" not in track:
            out.append(edit)
        elif bigger := _step(step):
            out.append(bigger)
        else:
            left[KNOB if "set" in step else CLIPS if "clips" in step or "warp" in step else "something else"] += 1
    return last(out), left


def _step(step: dict[str, Any]) -> Edit | None:
    """A step that changes more than a fader."""
    track = str(step.get("track") or "")
    if "set" in step:
        name, _slash, knob = str(step["set"]).rpartition("/")
        track, _slash, device = name.partition("/")
        return _knob(track, device, knob, to=step.get("to")) if device else None
    if "new_track" in step and step.get("name"):
        return {"do": "track", "track": str(step["name"])}
    if "warp" in step:
        return {"do": "clips", "track": str(step["warp"])}
    if "clips" in step:
        return {"do": "clips", "track": ", ".join(str(x) for x in step.get("lanes") or [step["clips"]])}
    if "add" in step and track:
        return {"do": "device", "track": track, "device": str(step["add"])}
    if "remove" in step and track:
        return {"do": "remove", "track": track, "device": str(step["remove"])}
    if "device" in step and track and isinstance(step.get("on"), bool):
        return {"do": "device_on" if step["on"] else "device_off", "track": track, "device": str(step["device"])}
    return None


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
        if piece in seen or not CODE_FOR_LIVE.search(piece):
            continue
        seen.add(piece)
        code = _parsed(piece)
        if code is None:
            continue
        inner = [n.value for n in ast.walk(code) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        found = [s for s in inner if CODE_FOR_LIVE.search(s)]  # code for Live inside a script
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
    """Goes through the code from top to bottom and keeps what each name stands for: a number, a text, a list of those, or
    a place in the song. A place is {"tracks": [names]}, and as far as the code says it: the `field` of the mixer, the
    `device`, the `knob`, the `bars` of a clip, `what` an envelope moves. `of` says which list or thing it is so far:
    "devices", "parameters" or "clips"."""

    def __init__(self, tracks: Mapping[str, str]) -> None:
        self.tracks = tracks
        self.names: dict[str, Any] = {}
        self.functions: dict[str, ast.FunctionDef] = {}
        self.out: list[Edit] = []
        self.left: Counter[str] = Counter()
        self.seen: set[str] = set()  # the kinds of change that the reading came past
        self.new: list[dict[str, Any]] = []  # tracks that the code made, which get their name later
        self.selected: Any = None  # the track that a new device goes to
        self.returned: Any = None
        self.statements = self.depth = 0

    def done(self) -> None:
        self.left[TRACK] += sum("tracks" not in one for one in self.new)
        self.left += Counter()  # without the zeros

    def missed(self, kind: str) -> None:
        self.seen.add(kind)
        self.left[kind] += 1

    def tell(self, do: str, place: Any, **more: Any) -> None:
        self.out += [{"do": do, "track": name, **more} for name in place["tracks"]]

    # ---- statements ----

    def block(self, body: Iterable[ast.stmt]) -> None:
        for one in body:
            self.statements += 1
            if self.statements <= MOST_STATEMENTS:
                self.statement(one)

    def statement(self, one: ast.stmt) -> None:
        if isinstance(one, ast.FunctionDef):  # read where it is called
            self.functions[one.name] = one
        elif isinstance(one, ast.Expr):
            self.called(one.value)
        elif isinstance(one, ast.Return) and one.value is not None:
            self.called(one.value)
            self.returned = self.value(one.value) if self.returned is None else self.returned
        elif isinstance(one, ast.Assign):
            self.called(one.value)
            for target in one.targets:
                self.assign(target, one.value)
        elif isinstance(one, ast.AugAssign) and isinstance(one.op, ast.Add | ast.Sub):
            step = self.value(one.value)
            if isinstance(step, int | float):
                self.write(one.target, by=-step if isinstance(one.op, ast.Sub) else step)
        elif isinstance(one, ast.For):
            for item in self.rounds(one.iter)[:MOST_ROUNDS]:
                self.bind(one.target, item)
                self.block(one.body)
        elif isinstance(one, ast.If):
            was, inside = dict(self.names), self.named(one.test)
            self.names |= inside
            self.block(one.body)
            self.names |= {name: was.get(name) for name in inside}  # what the body found stays: `hats = t`
            self.block(one.orelse)
        elif isinstance(one, ast.With | ast.Try | ast.While):
            self.block(one.body)

    def rounds(self, given: ast.expr) -> list[Any]:
        """What a loop goes over, one by one. [None]: nobody knows what."""
        counted = isinstance(given, ast.Call) and isinstance(given.func, ast.Name) and given.func.id == "enumerate"
        held = self.value(given.args[0] if counted and isinstance(given, ast.Call) and given.args else given)
        items = held if isinstance(held, list) else [held if isinstance(held, dict) and "of" in held else None]
        return [[n if isinstance(held, list) else None, item] for n, item in enumerate(items)] if counted else items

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

    # ---- what is written to ----

    def write(self, target: ast.expr, to: Any = None, by: float | None = None, given: ast.expr | None = None) -> None:
        if not isinstance(target, ast.Attribute):
            return
        if target.attr == "tempo":
            if isinstance(to, int | float) and 20 <= to <= 999:
                self.out.append({"do": "tempo", "to": to})
            return
        spot = self.value(target.value)
        place = spot if isinstance(spot, dict) else {}
        if target.attr == "selected_track":
            self.selected = to
        elif target.attr == "name" and isinstance(to, str) and any(spot is one for one in self.new):
            if "tracks" not in place:
                self.tell("track", {"tracks": [to]})
            place["tracks"] = [to]
        elif target.attr in OF_A_CLIP and ast.unparse(target.value) not in ("song", "self.song"):
            if place.get("of") == "clips" and place.get("tracks"):
                self.seen.add(CLIPS)
                self.tell("clips", place, **_bars_of(place))
            else:
                self.missed(CLIPS)
        elif target.attr == "value" and "device" in place and place.get("tracks"):
            self.knob(place, place.get("knob"), to, by)
        elif target.attr in ("mute", "value"):
            self.mixer(target, place, to, by, given)

    def knob(self, place: dict[str, Any], knob: str | None, to: Any, by: Any) -> None:
        if not knob:
            return self.missed(KNOB)
        self.seen.add(KNOB)
        found = [_knob(track, str(place["device"]), knob, to, by) for track in place["tracks"]]
        self.out += found
        if any(edit["do"] == "knob" and not {"to", "by"} & {*edit} for edit in found):
            self.left["a value that the code works out"] += 1

    def mixer(self, target: ast.Attribute, place: dict[str, Any], to: Any, by: Any, given: ast.expr | None) -> None:
        if target.attr == "mute" and isinstance(to, bool | int):
            field, tracks = "mute", place.get("tracks")
        elif target.attr == "value" and "field" in place:
            field, tracks = place["field"], place["tracks"]
        elif "mixer_device" in ast.unparse(target):
            field, tracks = "mixer", None
        elif target.attr == "value":
            return self.missed(KNOB)
        else:
            return
        if field == "sends":
            self.left["a send by its number"] += 1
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

    # ---- what is called ----

    def called(self, given: ast.expr) -> None:
        """What a call changes in the song."""
        if not isinstance(given, ast.Call):
            return
        if isinstance(given.func, ast.Attribute):
            self.called(given.func.value)  # track.create_midi_clip(0, 16).add_new_notes(...)
        name = _name(given.func)
        if isinstance(given.func, ast.Name) and name in self.functions:
            self.run(given)
            return
        args = [self.value(arg) for arg in given.args]
        place = self.value(given.func.value) if isinstance(given.func, ast.Attribute) else None
        place = place if isinstance(place, dict) and place.get("tracks") else {}
        kind = next((kind for kind, rule in CALLS.items() if re.fullmatch(rule, name)), None)
        if kind == TRACK:
            self.seen.add(kind)
            if name.startswith("delete"):
                self.left[kind] += 1  # by its number
            else:
                self.new.append({"new": True, "at": args[0] if args and type(args[0]) is int else -1})
        elif kind == SOUND:
            self.sound(name, args, place)
        elif kind == DRAWN:
            if "what" not in place:
                return self.missed(kind)
            self.seen.add(kind)
            self.tell("draw", place, what=place["what"], **_bars_of(place))
        elif kind:
            if not place:
                return self.missed(kind)
            self.seen.add(kind)
            made = self.value(given)
            self.tell(
                "notes" if kind == NOTES else "clips", place, **_bars_of(made if isinstance(made, dict) else place)
            )
        elif re.search(r"set_?\w*(?:param|knob|value)", name) and len(args) >= 2 and isinstance(args[-2], str):
            found = self.device(args[:-2]) if len(args) > 2 else place  # set_param(eq, "Freq", 0.4)
            if found and "device" in found:
                self.knob(found, args[-2], args[-1], None)
            else:
                self.missed(KNOB)

    def sound(self, name: str, args: list[Any], place: dict[str, Any]) -> None:
        self.seen.add(SOUND)
        if name == "delete_device" and place and args and isinstance(args[0], int):
            self.tell("remove", place, device=_numbered(args[0]))
            return
        words = [arg for arg in args if isinstance(arg, str)]
        items = [arg["item"] for arg in args if isinstance(arg, dict) and "item" in arg]
        where = [arg for arg in args if isinstance(arg, dict) and arg.get("tracks") and "item" not in arg]
        if not place and where:
            place = where[0]
        elif not place and len(words) > 1:
            place = {"tracks": [words.pop(0)]}
        elif not place and isinstance(self.selected, dict) and self.selected.get("tracks"):
            place = self.selected
        if name.startswith(("load", "insert")) and place and (items or words):
            self.tell("device", place, device=[*items, *words][-1])
        else:
            self.left[SOUND] += 1

    def run(self, given: ast.Call, only_the_answer: bool = False) -> Any:
        """A function that the code defines itself, with what it was called with."""
        one = self.functions[_name(given.func)]
        if self.depth >= DEEPEST:
            return None
        values = [self.value(arg) for arg in given.args]
        spots = [arg.arg for arg in (*one.args.posonlyargs, *one.args.args)]
        names = dict(zip(reversed(spots), (self.value(d) for d in reversed(one.args.defaults)), strict=False))
        names |= dict(zip(spots, values, strict=False))
        names |= {word.arg: self.value(word.value) for word in given.keywords if word.arg}
        was = self.names, self.returned, self.out, self.left, self.seen, self.new
        if only_the_answer:
            self.out, self.left, self.seen, self.new = [], Counter(), set(), [*self.new]
        self.names, self.returned = {**self.names, **dict.fromkeys(spots), **names}, None
        self.depth += 1
        self.block(one.body)
        self.depth -= 1
        answer = self.returned
        self.names, self.returned = was[0], was[1]
        if only_the_answer:
            _names, _returned, self.out, self.left, self.seen, self.new = was
        return answer

    # ---- what an expression stands for ----

    def value(self, given: ast.expr | None) -> Any:
        """What an expression stands for, or None."""
        match given:
            case ast.Constant(value=value):
                return value
            case ast.Name(id=name):
                return self.names.get(name, {"tracks": ["Main"]} if name == "master" else None)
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
            case ast.Call():
                return self.answer(given)
            case ast.GeneratorExp(generators=[one, *_]) | ast.ListComp(generators=[one, *_]):
                return self.some(one)
            case ast.DictComp(generators=[one, *_]):  # {p.name: p for p in device.parameters}
                held = self.value(one.iter)
                return held if isinstance(held, dict) and "of" in held else None
            case ast.Subscript(value=inner, slice=index):
                return self.part(inner, self.value(index))
            case ast.Attribute(value=inner, attr=field):
                if field == "master_track":
                    return {"tracks": ["Main"]}
                held = self.value(inner)
                if isinstance(held, dict) and "tracks" in held:
                    return _inside(held, field)
        return None

    def answer(self, given: ast.Call) -> Any:
        """What a call answers."""
        name, args = _name(given.func), [self.value(arg) for arg in given.args]
        held = self.value(given.func.value) if isinstance(given.func, ast.Attribute) else None
        place = held if isinstance(held, dict) and held.get("tracks") else None
        if isinstance(given.func, ast.Name) and name in self.functions:
            found = self.run(given, only_the_answer=True)
            if found is not None:
                return found
        if name == "items" and isinstance(held, dict):
            return held.get("pairs")
        if name == "range" and args and all(type(arg) is int for arg in args) and (len(args) < 3 or args[2]):
            return list(range(*args[:3])[:MOST_ROUNDS])
        if name in ("next", "list", "tuple", "sorted", "reversed"):
            return args[0] if args else None
        if re.fullmatch(r"create_\w+_track|duplicate_track", name):
            return self.new[-1] if self.new else None
        if name.endswith("automation_envelope"):
            if place and args and isinstance(args[0], dict) and (what := _moved(args[0])):
                return {"tracks": place["tracks"], "what": what, **_bars_of(place)}
            return None
        if place and re.search(r"clip", name):
            begin, size = [*args, None, None][:2]
            bars = None
            if name == "create_midi_clip" and isinstance(begin, int | float) and isinstance(size, int | float):
                bars = by_agent.around(begin, begin + size)
            return {"tracks": place["tracks"], "of": "clips"} | ({"bars": bars} if bars else {})
        words = [arg for arg in args if isinstance(arg, str)]
        if re.search(r"item|browser", name) and words:
            return {"item": words[-1]}
        if re.search(r"param|knob", name):  # find_param(eq, "Freq")
            of = self.device(args[:-1]) or (place if place and "device" in place else None)
            return {**of, "knob": args[-1]} if of and words and args[-1] == words[-1] else None
        if re.search(r"device", name):
            return self.device([place, *args] if place else args)
        if args and isinstance(args[0], str) and not re.search(r"print|getattr", ast.unparse(given)[:40], re.I):
            return {"tracks": [args[0]]}  # find_track("Hats")
        return None

    @staticmethod
    def device(args: list[Any]) -> dict[str, Any] | None:
        """A device by what a helper was given: the device itself, or a track and a name or a number."""
        if args and isinstance(args[0], dict) and "device" in args[0]:
            return args[0]
        if len(args) < 2 or not isinstance(args[1], str | int):
            return None
        track, key = args[0], args[1]
        tracks = track.get("tracks") if isinstance(track, dict) else [track] if isinstance(track, str) else None
        return {"tracks": tracks, "device": key if isinstance(key, str) else _numbered(key)} if tracks else None

    def some(self, one: ast.comprehension) -> Any:
        """`d for d in track.devices if d.name == "Comp"`: that device. The same for tracks, knobs and clips."""
        rounds, was = self.rounds(one.iter), dict(self.names)
        self.bind(one.target, rounds[0] if rounds else None)
        found = [held for test in one.ifs for held in self.named(test).values()]
        self.names = was
        known = rounds[0] if rounds and isinstance(rounds[0], dict) and "of" in rounds[0] else None
        if known:
            return found[0] if found else known
        names = [name for held in found for name in held["tracks"]]
        where = ast.unparse(one.iter)
        if names and re.search(r"browser|children|item", where):
            return {"item": names[-1]}
        return {"tracks": names} if names and "track" in where else None

    def part(self, inner: ast.expr, at: Any) -> Any:
        """`devices[0]`, `by_name["Hats"]`, `song.tracks[-1]`."""
        held = self.value(inner)
        if isinstance(held, dict) and held.get("of") in ("devices", "parameters"):
            if not isinstance(at, str | int):
                return None
            if held["of"] == "devices":
                name = at if isinstance(at, str) else _numbered(at)
                return {"tracks": held["tracks"], "device": name}
            knob = at if isinstance(at, str) else "Device On" if at == 0 else None  # a number tells a person nothing
            return {"tracks": held["tracks"], "device": held["device"], "knob": knob}
        if isinstance(held, dict) and held.get("of") == "clips":
            return held
        if isinstance(held, dict) and "pairs" in held:
            return next((value for key, value in held["pairs"] if key == at), None)
        if (
            held is None
            and self.new
            and ast.unparse(inner).endswith(".tracks")
            and not (isinstance(at, int) and at >= 0)
        ):
            return self.new[-1]
        if isinstance(at, str):  # by_name["Hats"]
            return {"tracks": [at]}
        if held is None and ast.unparse(inner).endswith(".tracks") and type(at) is int and at >= 0:
            made = next((one for one in self.new if one.get("at") == at), None)
            return made or {"tracks": [_track(str(at), self.tracks)]}
        if isinstance(held, list) and isinstance(at, int) and -len(held) <= at < len(held):
            return held[at]
        return held if isinstance(held, dict) and at == 0 else None

    def named(self, test: ast.expr) -> dict[str, Any]:
        """`if t.name == "Hats"`: inside, t is that track. The same for a device and a knob, when t is one of a list."""
        out = dict[str, Any]()

        def is_called(name: str, said: Any) -> None:
            texts = [s for s in (said if isinstance(said, list) else [said]) if isinstance(s, str) and s]
            held = self.names.get(name)
            if not texts:
                return
            if isinstance(held, dict) and held.get("of") == "devices":
                out[name] = {"tracks": held["tracks"], "device": texts[0]}
            elif isinstance(held, dict) and held.get("of") == "parameters":
                out[name] = {"tracks": held["tracks"], "device": held["device"], "knob": texts[0]}
            elif not (isinstance(held, dict) and "of" in held):
                out[name] = {"tracks": texts}

        def names_in(side: ast.expr) -> list[str]:
            return [n.value.id for n in ast.walk(side) if isinstance(n, ast.Attribute) and n.attr == "name"
                    and isinstance(n.value, ast.Name)]  # fmt: skip

        for one in ast.walk(test):
            if isinstance(one, ast.Call) and _name(one.func) == "startswith" and one.args:
                for name in names_in(one.func):
                    is_called(name, self.value(one.args[0]))
            if not isinstance(one, ast.Compare) or len(one.ops) != 1 or not isinstance(one.ops[0], ast.Eq | ast.In):
                continue
            for side, other in itertools.permutations([one.left, one.comparators[0]]):
                for name in names_in(side)[:1]:
                    is_called(name, self.value(other))
        return out


def _name(called: ast.expr) -> str:
    return called.attr if isinstance(called, ast.Attribute) else called.id if isinstance(called, ast.Name) else ""


def _bars_of(place: dict[str, Any]) -> dict[str, Any]:
    return {"bars": place["bars"]} if place.get("bars") else {}


def _moved(place: dict[str, Any]) -> str:
    """What an envelope moves: "level", or "Cutoff of Serum"."""
    if place.get("knob"):
        return f"{place['knob']} of {place['device']}"
    return {**MIXER, "sends": "send"}.get(place.get("field", ""), "")


def _inside(held: dict[str, Any], field: str) -> dict[str, Any] | None:
    """A thing of a track's, by the name that Live has for it."""
    if field == "mixer_device":
        return held
    if field in MIXER or field == "sends":
        return {**held, "field": field}
    if field == "devices":
        return {"tracks": held["tracks"], "of": "devices"}
    if field == "parameters" and "device" in held:
        return {"tracks": held["tracks"], "device": held["device"], "of": "parameters"}
    if field in ("clip_slots", "clip", "arrangement_clips", "detail_clip"):
        return {**held, "of": "clips"}
    return None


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


# ---- for the zpkt program ----------------------------------------------------------------------------------------------


def calls(rows: Iterable[Mapping[str, Any]]) -> Iterable[tuple[str, dict[str, str]]]:
    """Every call to Live in the compiled transcripts, with the names of its tracks."""
    for row in rows:
        for edit in row.get("edits") or []:
            if edit.get("way") == "live":
                yield from ((str(text), edit.get("tracks") or {}) for text in edit.get("did") or [])


def write() -> int:
    """Read them all, and write the readings down. Answers how many there are."""
    lines = (runs.home() / "transcripts.jsonl").read_text().splitlines()
    out = dict[str, dict[str, Any]]()
    for text, tracks in calls(json.loads(line) for line in lines):
        ident = fingerprint(text, tracks)
        if ident not in out:
            edits, left = read(text, tracks)
            out[ident] = {"id": ident, "edits": edits, "left": sorted(left)}
    file = runs.home() / "live-edits.jsonl"
    tmp = file.with_name(f".{file.name}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in out.values())
    os.replace(tmp, file)
    return len(out)


if __name__ == "__main__":
    print(f"read: {write()}")
