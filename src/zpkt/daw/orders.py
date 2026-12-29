"""An order in whole: every edit that it asks for, one by one, each complete in itself.

The model for `zpkt daw say` reads one sentence with one place in it, and a person does not write that way: "Drop the
hats 3 dB and the clap needs to go in bars 9 to 16. Then pan them left a bit." So this module takes a message apart
into the pieces that the model can read (`taken`), and lists what each piece can mean (`readings`). What it finds is
a list of edits. An edit here says everything itself, its bars too:

    {"do": "level", "track": "Hats", "by": -3, "bars": [17, 24]}

The model's own answers do not (zpkt.daw.say_daw): they leave the bars to the sentence. `explicit` turns one into the
other, `lines` gives the edit lines of zpkt daw, and `plain` says an edit as a person would. Edits that only an agent can
make, such as new notes, are there too (zpkt.daw.by_agent). Two kinds are only kept, not understood: `line`, an edit line
that has no plain form, and `other`, a person's words that zpkt cannot read.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from zpkt.daw import adapters, by_agent, runs, say, say_daw, words
from zpkt.daw import edits as daw_edits
from zpkt.daw.model import MAIN_ID, Project, ProjectError
from zpkt.daw.say import CannotYet, Step, Unclear
from zpkt.daw.words import BAR, Said

Row = dict[str, Any]
Op = dict[str, Any]  # an edit as the model says it
Edit = dict[str, Any]  # an edit that is complete in itself
ASK_AMOUNT: Op = {"do": "ask", "for": "amount"}
ASK_MEANING: Op = {"do": "ask", "for": "meaning"}
CANNOT: Op = {"do": "cannot"}


# ---- the song an order was said about ----------------------------------------------------------------------------------


def song_of(mix: Row) -> Project:
    """A project with this mix (`say.mix_of`) and a clip on each track over the whole song: enough to try edits on."""
    names = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]

    def gain(db: float | None) -> float:
        return 0.0 if db is None else 10.0 ** (db / 20.0)

    tracks = []
    for n, t in enumerate(mix["tracks"], 1):
        end = mix["bars"] * BAR
        clip = {"kind": "midi", "name": t["name"], "start": 0.0, "end": end, "loop_start": 0.0, "loop_end": end,
                "start_rel": 0.0, "loop_on": False, "notes": []}  # fmt: skip
        sends = [gain(db) for db in t.get("sends") or []]
        tracks.append(
            {"id": MAIN_ID if t["kind"] == "main" else n, "name": t["name"], "kind": t["kind"], "group": -1,
             "out": "main", "volume": gain(t["db"]), "pan": t["pan"], "on": True, "xml": "", "flags": [], "devices": [],
             "sends": [] if t["kind"] in ("main", "return") else (sends + [0.0] * len(names))[: len(names)],
             "clips": [clip] if t["kind"] in ("audio", "midi") else []}
        )  # fmt: skip
    data = {"version": 1, "name": "", "tempo": mix["tempo"], "tracks": tracks, "source": {}}
    return Project(runs.home() / "examples" / "song", data)  # the folder is only for what a new EQ writes


SOUNDS = re.compile(
    r"\b(?:kicks?|(?:hi-?)?hats?|claps?|snares?|rides?|crash(?:es)?|cymbals?|percs?|percussion|toms?|rumble|bass(?:line)?"
    r"|sub|leads?|pads?|synths?|arps?|acid|vocals?|vox|risers?|stabs?|drums?|melody|chords?|plucks?|fx)\b", re.I,
)  # fmt: skip
EFFECTS = re.compile(r"\b(?:reverb|delay|echo)\b", re.I)


def stand_in(text: str, more: Iterable[str] = ()) -> Row:
    """A mix with the sounds that the words name, for an order whose song is not known, and `more` tracks, which are
    real ones: "the hats" are then the one track of these with hats in its name. The model
    reads only those names of a song, so the example is as good. What it cannot show is how loud they were."""

    def once(names: Iterable[str]) -> list[str]:
        held = dict[str, str]()
        for name in names:  # "hat" and "hats" are one track
            held.setdefault("".join(words._parts(name)), name)
        return list(held.values())

    real = [name for name in once(more) if name != "Main"]
    said = [m[0].capitalize() for m in SOUNDS.finditer(text)]
    named = once([*real, *(name for name in said if not any(len(f[2]) == 1 for f in words._find(name, real)))])
    back = once(m[0].capitalize() for m in EFFECTS.finditer(text))
    named = [n for n in named if n not in back and n != "Main"]
    tracks = [{"name": n, "kind": "midi", "db": -6.0, "pan": 0.0, "sends": [-24.0] * len(back)} for n in named]
    tracks += [{"name": n, "kind": "return", "db": 0.0, "pan": 0.0, "sends": []} for n in back]
    tracks += [{"name": "Main", "kind": "main", "db": 0.0, "pan": 0.0, "sends": []}]
    return {"tempo": 130.0, "bars": 256, "tracks": tracks, "stand_in": True}


# ---- what the words can mean -------------------------------------------------------------------------------------------

SAID = {  # words that speak for an edit, or for one kind of EQ
    "mute": r"\b(?:muted?|silen\w+|kill|off|no|without|(?<!poking )(?<!sticking )(?<!standing )(?<!stands )(?<!sticks )out|lose|rid|gone|(?:to|should|must|can) go)\b", "unmute": r"\b(?:unmute|back (?:in|on))\b",
    "cut": r"\b(?:cut|remove|take|delete)\b", "move": r"\bmove\b", "copy": r"\b(?:copy|repeat|duplicate)\b",
    "fade": r"\b(?:fade|slowly|gradual\w*|automate|ramp|sweep|glide|from [-\d])", "fade_in": r"\bfade\b.*\bin\b(?!\s+bars?\b)",
    "fade_out": r"\bfade\b.*\b(?:out|silence)\b", "send_off": r"\b(?:no|off|remove|without)\b",
    "fade_pan": r"\bpan\w*\b", "hp": r"\b(?:high-? ?pass|hpf?|below|under|roll off)\b",
    "lp": r"\b(?:low-? ?pass|lpf?|above|over)\b", "ls": r"\blow shelf\b", "hs": r"\bhigh shelf\b",
}  # fmt: skip
MOST_TRIED = 6000  # combinations of edits for one sentence


def _whole(value: float) -> float:
    """3 and not 3.0: an answer copies the number as the sentence has it."""
    return int(value) if float(value).is_integer() else value


def _alone(said: Said, track: str) -> list[Op]:
    """Every single edit of this track that the sentence's numbers and bars allow, right or not."""
    values = list(dict.fromkeys(_whole(n.value) for n in said.numbers if n.unit not in ("bpm", "bars", "beats")))
    levels = [_whole(n.value) for n in said.numbers if n.unit == "db" or (not n.unit and n.value <= 40)]
    db = {_whole(n.value) for n in said.numbers if n.unit == "db"}
    passes = any(re.search(SAID[band], said.text, re.I) for band in ("hp", "lp"))  # "high-pass the pad at 200"
    hz = list(
        dict.fromkeys(
            _whole(n.value) for n in said.numbers if n.unit == "hz" or (passes and not n.unit and n.value >= 20)
        )
    )
    out: list[Op] = []
    for v in values:
        out += [{"do": "level", "track": track, by: x} for by in ("by", "to") for x in (-v, v) if v in levels]
        out += [{"do": "pan", "track": track, "side": side, "far": v} for side in ("left", "right")]
        for name in said.returns:
            out += [
                {"do": "send", "track": track, "return": name, by: x}
                for by in (("by", "to") if v in db else ("to",))
                for x in ((-v, v) if v in db else (v,))
            ]
    for f in hz:
        out += [{"do": "eq", "track": track, "band": band, "hz": f} for band in ("hp", "lp")]
        out += [{"do": "eq", "track": track, "band": band, "hz": f, "db": x}
                for band in ("bell", "ls", "hs") for v in values if v != f for x in (-v, v)]  # fmt: skip
    if said.words & say.PANS:
        out += [{"do": "pan", "track": track, "side": side} for side in ("left", "right", "center")]
    out += [{"do": "send_off", "track": track, "return": name} for name in said.returns]
    out += [{"do": do, "track": track} for do in ("mute", "unmute")]
    if said.places:
        signed = [x for v in values for x in (-v, v)]
        out += [{"do": "fade", "track": track, "to": x} for x in signed]
        out += [{"do": "fade", "track": track, "from": a, "to": b} for a in signed for b in signed if a != b]
        out += [{"do": "fade_in", "track": track}, *({"do": "fade_in", "track": track, "to": x} for x in signed)]
        out += [{"do": "fade_out", "track": track}, {"do": "cut", "track": track}]
        out += [{"do": "fade_pan", "track": track, "from": a, "to": b} for a in signed for b in signed if a != b]
        out += [{"do": do, "track": track} for do in ("move", "copy") if said.goal is not None]
    return out


