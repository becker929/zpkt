"""The second form of a model for `zpkt daw say`: trained on zpkt daw's own edits.

The first form (zpkt.daw.say) answers with the commands of zpkt.engine's song spec. Those have no muting, no cutting and
no bars, and no way to say "that is not clear". This one has them, and it is asked less: it reads the sentence as
`words.read` wrote it, and answers with what is meant, the numbers copied as they stand there:

    SONG:{"tracks":["Hats"],"returns":[]}    take the Hats down 3 dB in bars 17 to 24
    {"edits":[{"do":"level","track":"Hats","by":-3}]}

It never says bars and never does a sum. `steps` holds each answer against the sentence, as for the first form. Where the
words are certain and the model says something else, the edit is refused. Where the words are not ("knock 3 dB off"), the
model decides.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

from zpkt.daw.model import Project
from zpkt.daw.say import CannotYet, Step, Unclear, _Asked, _scaled, _shown, _tempo, _whole
from zpkt.daw.words import Number, Said

FIRST = (
    "Say as JSON which edits of the song this order means. Copy its numbers. "
    "If it leaves something open, ask. If it is no edit of this kind, say cannot."
)
BANDS = ("hp", "lp", "bell", "ls", "hs")
# What the model can answer: each edit's fields in their order. "?" may be left out; "a|b" is one of the two.
EDITS: dict[str, str] = {
    "level": "track by|to",
    "pan": "track side far?",
    "send": "track return by|to",
    "send_off": "track return",
    "eq": "track band hz db?",
    "fade": "track from? to",
    "fade_in": "track to?",
    "fade_out": "track",
    "fade_pan": "track from to",
    "mute": "track",
    "unmute": "track",
    "cut": "track",
    "move": "track",
    "copy": "track",
    "tempo": "by|to",
    "ask": "for",
    "cannot": "",
}


def schema(said: Said, most: int = 3) -> dict[str, Any]:
    text = {"type": "string"}
    kinds = {
        "track": {**text, "enum": _shown(said) or ["Main"]}, "return": {**text, "enum": said.returns},
        "side": {**text, "enum": ["left", "right", "center"]}, "band": {**text, "enum": list(BANDS)},
        "for": {**text, "enum": ["amount", "meaning"]},
    }  # fmt: skip
    variants = []
    for edit, fields in EDITS.items():
        if "return" in fields.split() and not said.returns:
            continue
        forms = [fields.replace("by|to", one) for one in ("by", "to")] if "|" in fields else [fields]
        for form in forms:
            names = [field.rstrip("?") for field in form.split()]
            variants.append(
                {
                    "type": "object",
                    "properties": {
                        "do": {"const": edit},
                        **{name: kinds.get(name, {"type": "number"}) for name in names},
                    },
                    "required": ["do", *(field for field in form.split() if not field.endswith("?"))],
                    "additionalProperties": False,
                }
            )
    return {
        "type": "object",
        "properties": {"edits": {"type": "array", "minItems": 1, "maxItems": most, "items": {"anyOf": variants}}},
        "required": ["edits"],
        "additionalProperties": False,
    }


def messages(said: Said) -> list[dict[str, str]]:
    """What the model reads, as the training data has it."""
    song = json.dumps({"tracks": _shown(said), "returns": said.returns}, separators=(",", ":"), ensure_ascii=False)
    text = re.sub(
        r"(\d+(?:\.\d+)?)\s*k(?:hz)?\b",
        lambda m: f"{float(m[1]) * 1000:g} Hz",
        said.text.replace("<|", "< |"),
        flags=re.I,
    )
    return [{"role": "system", "content": f"{FIRST}\nSONG:{song}"}, {"role": "user", "content": text}]


def prompt(_project: Project, said: Said) -> str:
    turns = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages(said))
    return f"{turns}<|im_start|>assistant\n"


# ---- what was meant ----------------------------------------------------------------------------------------------------


def _agreed(n: Number, op: dict[str, Any]) -> dict[str, Any]:
    """A level as the model took it, unless the words are certain of something else."""
    by = "by" in op
    value = float(op["by" if by else "to"])
    way = -1 if value < 0 else 1
    if n.step is not None and n.step != by:
        raise Unclear(f"is {n.value:g} dB the new level, or a change? Say 'to -{n.value:g} dB' or 'by {n.value:g} dB'")
    if by and n.way and n.way != way:
        raise Unclear(f"{n.value:g} dB more or less? Say 'up' or 'down'")
    if not by and value and way != (-1 if n.signed and n.way < 0 else 1):
        raise Unclear(f"is the new level {n.value:g} dB or -{n.value:g} dB?")
    return {"by": value} if by else {"to": value}


def _pan(asked: _Asked, op: dict[str, Any], track: str) -> float:
    side = {"left": -1, "center": 0, "right": 1}[op["side"]]
    if not side:
        return 0.0
    if asked.said.words & {"right" if side < 0 else "left"} and not asked.said.words & {op["side"]}:
        raise Unclear("to the left or to the right?")
    if "far" not in op:
        if asked.said.words & {"hard", "fully", "all", "completely", "extreme"}:
            return float(side)
        raise Unclear("how far? Say it as in: pan the hats left to -0.3, or 30% left")
    (far,) = _scaled("pan", asked.take("pan", float(op["far"]), track))
    if far > 1:
        raise Unclear(f"a pan goes from -1 (left) to 1 (right), or in per cent. {far:g} is neither")
    return side * far


def _place(said: Said, many: bool) -> tuple[int, int] | None:
    if len(said.places) > 1:
        raise Unclear("it names two places. Say one edit at a time")
    if said.places and many:
        first = min((said.text.find(name) for name in said.tracks), default=0)
        if said.text.find("bars ") > first >= 0:
            raise Unclear("which of these is only for the bars? Say one edit at a time, or the bars first")
    return said.places[0] if said.places else None


MUTING = {"mute", "mutes", "muted", "muting", "silence", "silenced", "silent"}
CLIPS = {"clip", "clips", "note", "notes", "delete", "deleted", "deleting", "erase", "erased"}
CUTTING = CLIPS | {
    "cut", "remove", "removed", "removing", "clear", "cleared", "clearing", "wipe", "strip", "chop", "trim", "slice", "rip",
    "empty", "emptied", "part", "parts",
}  # fmt: skip


def muted_or_cut(said: Said, do: str) -> str:
    """A mute and a cut both make bars silent, but an echo on the track rings on into a cut. So the words decide where
    they can: "delete the clips" is a cut, and "mute" is a mute. A loose word ("drop the hats in bars 17 to 24") is a
    mute, for it works on a group too. Where the words say both, the model's answer stands."""
    muting, clips = bool(said.words & MUTING), bool(said.words & CLIPS)
    if muting != clips:
        return "mute" if muting else "cut"
    return "mute" if do == "cut" and not said.words & CUTTING else do