def of_tempo(said: Said) -> list[Op]:
    if not said.words & {"tempo", "bpm", "faster", "slower", "speed"} and not any(
        n.unit == "bpm" for n in said.numbers
    ):
        return []
    out = list[Op]()
    for n in said.numbers:
        value = _whole(n.value)
        steps: list[Op] = [{"do": "tempo", "by": x} for x in sorted((-value, value), key=lambda x: x * n.way < 0)]
        level: list[Op] = [{"do": "tempo", "to": value}]
        out += steps + level if n.step else level + steps
    return out


def _fits(said: Said, ops: list[Op]) -> bool:
    kinds = [op["do"] for op in ops if said.places and op["do"] in ("mute", "cut")]
    if any(adapters.muted_or_cut(said, do) != do for do in kinds):
        return False  # the words say the other one, so a model should learn that one
    try:
        say_daw.meant(said, ops)
    except (Unclear, CannotYet, KeyError, ValueError):
        return False
    return True


def readings(project: Project, said: Said) -> list[Row]:
    """What the sentence can mean, as answers that the model may give and that the code takes: {"edits", "lines"}.
    No lines: this song cannot have that edit, as when less of a send is asked for that is off already."""
    tracks = say_daw._shown(said) or (["Main"] if "Main" in said.tracks else [])
    single = [op for track in tracks for op in _alone(said, track) if _fits(said, [op])]
    parts = max(1, len(tracks))
    sizes = range(parts, min(3, max(parts, len(said.numbers))) + 1)
    tries = itertools.chain.from_iterable(itertools.combinations(single, size) for size in sizes)
    out, seen = list[Row](), set[tuple[str, ...]]()
    for ops in itertools.islice(tries, MOST_TRIED):
        if any(_slots(ops, track) > max(1, len(said.numbers)) for track in tracks):
            continue  # one number, twice for the same track: "pan it left 20%" goes from nowhere to nowhere
        try:
            steps = say_daw.steps(said, json.dumps({"edits": list(ops)}), project.tempo)
        except (ProjectError, KeyError, ValueError):
            continue
        try:
            made = say.lines(project, steps)
        except (ProjectError, KeyError, ValueError):  # the words are right, but this song has nothing to change there
            made = []
        same_as = tuple(made) or (repr(ops),)
        if same_as not in seen:
            seen.add(same_as)
            out.append({"edits": list(ops), "lines": made})

    for row in out:
        points = [_speaks(said, op) for op in row["edits"]]
        row |= {"speaks": sum(points), "sure": min(points) > 0}  # sure: the words speak for each of its edits
    out.sort(key=lambda row: (not row["sure"], -row["speaks"], len(row["edits"])))
    return [*out, *({"edits": [op], "lines": [], "speaks": 1, "sure": True} for op in of_tempo(said))]


def _slots(ops: Iterable[Op], track: str) -> int:
    """How many numbers these edits say of a track."""
    return sum(isinstance(v, int | float) for op in ops if op["track"] == track for v in op.values())


LOOSE = {"drop", "lose", "kill", "take", "pull", "ditch", "dump"}
BANDS_OF = re.compile(
    r"\b(?:lows?|low end|bottom|highs?|top end|mids?|mud\w*|frequenc\w+|everything (?:below|above|under|over))\b", re.I
)


def _speaks(said: Said, op: Op) -> int:
    """How much the words speak for this edit: so the likeliest reading is offered first."""
    kind = str(op.get("band") or op["do"])
    if (kind in ("mute", "cut") and BANDS_OF.search(said.text)) or (kind.startswith("fade") and said.returns):
        return 0  # "take the lows out" takes no track out, and a send does not fade yet
    points = (3 if kind.startswith("fade_") else 2) * bool(kind in SAID and re.search(SAID[kind], said.text, re.I))
    points += kind == "cut" and "cut" in said.words
    if (
        kind == "mute"
        and said.places
        and not said.numbers
        and said.words & LOOSE
        and not said.words & {"bit", "little", "touch"}
    ):
        points = max(points, 2)  # "drop the hats in bars 17 to 24" (zpkt.daw.adapters)
    value = op.get("far", op.get("db", op.get("by")))
    told = [n for n in said.numbers if value is not None and n.value == abs(value)]
    way = next((n.way for n in sorted(told, key=lambda n: op["track"] not in n.about)), 0)
    if op["do"] == "pan":
        side = {"left": -1, "center": 0, "right": 1}[op["side"]]
        named = {-1: {"left"}, 0: {"center", "centre", "middle", "centered", "centred"}, 1: {"right"}}[side]
        points += (way == side) if "far" in op else 2 * bool(said.words & named)
    elif value and way:
        points += (value > 0) == (way > 0)
    return points + (op["do"] in ("level", "send", "bell") or "far" in op or op.get("band") == "bell")


def same(project: Project, one: Sequence[str], other: Sequence[str]) -> bool:
    """Do these edit lines make the same song?"""
    if list(one) == list(other):
        return True
    try:
        return say.alike(say.heard_as(project, list(one)), say.heard_as(project, list(other)))
    except (ProjectError, KeyError, ValueError):
        return False


# ---- edits that are complete in themselves -----------------------------------------------------------------------------

BANDS = {"hp": "high-pass", "lp": "low-pass", "bell": "EQ", "ls": "low shelf", "hs": "high shelf"}
NUMBERS = {"by", "to", "from", "far", "hz", "db"}
FIELDS: dict[str, tuple[set[str], set[str]]] = {  # what each edit must have, and what it may have
    "level": ({"track"}, {"by", "to", "bars"}), "pan": ({"track", "side"}, {"far", "unit", "bars"}),
    "send": ({"track", "return"}, {"by", "to", "unit", "bars"}), "send_off": ({"track", "return"}, {"bars"}),
    "eq": ({"track", "band", "hz"}, {"db", "bars"}), "fade": ({"track", "to", "bars"}, {"from"}),
    "fade_in": ({"track", "bars"}, {"to"}), "fade_out": ({"track", "bars"}, set()),
    "fade_pan": ({"track", "from", "to", "bars"}, {"unit"}), "mute": ({"track"}, {"bars"}), "unmute": ({"track"}, {"bars"}),
    "cut": ({"track", "bars"}, set()), "move": ({"track", "bars", "goal"}, set()), "copy": ({"track", "bars", "goal"}, set()),
    "tempo": (set(), {"by", "to"}), "ask": ({"for"}, {"part"}), "cannot": (set(), {"part"}),
    "line": ({"line"}, set()), "other": ({"text"}, set()), **by_agent.FIELDS,
}  # fmt: skip
CHOICES = {"side": ("left", "right", "center"), "band": tuple(BANDS), "unit": ("%", "db"), "for": ("amount", "meaning")}


def checked(edit: Any, mix: Row) -> Edit:
    """An edit that came from the page, or a `ProjectError` that says what is missing."""
    if not isinstance(edit, dict) or edit.get("do") not in FIELDS:
        raise ProjectError("this is no edit that the page knows")
    must, may = FIELDS[edit["do"]]
    out: Edit = {"do": edit["do"]}
    for name, value in edit.items():
        if name == "do" or value is None:
            continue
        if name not in must | may:
            raise ProjectError(f"an edit of this kind has no {name!r}")
        if name in NUMBERS:
            if isinstance(value, bool) or not isinstance(value, int | float) or not abs(value) <= 40_000:
                raise ProjectError("this needs a number")
            out[name] = _whole(value)
        elif name == "bars":
            first, last = value if isinstance(value, list) and len(value) == 2 else (0, 0)
            most = 9999 if out["do"] in by_agent.FIELDS else mix["bars"]  # a new part can make a song longer
            if type(first) is not int or type(last) is not int or not 1 <= first <= last <= most:
                raise ProjectError(f"the bars go from a first to a last one, up to {most}")
            out[name] = [first, last]
        elif name == "goal":
            if type(value) is not int or not 1 <= value <= 9999:
                raise ProjectError("say the bar that it goes to")
            out[name] = value
        elif name in CHOICES:
            if value not in CHOICES[name]:
                raise ProjectError(f"{value!r} is no {name}")
            out[name] = value
        else:
            out[name] = " ".join(str(value).split())[:1000]
    if gone := must - {k for k, v in out.items() if v != ""}:
        asked = {
            "bars": "the bars",
            "goal": "the bar that it goes to",
            "to": "a number",
            "from": "a number",
            "hz": "the Hz",
        }
        raise ProjectError(f"it still needs {asked.get(name := min(gone), name)}")
    if out["do"] in ("level", "send", "tempo") and ("by" in out) == ("to" in out):
        raise ProjectError("it still needs a number")
    if out.get("band") in ("bell", "ls", "hs") and "db" not in out:
        raise ProjectError("it still needs the dB")
    known = {t["name"]: t["kind"] for t in mix["tracks"]}
    if "track" in out and out["track"] not in known and not mix.get("stand_in") and out["do"] not in by_agent.FIELDS:
        raise ProjectError(f"this song has no track {out['track']!r}")
    if "return" in out and out["return"] not in known and not mix.get("stand_in"):
        raise ProjectError(f"this song has no return {out['return']!r}")
    return out


def explicit(ops: Sequence[Op], said: Said) -> list[Edit]:
    """The model's answer with what it leaves to the sentence: the bars, the unit, and the others of "hats and clap"."""
    out = list[Edit]()
    for op in ops:
        edit = dict(op)
        if "track" not in op:  # a tempo, a question, a part for an agent
            out.append(edit)
            continue
        if said.places and op["do"] != "eq":
            edit["bars"] = list(said.places[0])
        if op["do"] in ("move", "copy") and said.goal is not None:
            edit["goal"] = said.goal
        if op["do"] in ("pan", "send", "fade_pan"):
            size = next((abs(float(op[k])) for k in ("far", "to", "by") if k in op), 0.0)
            unit = next((n.unit for n in said.numbers if n.value == size and n.unit in ("%", "db")), "")
            edit |= {"unit": unit} if unit else {}
        out += [{**edit, "track": name} for name in (op["track"], *said.alike.get(op["track"], []))]
    return out


def key(edit: Edit) -> tuple[Any, ...]:
    """Two edits with the same key are the same edit, whatever their numbers are written as."""
    share = 0.01 if edit.get("unit") == "%" else 1.0

    def value(name: str) -> Any:
        if name in NUMBERS:
            return round(float(edit[name]) * (share if name != "hz" else 1.0), 6)
        return tuple(edit[name]) if isinstance(edit[name], list) else edit[name]

    same_as = {"unit"} | ({"line"} if edit["do"] != "line" else set())
    return tuple((name, value(name)) for name in sorted(edit) if name not in same_as)