def meant(said: Said, ops: list[dict[str, Any]]) -> tuple[list[Step], _Asked]:
    """What these edits of the sentence are as steps, each held against its words, and the numbers that are left."""
    kinds = [str(op["do"]) for op in ops]
    asked, place, out = _Asked(said), _place(said, len({*kinds}) > 1 or len(kinds) > 1), list[Step]()
    if place and {*kinds} <= {"mute", "cut"}:  # beside another kind of edit a word may be about that one
        kinds = [muted_or_cut(said, do) for do in kinds]
    for op, do in zip(ops, kinds, strict=True):
        track = str(op["track"])
        if do == "level":
            n = asked.take("volume", float(op.get("by", op.get("to", 0))), track)
            out.append(Step("volume", track, bars=place, **_agreed(n, op)))
        elif do == "pan":
            out.append(Step("pan", track, to=_pan(asked, op, track), bars=place))
        elif do == "send_off":
            out.append(Step("send", track, to=0.0, db=False, bars=place, back=str(op["return"])))
        elif do == "send":
            n = asked.take("send", float(op.get("by", op.get("to", 0))), track)
            level: dict[str, Any] = _agreed(n, op) if n.unit == "db" else {"to": _scaled("send", n)[0], "db": False}
            out.append(Step("send", track, bars=place, back=str(op["return"]), **level))
        elif do == "eq":
            if place:
                raise CannotYet("a new EQ is there for the whole song. zpkt daw cannot add one for some bars yet")
            out.append(Step("eq", track, band=_eq(asked, op, track)))
        elif do.startswith("fade"):
            out.append(_fade(asked, op, do, track, place))
        elif do in ("mute", "unmute"):
            out.append(Step(do, track, bars=place))
        else:
            if place is None or (do != "cut" and said.goal is None):
                raise Unclear("which bars, and where to? As in: copy the clap in bars 9 to 16 to bar 25")
            out.append(Step(do, track, bars=place, goal=said.goal if do != "cut" else None))
    out += [Step(**{**step.__dict__, "track": name}) for step in list(out) for name in said.alike.get(step.track, [])]
    return out, asked