def step_of(edit: Edit) -> Step:
    do, track, share = edit["do"], str(edit["track"]), 0.01 if edit.get("unit") == "%" else 1.0
    bars = (int(edit["bars"][0]), int(edit["bars"][1])) if edit.get("bars") else None
    if do == "level":
        return Step("volume", track, to=edit.get("to"), by=edit.get("by"), bars=bars)
    if do == "pan":
        side = {"left": -1.0, "center": 0.0, "right": 1.0}[edit["side"]]
        return Step("pan", track, to=side * float(edit.get("far", 1)) * (share if "far" in edit else 1), bars=bars)
    if do == "send_off":
        return Step("send", track, to=0.0, db=False, bars=bars, back=edit["return"])
    if do == "send":
        db = edit.get("unit") != "%" and (edit.get("unit") == "db" or "by" in edit or not 0 <= edit["to"] <= 1)
        if not db and "to" not in edit:
            raise CannotYet("a send changes by dB")
        to = edit.get("to") if db else edit["to"] * share
        return Step("send", track, to=to, by=edit.get("by") if db else None, db=db, bars=bars, back=edit["return"])
    if do == "eq":
        band = f"{edit['band']}={edit['hz']:g}" + (f",{edit['db']:g}" if "db" in edit else "")
        return Step("eq", track, band=band, bars=bars)
    if do == "fade_pan":
        return Step("fade", track, to=edit["to"] * share, begin=edit["from"] * share, bars=bars, db=False, what="pan")
    if do == "fade_out":
        return Step("fade", track, to=-math.inf, bars=bars)
    if do == "fade_in":
        return Step("fade", track, to=edit.get("to"), by=None if "to" in edit else 0.0, begin=-math.inf, bars=bars)
    if do == "fade":
        return Step("fade", track, to=edit["to"], begin=edit.get("from"), bars=bars)
    return Step(do, track, bars=bars, goal=edit.get("goal"))


def lines(project: Project, edits: Sequence[Edit]) -> list[str] | None:
    """The edits as lines of zpkt daw, or None when one of them cannot be made in this song."""
    out, song = list[str](), project
    try:
        for edit in edits:
            if "line" not in edit and by_agent.who(edit) != "model":
                return None  # an agent has to work out how
            made = [str(edit["line"])] if "line" in edit else say.lines(song, [step_of(edit)])
            if edit["do"] != "eq":  # a new EQ changes no fader, and it needs the song's folder
                song = daw_edits.apply(song, made)  # the next one may change the same fader
            out += made
    except (ProjectError, KeyError, ValueError, TypeError, IndexError):
        return None
    return out


def of_line(line: str, mix: Row) -> Edit:
    """An edit line of zpkt daw as an edit, or as `line` when it is not of the usual kinds."""
    raw: Edit = {"do": "line", "line": line}
    returns = [t["name"] for t in mix["tracks"] if t["kind"] == "return"]

    def switched(track: str, field: str, value: str) -> Edit | None:
        if field == "on":
            return {"do": "unmute" if value.lower() in ("true", "on") else "mute", "track": track}
        number = re.fullmatch(r"(-?[\d.]+|-inf)\s*(dB)?", value)
        if not number:
            return None
        silent, size = number[1] == "-inf", 0.0 if number[1] == "-inf" else float(number[1])
        if field == "volume":
            return {"do": "level", "track": track, "to": _whole(size)} if number[2] else None
        if field == "pan":
            side = "left" if size < 0 else "right"
            return {"do": "pan", "track": track, "side": side if size else "center"} | (
                {"far": abs(size)} if size else {}
            )
        if not field.startswith("send") or not 1 <= int(field[4:]) <= len(returns):
            return None
        back = returns[int(field[4:]) - 1]
        if silent:
            return {"do": "send_off", "track": track, "return": back}
        return {"do": "send", "track": track, "return": back, "to": _whole(size), "unit": "db"} if number[2] else None

    if m := re.fullmatch(r"([^/]+)\.(volume|pan|on|send\d+)=(.+)", line):
        return switched(m[1], m[2], m[3].strip()) or raw
    if m := re.fullmatch(r"([^/]+)\.(volume|pan|on|send\d+)@\s*(.+)", line):
        name, field = m[1], m[2]
        points = [(float(at), value) for at, _colon, value in (p.partition(":") for p in m[3].split())]
        if field == "on":  # a switch jumps where a fader would glide
            before = [points[0][1], *(value for _at, value in points)]
            points = [p for (at, value), old in zip(points, before, strict=False) for p in ((at, old), (at, value))]
        return (
            _stretch(points, lambda value: switched(name, field, value), _before(name, field, mix), mix["bars"])
            or by_agent.of_line(line)
            or raw
        )
    if m := re.fullmatch(r"(.+): (cut|move|copy) ([\d.]+) ([\d.]+)(?: to ([\d.]+))?", line):
        bars, goal = _bars(float(m[3]), float(m[4])), float(m[5] or 0) / BAR + 1
        if bars and goal.is_integer():
            return {"do": m[2], "track": m[1], "bars": bars} | ({"goal": int(goal)} if m[5] else {})
    m = re.fullmatch(r"(.+)/\+device eq (\w+)=([\d.]+)(?:,([-\d.]+))?(?: beats=(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?))?", line)
    if m and m[2] in BANDS and (m[2] in ("hp", "lp")) == (m[4] is None):
        size = {"db": _whole(float(m[4]))} if m[4] else {}
        place = {"bars": _bars(float(m[5]), float(m[6]))} if m[5] else {}
        if all(place.values()):
            return {"do": "eq", "track": m[1], "band": m[2], "hz": _whole(float(m[3]))} | size | place
    return by_agent.of_line(line) or raw


def _bars(begin: float, end: float) -> list[int] | None:
    first, last = begin / BAR + 1, end / BAR
    return [int(first), int(last)] if first.is_integer() and last.is_integer() and first <= last else None


def _before(track: str, field: str, mix: Row) -> Edit | None:
    """How a fader stood, as the edit that would put it there. A mix does not say who is muted: nobody, mostly."""
    was = next((t for t in mix["tracks"] if t["name"] == track), {"db": None})
    if field == "volume" and was["db"] is not None:
        return {"do": "level", "track": track, "to": _whole(was["db"])}
    return {"do": "unmute", "track": track} if field == "on" else None


def _stretch(
    points: list[tuple[float, str]], made: Callable[[str], Edit | None], was: Edit | None, bars: int
) -> Edit | None:
    """An envelope that stands at one value, but at another for some bars: that value, there."""
    if not points or any(one[1] != other[1] and one[0] != other[0] for one, other in itertools.pairwise(points)):
        return None  # it glides somewhere
    points = [*points, (bars * BAR, points[-1][1])]
    flat = [(a, b, value) for (a, value), (b, _same) in itertools.pairwise(points) if a < b]
    if len(flat) == 3 and flat[0][2] == flat[2][2]:
        begin, end, value = flat[1]
    elif len(flat) == 2:  # one of the two is how it was
        begin, end, value = flat[1] if made(flat[0][2]) == was else flat[0]
    else:
        return None
    place, edit = _bars(begin, end), made(value)
    return {**edit, "bars": place} if place and edit else None


def of_lines(project: Project, made: Sequence[str], mix: Row) -> list[Edit]:
    """What an agent or the model did, as edits. Each is held against its line: it makes the same song, or stays a line."""
    out, song = list[Edit](), project
    for line in made:
        edit = of_line(line, mix)
        if "line" not in edit:
            again = lines(song, [edit])
            if not (again and same(song, again, [line])):
                edit = by_agent.of_line(line) or {"do": "line", "line": line}
        out.append(edit)
        try:
            song = daw_edits.apply(song, [line])
        except (ProjectError, KeyError, ValueError):
            continue
    return out


def plain(edit: Edit) -> str:
    """An edit as a person would say it."""
    do, first_last = edit["do"], edit.get("bars")
    if special := by_agent.plain(edit):
        return special
    place = ""
    if first_last:
        first, last = first_last
        place = f" in bar {first}" if first == last else f" in bars {first} to {last}"
    if do == "ask":
        return "zpkt should ask by how much" if edit.get("for") == "amount" else "zpkt should ask what is meant"
    if do == "cannot":
        return "zpkt daw can't do this yet"
    if do == "other":
        return f"“{edit['text']}”"
    if do == "line":
        m = re.match(r"(.+)\.(volume|pan|on|send\d+)@", str(edit["line"]))
        what = {"volume": "level", "on": "mute"}
        return f"{m[1]} {what.get(m[2], m[2])} drawn over the song" if m else str(edit["line"])
    if do == "tempo":
        if "to" in edit:
            return f"Tempo to {edit['to']:g} BPM"
        return f"Tempo {abs(edit['by']):g} BPM {'up' if edit['by'] > 0 else 'down'}"
    who, unit = edit["track"], {"%": "%", "db": " dB"}.get(edit.get("unit", ""), "")
    if do == "level":
        if "by" in edit:
            return f"{who} {abs(edit['by']):g} dB {'louder' if edit['by'] > 0 else 'quieter'}{place}"
        return f"{who} level at {edit['to']:g} dB{place}"
    if do == "pan":
        if edit["side"] == "center":
            return f"{who} panned to the middle{place}"
        far = f"{edit['far']:g}{unit}" if "far" in edit else "hard"
        return f"{who} panned {far} {edit['side']}{place}"
    if do == "send":
        if "by" in edit:
            return f"{who} into {edit['return']}: {abs(edit['by']):g}{unit or ' dB'} {'more' if edit['by'] > 0 else 'less'}{place}"
        return f"{who} into {edit['return']} at {edit['to']:g}{unit}{place}"
    if do == "send_off":
        return f"{who} no longer into {edit['return']}{place}"
    if do == "eq":
        size = f", {edit['db']:+g} dB" if "db" in edit else ""
        return f"{who} {BANDS[edit['band']]} at {edit['hz']:g} Hz{size}{place}"
    if do == "fade":
        return f"Fade {who}" + (f" from {edit['from']:g}" if "from" in edit else "") + f" to {edit['to']:g} dB{place}"
    if do == "fade_in":
        return f"Fade {who} in" + (f" to {edit['to']:g} dB" if "to" in edit else "") + place
    if do == "fade_out":
        return f"Fade {who} out{place}"
    if do == "fade_pan":
        return f"Move the pan of {who} from {edit['from']:g}{unit} to {edit['to']:g}{unit}{place}"
    done = {"mute": "muted", "unmute": "on again", "cut": "taken out", "move": "moved", "copy": "copied"}[do]
    return f"{who} {done}{place}" + (f" to bar {edit['goal']}" if do in ("move", "copy") else "")


def sentence(edit: Edit) -> str:
    """An edit as an order that the edit model can read, and that is read back as the same edit (`taken`)."""
    do, who = edit["do"], str(edit.get("track") or "")
    the = "the whole song" if who == "Main" else f"the {who}"
    first, last = edit.get("bars") or (0, 0)
    place = "" if not first else f" in bar {first}" if first == last else f" in bars {first} to {last}"
    unit = {"%": "%", "db": " dB"}.get(edit.get("unit", ""), "")
    if do == "level" and "by" in edit:
        return f"{'Raise' if edit['by'] > 0 else 'Lower'} {the} by {abs(edit['by']):g} dB{place}"
    if do == "level":
        return f"Set {the} to {edit['to']:g} dB{place}"
    if do == "pan" and edit["side"] == "center":
        return f"Pan {the} to the middle{place}"
    if do == "pan" and unit != "%" and "far" in edit:
        return f"Pan {the} {edit['side']} to {edit['far']:g}{place}"
    if do == "pan":
        far = f"{edit['far']:g}%" if "far" in edit else "hard"
        return f"Pan {the} {far} {edit['side']}{place}"
    if do == "send" and "by" in edit:
        return f"{abs(edit['by']):g} dB {'more' if edit['by'] > 0 else 'less'} {edit['return']} on {the}{place}"
    if do == "send":
        return f"Send {the} to the {edit['return']} at {edit['to']:g}{unit}{place}"
    if do == "send_off":
        return f"No {edit['return']} on {the}{place}"
    if do == "eq" and edit["band"] in ("hp", "lp"):
        return f"{'High' if edit['band'] == 'hp' else 'Low'}-pass {the} at {edit['hz']:g} Hz{place}"
    if do == "eq":
        shelf = {"ls": " with a low shelf", "hs": " with a high shelf"}.get(edit["band"], "")
        return (
            f"{'Boost' if edit['db'] > 0 else 'Cut'} {abs(edit['db']):g} dB at {edit['hz']:g} Hz{shelf} on {the}{place}"
        )
    if do == "fade":
        begin = f" from {edit['from']:g} dB" if "from" in edit else ""
        return f"Fade {the}{begin} to {edit['to']:g} dB{place}"
    if do == "fade_in":
        end = f" to {edit['to']:g} dB" if "to" in edit else ""
        return f"Fade {the} in{end}{place}"
    if do == "fade_out":
        return f"Fade {the} out{place}"
    if do in ("mute", "unmute"):
        return f"{do.capitalize()} {the}{place}"
    if do == "cut":
        return f"Cut the clips of {the}{place}"
    if do in ("move", "copy"):
        return f"{do.capitalize()} {the}{place} to bar {edit['goal']}"
    if do == "tempo" and "to" in edit:
        return f"Set the tempo to {edit['to']:g} BPM"
    return str(edit.get("text") or (edit["part"] if do == "agent" else plain(edit)))