def steps(said: Said, answer: str, tempo: float) -> list[Step]:
    """The model's answer, held against the sentence."""
    try:
        ops = json.loads(answer)["edits"]
        kinds = [str(op["do"]) for op in ops]
    except (ValueError, KeyError, TypeError):
        raise Unclear("the model gave no edit for this. Say it in other words") from None
    if "ask" in kinds:
        amount = ops[kinds.index("ask")].get("for") == "amount"
        raise Unclear("by how much? Say a number, as in: by 3 dB" if amount else "say one change and its amount")
    if "cannot" in kinds:
        raise CannotYet("zpkt daw has no edit for this yet")
    if "tempo" in kinds:
        raise CannotYet(f"zpkt daw cannot change a song's tempo yet{_tempo(said, tempo)}")
    out, asked = meant(said, ops)
    _whole(said, asked, out, negated=False)
    return out


def _eq(asked: _Asked, op: dict[str, Any], track: str) -> str:
    band, hz = str(op["band"]), asked.take("hz", float(op["hz"]), track).value
    if band in ("hp", "lp"):
        return f"{band}={hz:g}"
    if "db" not in op:
        raise Unclear(f"by how much at {hz:g} Hz? As in: cut 3 dB at {hz:g} Hz")
    value = float(op["db"])
    n = asked.take("gain", value, track)
    if n.way and n.way != (-1 if value < 0 else 1):
        raise Unclear(f"{n.value:g} dB more or less at {hz:g} Hz?")
    return f"{band}={hz:g},{value:g}"


ENDS = {  # the numbers of a fade that are certain: where it starts, and where it ends
    "from": re.compile(r"\b(?:from|start(?:s|ing)? (?:at|from))(?: about| around)? (?:minus )?[-+]?(\d+(?:\.\d+)?)", re.I),
    "to": re.compile(r"\bto(?: about| around)? (?:minus )?[-+]?(\d+(?:\.\d+)?)", re.I),
}  # fmt: skip


def _right_end(text: str, name: str, value: float) -> None:
    """A fade from -20 dB is no fade to -20 dB, whatever the model says."""
    text = re.sub(r"\bbars? \d+ to \d+", "", text)
    told = {end: any(math.isclose(float(n), abs(value)) for n in rule.findall(text)) for end, rule in ENDS.items()}
    if told["to" if name == "from" else "from"] and not told[name]:
        raise Unclear(
            f"does the fade start or end at {value:g}? Say both, as in: from -12 dB to -6 dB over bars 9 to 16"
        )


def _fade(asked: _Asked, op: dict[str, Any], do: str, track: str, place: tuple[int, int] | None) -> Step:
    if place is None:
        raise Unclear("over which bars? As in: over bars 9 to 16")

    def said(name: str) -> float | None:
        if name not in op:
            return None
        value = float(op[name])
        if do != "fade_pan":  # there -0.5 and 0.5 may be both ends, and the words name only one
            _right_end(asked.said.text, name, value)
        n = asked.take("pan" if do == "fade_pan" else "volume", value, track, anywhere=True)
        if value and n.signed and (value < 0) != (n.way < 0 or n.way == 0):
            raise Unclear(f"is that {n.value:g} or -{n.value:g}?")
        return math.copysign(_scaled("pan", n)[0], value) if do == "fade_pan" else value

    begin = said("from")  # in the order of the sentence: both may be the same number, once with a minus
    if do == "fade_pan":
        return Step("fade", track, to=said("to"), begin=begin, bars=place, db=False, what="pan")
    if do == "fade_out":
        return Step("fade", track, to=-math.inf, bars=place)
    if do == "fade_in":
        to = said("to")
        return Step("fade", track, to=to, by=0.0 if to is None else None, begin=-math.inf, bars=place)
    return Step("fade", track, to=said("to"), begin=begin, bars=place)