# ---- a message, taken apart --------------------------------------------------------------------------------------------

SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
JOIN = r"(?:and|then|but|also|while|plus(?!\s+\S+\s*(?:dbs?|decibels?)\b))(?:\s+(?:then|also))?\s+"
BETWEEN = re.compile(rf"\s*[,;]\s+(?:{JOIN})?|\s+{JOIN}|\s+[&+\u2013\u2014-]\s+", re.I)
DOES = re.compile(  # a clause with one of these asks for something of its own
    r"\b(?:lower|raise|drop|cut|boost|bump|tuck|dip|loud\w*|quiet\w*|soft\w*|mute\w*|unmute|silence|solo|remove|delete|kill"
    r"|take|bring|push|pull|pan\w*|send|fade|copy|move|repeat|duplicate|turn|swap|replace|high-? ?pass|low-? ?pass|hpf?|lpf?"
    r"|eq|roll off|dark\w*|bright\w*|warm\w*|wid\w*|narrow\w*|dr(?:y|ier)|wet\w*|punch\w*|tight\w*|short\w*|long\w*|fat\w*"
    r"|thin\w*|crisp\w*|harsh\w*|mudd\w*|compress\w*|distort\w*|saturat\w*|sidechain\w*|swing|automate|sweep|reduce|increase|decrease|lift|attenuate|nudge|knock|shave|trim|give|shift|flip|cent(?:er|re)\w*|duck\w*"
    r"|lose|get rid|comes? in|fix|adjust|tweak|rework|change|(?:to|should|must|can) go|low shelf|high shelf|tempo|bpm|faster|slower)\b", re.I,
)  # fmt: skip
LEANS = re.compile(r"\b(?:up|down|left|right|more|less|off|higher|out|back|add|give|set|put|make)\b", re.I)
AMOUNT = re.compile(r"\d\s*(?:dbs?|decibels?|k?hz|hertz|%|percent|bpm)\b|(?<!\w)[+\u2212-]\d", re.I)
IT = re.compile(r"\b(?:it|them|they|those|these)\b(?:'(?:s|re))?", re.I)
TOO = re.compile(r"\btoo (?:loud|quiet|soft|low|high|much)\b|\bn[o']t loud enough\b", re.I)  # why, not what
TALK = re.compile(  # it asks about the song, or wants an edit back
    r"\s*(?:(?:why|what|how|which|where|when|who|is|are|was|were|do|does|did|has|have)\b.*\?\s*$|(?:undo|revert)\b)", re.I | re.S,
)  # fmt: skip
STATE = re.compile(
    r"\b(?:is|are|was|were)\s+(?:now\s+|still\s+|already\s+)?(?:hard\s+)?(?:panned|muted|cut|off|out|gone)\b", re.I
)
WANTED = re.compile(r"\b(?:should|must|sure|until|till|want|needs?)\b", re.I)
BULLET = re.compile(r"^(?:[-*\u2022]|\d+[.)])\s+")
PLACE = re.compile(
    r"^\W*(?:(?:in|from|over|for|at|during|between)\s+)?bars?\s+\d+(?:\s*(?:to|-|\u2013|and)\s*\d+)?\b", re.I
)
OF_CODE = re.compile(  # said about a program, not about a song
    r"[`{}<>]|https?://|\b[\w/-]+\.(?:py|ts|js|md|json|html|toml|txt|ya?ml)\b|--\w"
    r"|\b(?:PRs?|commits?|branch(?:es)?|repo|pytest|README|CLI|UI|API|codebase|refactor\w*|endpoint|script|buttons?)\b"
)  # fmt: skip
LONGEST = 600  # letters of a sentence


def clauses(text: str, project: Project) -> list[str]:
    """The pieces of a sentence that each ask for something. What asks for nothing by itself ("in bars 9 to 16", "the
    clap") stays with the piece in front of it, or behind it when it comes first."""
    names = [t["name"] for t in project.tracks if t["kind"] != "main"]
    spans, at, comma = list[tuple[int, int, bool]](), 0, True
    for m in [*BETWEEN.finditer(text), None]:
        piece = text[at : m.start() if m else len(text)]
        weak = LEANS.search(piece) or AMOUNT.search(piece)
        own = bool(DOES.search(piece) or (weak and (not comma or words._find(piece, names))))
        spans.append((at, at + len(piece), own))
        if m:
            at, comma = m.end(), m[0].strip() in (",", ";")
    out, begin, stop, held = list[str](), 0, 0, False
    for start, end, own in spans:
        if own and held:
            out.append(text[begin:stop])
            begin = start
        held, stop = held or own, end
    return [*out, text[begin:stop]] if held else []


HOW_MUCH = "by how much?"
DEGREE = re.compile(
    r"\b(?:more|less|bit|little|touch|slightly|lot|loud\w*|quiet\w*|soft\w*|up|down|lower|raise|drop|turn|boost|reduce|increase"
    r"|bright\w*|dark\w*|warm\w*|harsh\w*|wid\w*|narrow\w*|dr(?:y|ier)|wet\w*|punch\w*|pan)\b", re.I,
)  # fmt: skip


def _read(project: Project, text: str) -> Row:
    """One piece, as the model gets to read it: {"text", "said", "rows", "edits", "why"}. `why`: what is open, when no
    edit can be told from the words for certain."""
    try:
        said = words.read(project, text)
    except ProjectError as why:
        return {"text": text, "said": None, "rows": [], "edits": [], "why": f"{why}"}
    rows = readings(project, said) if said.tracks or of_tempo(said) else []
    for row in rows:
        row["whole"] = explicit(row["edits"], said)
    # "2 dB louder than the bass" is no edit of the bass, and nobody knows how loud that is
    beside = len(said.tracks) > 1 and re.search(r"\b(?:than|as)\b", said.text)
    if rows and rows[0]["sure"] and not beside:
        return {"text": text, "said": said, "rows": rows, "edits": rows[0]["whole"], "why": ""}
    asks = "which track?" if not said.tracks else "what is meant?"
    if said.tracks and not said.numbers and DEGREE.search(text):
        asks = HOW_MUCH
    return {"text": text, "said": said, "rows": rows, "edits": [], "why": asks}


WANTS = (  # what a piece without an edit asks for, by its words: the first rule that fits
    ("a new part", r"\b(?:add|write|create|compose|generate|make|build|try|want|need|give|have|put|insert)\b(?:\s+\w+){0,4}?\s+"
     r"(?:an?|another|some|new|extra|different)\s+(?:[\w-]+\s+){0,3}(?:kicks?|hats?|claps?|snares?|rides?|cymbals?|crash|percs?"
     r"|percussion|toms?|rumble|bass(?:line)?|sub|leads?|pads?|synths?|arps?|acid|vocals?|vox|risers?|stabs?|melod\w+|chords?"
     r"|plucks?|sounds?|parts?|sections?|loops?|layers?|tracks?|patterns?|fills?|grooves?|variations?|intro|outro|break\w*"
     r"|build\w*|transition|hook|sweep|samples?)\b"),
    ("other notes or sounds", r"\b(?:swap|replace\w*|instead|different|notes?|melod\w+|chords?|rhythm\w*|patterns?|groov\w*"
     r"|swing|syncopat\w*|pitch\w*|tun(?:e|ed|ing)|octaves?|semitones?|presets?|samples?|velocit\w+|humani\w+|off-?beat"
     r"|triplets?|16ths?|8ths?|arrange\w*|longer|shorter|extend\w*|variation\w*|repetitive|boring|interesting)\b"),
    ("an effect", r"\b(?:compress\w*|side-?chain\w*|duck\w*|saturat\w*|distort\w*|overdrive|drive|chorus|flang\w*|phas\w*"
     r"|limiter|gat(?:e|ed|ing)|bitcrush\w*|transients?|attack|decay|release|sustain|cutoff|resonan\w*|lfo|detun\w*"
     r"|vocoder|glitch\w*|stutter\w*|chop\w*)\b"),
    ("how it sounds", r"\b(?:dark\w*|bright\w*|warm\w*|punch\w*|tight\w*|fat\w*|thin\w*|crisp\w*|harsh\w*|mudd?\w*|clean\w*"
     r"|clear\w*|wid\w*|narrow\w*|dry|drier|wet\w*|hard\w*|heav\w*|full\w*|big\w*|deep\w*|boomy|dull|sharp\w*|smooth\w*"
     r"|gritty|dirt\w*|airy|roll\w*|driv\w*|energ\w*|pump\w*|hypnotic|spac\w*|present|presence|stand out|cut through|better)\b"),
    (HOW_MUCH, DEGREE.pattern),
)  # fmt: skip
FOR_AN_AGENT = {"a new part", "other notes or sounds", "an effect"}  # no small model makes these, but an agent can


def wants(piece: Row) -> str:
    """What a piece asks for: "an edit" when it was read, else a guess from its words, or what could not be read."""
    if piece["edits"]:
        return "an edit"
    found = next((name for name, rule in WANTS if re.search(rule, piece["was"], re.I)), "")
    if found in FOR_AN_AGENT:
        return found
    if piece["said"] is None:
        return "a place in the song" if "does not know where" in piece["why"] else "words that fit two things"
    return found or ("an edit that is not read" if piece["said"].numbers else "something else")


def for_an_agent(piece: Row) -> Edit | None:
    """A piece that only an agent can do, as an edit in the person's own words. None for any other."""
    want = wants(piece)
    return {"do": "agent", "wants": want, "part": piece["was"]} if want in FOR_AN_AGENT else None


KNOWN = re.compile(  # words of ours: which of them stand in a text can be told without telling the text
    r"\b(?:add|make|change|fix|tweak|adjust|give|have|put|try|use|want|need|should|could|can|keep|start|stop|end|come|bring|take"
    r"|remove|delete|cut|drop|mute|unmute|kill|lower|raise|boost|reduce|turn|push|pull|pan|send|fade|automate|move|copy|repeat"
    r"|swap|replace|shorten|extend|slow|loud|louder|quiet|quieter|soft|softer|more|less|too|bit|little|much|up|down|left|right"
    r"|in|out|off|on|from|to|until|before|after|between|during|over|bar|bars|beat|beats|second|seconds|minute|db|hz|khz|bpm"
    r"|break|breakdown|build|buildup|intro|outro|chorus|verse|section|part|kick|kicks|hat|hats|clap|claps|snare|snares|ride"
    r"|cymbal|perc|percussion|tom|toms|rumble|bass|bassline|sub|lead|leads|pad|pads|synth|synths|arp|acid|vocal|vocals|vox|riser"
    r"|stab|stabs|drum|drums|melody|chord|chords|pluck|fx|reverb|delay|echo|eq|filter|cutoff|compressor|sidechain|saturation"
    r"|distortion|groove|swing|note|notes|sample|volume|level|mix|master|song|track|what|why|how|is|are|not|no|it|them|this|that"
    r"|and|then|but|also|so|because|if|when|where|than|like|sound|sounds|feel|feels|better|good|love|great|nice)\b", re.I,
)  # fmt: skip


def known_words(text: str) -> set[str]:
    found = {m[0].lower() for m in KNOWN.finditer(text)}
    return (
        found
        | ({"(a number)"} if re.search(r"\d", text) else set())
        | ({"(a question mark)"} if "?" in text else set())
    )


def names_of(said: Said | None) -> list[str]:
    """The tracks a piece is about, those of "hats and clap" too."""
    return [*said.tracks, *itertools.chain(*said.alike.values())] if said else []


def _tells(project: Project, sentence: str) -> bool:
    """An order without a word that sounds like one: "Sub to -9", "no hats in bars 1 to 16"."""
    one = _read(project, sentence)
    said = one["said"]
    sized = said is not None and any(n.step is not None or n.unit in ("db", "hz", "%") for n in said.numbers)
    return bool(one["edits"]) and (sized or one["rows"][0]["speaks"] > 1)


def _numbered(row: Row) -> bool:
    """Has each edit of it a number of its own? Of "drop the kick and raise the bass 2 dB" only one has. In "make the
    hats quieter and mute the clap" the word for the one is not said of the other."""
    ops = row["rows"][0]["edits"]
    return all(any(name in op for name in NUMBERS) for op in ops) and len(ops) <= len(row["said"].numbers)


def _and_the(project: Project, sentence: str) -> list[str]:
    """Takes "drop the hats 3 dB, and the clap" as two orders that say the same of each. [] when it is not like that."""
    marks = list(BETWEEN.finditer(sentence))
    names = [t["name"] for t in project.tracks if t["kind"] != "main"]
    if not marks:
        return []
    first, tail = sentence[: marks[-1].start()], sentence[marks[-1].end() :]
    spots, other = words._find(first, names), words._find(tail, names)
    if len(spots) != 1 or len(other) != 1 or len(tail.split()) > 4:
        return []
    begin, end, _found = spots[0]
    return [first, first[:begin] + tail[other[0][0] : other[0][1]] + first[end:]]


def _in_db(one: Row) -> str:
    """Reads "the clap up 1" as "the clap up 1 dB". The code takes a lone 1 for a pan, too. "" when that is not it."""
    said, text = one["said"], str(one["text"])
    bare = [n for n in said.numbers if not n.unit and 0 < n.value <= 24]
    if len(bare) != 1 or len(said.numbers) != 1 or said.returns or said.words & (say.PANS | {"pass", "hz"}):
        return ""
    return re.sub(rf"(?<![\w.]){bare[0].value:g}(?![\w.%])(?!.*\d)", lambda m: f"{m[0]} dB", text, count=1)


def taken(project: Project, message: str, about: Sequence[str] = (), all_of_it: bool = False) -> list[Row]:
    """A message as the pieces that each ask for an edit, in its order, with the edits that each one means (`_read`).
    `was` is the piece as it stands in the message: "pan them left 20%" is read as "pan Hats left 20%". `about`: the
    tracks it is about when it names none. `all_of_it`: it is an answer, so no sentence is taken for talk."""
    out, last = list[Row](), list(about)

    def add(was: str, text: str) -> Row:
        nonlocal last
        one = _read(project, text)
        if one["said"] is None:  # "The ride is too loud in the break. Take it down 2 dB."
            names = [t["name"] for t in project.tracks if t["kind"] in ("audio", "midi", "group")]
            last = [found[0] for _a, _b, found in words._find(text, names) if len(found) == 1] or last
            return {**one, "was": was}
        if not one["said"].tracks and last and not of_tempo(one["said"]):
            who = " and ".join(last)
            named = IT.sub(lambda _m: who, text, count=1) if IT.search(text) else f"{who} {text}"
            one = _read(project, named)
        if not one["edits"] and (in_db := _in_db(one)):
            again = _read(project, in_db)
            one = again if again["edits"] else one
        last = [name for name in names_of(one["said"]) if name != "Main"] or last
        return {**one, "was": was}

    def talk(text: str) -> bool:
        return not all_of_it and bool(TALK.match(text) or (STATE.search(text) and not WANTED.search(text)))

    for sentence in (BULLET.sub("", piece.strip()) for piece in SENTENCE.split(message)):
        if not sentence or len(sentence) > LONGEST or (OF_CODE.search(sentence) and not all_of_it):
            continue
        parts = clauses(sentence, project)
        if not parts and (
            _tells(project, sentence) or (last and AMOUNT.search(sentence) and (all_of_it or IT.search(sentence)))
        ):
            parts = [sentence]
        try:
            said = words.read(project, sentence)
            named = bool(said.tracks or of_tempo(said) or (last and (IT.search(sentence) or AMOUNT.search(sentence))))
        except ProjectError:
            said, named = None, True
        chat = talk(sentence) and (len(parts) == 1 or TALK.match(sentence))
        if not parts or chat or not (named or all_of_it):
            last = names_of(said) or last  # the next sentence may be about the same tracks
            continue
        before = last
        whole = add(sentence, sentence)
        if len(parts) == 1:
            also = [] if whole["edits"] else _and_the(project, sentence)
            twice = [add(sentence, text) for text in also]
            out += twice if twice and all(row["edits"] for row in twice) else [whole]
            continue
        last, place, rows = before, "", list[Row]()
        if (m := PLACE.match(parts[0])) and not re.search(r"\bbars?\b", sentence[m.end() :], re.I):
            place = m[0].strip()  # "In bars 9 to 16 drop the hats 3 dB, pan the ride left 20% and mute the clap"
        for part in parts:
            if talk(part):
                last = names_of(_read(project, part)["said"]) or last
                continue
            rows.append(add(part, part if not place or part.startswith(place) else f"{place} {part}"))
        if not all(row["edits"] for row in rows) and len(whole["edits"]) >= len(parts) and _numbered(whole):
            rows = [whole]  # "kick up 1 dB, hats down 2" says dB once
        out += rows
    level = {e["track"] for row in out for e in row["edits"] if e["do"] == "level"}
    return [
        row for row in out
        if row["edits"] or not (TOO.search(row["was"]) and row["said"] and set(names_of(row["said"])) & level)
    ]  # fmt: skip


def examples_of(project: Project, message: str, edits: Sequence[Edit], about: Sequence[str] = ()) -> list[Row]:
    """The pairs to train on that a message and its right edits make: {"text", "names", "messages", "do"}. One for each
    piece whose words say all that is right for its tracks. The model copies numbers and never makes one up, so for
    "make it quieter", answered with 3 dB, there is no pair."""
    out, left = list[Row](), [key(e) for e in edits]
    names = [t["name"] for t in project.tracks]

    def pair(said: Said, ops: Sequence[Op]) -> Row:
        ops = [{k: _whole(v) if isinstance(v, float) else v for k, v in op.items()} for op in ops]
        reply = json.dumps({"edits": ops}, separators=(",", ":"), ensure_ascii=False)
        return {"text": said.asked, "names": names, "do": ops[0]["do"],
                "messages": [*say_daw.messages(said), {"role": "assistant", "content": reply}]}  # fmt: skip

    pieces = [row for row in taken(project, message, about) if row["rows"]]
    if len(edits) == 1 and edits[0]["do"] in ("ask", "cannot"):
        asked = [row for row in taken(project, message, about) if row["said"] is not None and row["said"].tracks]
        return [pair(asked[0]["said"], [dict(edits[0])])] if len(asked) == 1 else []

    def fits(piece: Row) -> Row | None:
        rows = [row for row in piece["rows"] if all(key(e) in left for e in row["whole"])]
        return max(rows, key=lambda row: len(row["whole"]), default=None)  # the first of the longest: the likeliest

    def open_for(all_pieces: Sequence[Row]) -> set[str]:
        """The tracks that need more than what is said of them."""
        told = {key(e) for piece in all_pieces for e in (fits(piece) or {"whole": []})["whole"]}
        return {str(e.get("track")) for e in edits if key(e) not in told}

    more = open_for(pieces)
    smaller = list[Row]()
    for piece in pieces:  # of "drop the hats 3 dB, and mute the clap" one half can be right by itself
        parts = clauses(piece["text"], project) if fits(piece) is None or more & set(names_of(piece["said"])) else []
        smaller += [_read(project, part) for part in parts] if len(parts) > 1 else [piece]
    more = open_for(smaller)
    for piece in smaller:
        row = fits(piece)
        if row and not more & set(names_of(piece["said"])):
            out.append(pair(piece["said"], row["edits"]))
    return out
