"""Where the edits of `zpkt daw chat` don't fit the message, by zpkt's own checks (zpkt.daw.say_several). It holds nothing
back: the edit is made, the doubt is said beside it, and the person has the sound of before and `undo`.

Measured on December 29, 2026, on 100 hidden messages: the quick model alone had 90 right and 7 or 8 wrong. With the same
checks as a filter 0 to 2 were wrong, and 9 or 10 right ones were lost. So they say, and don't decide. Its usual mistake is
the place: an edit for the whole song when the message names a part of it.

A person says less in a conversation than in one message. So a number, a name or a place is held against the message only where
the message has some itself, and what was said before counts too.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from zpkt.daw import say_several
from zpkt.daw.model import ProjectError
from zpkt.daw.say_several import WHOLE_SONG, Message, Song, Unclear

Row = dict[str, Any]
Edit = dict[str, Any]
NTH = r"(?:first|second|third|fourth|last|final|next|1st|2nd|3rd|4th)"
PART = r"(?:pre-?chorus|chorus(?:es)?|verses?|bridge|break(?:down)?s?|drops?|build(?:-?up)?s?|hook|intro|outro|interlude|solo|middle|ending)"  # fmt: skip
SECTION = re.compile(  # "the drop", "second verse", "in chorus 2". Not "drop 2 dB"
    rf"\b(?:the|my|this|that|each|every|both|{NTH})\s+(?:{NTH}\s+)?{PART}\b"
    rf"|\b(?:in|into|of|during|over|through|for|from|until|before|after)\s+{PART}(?:\s+\d+)?\b",
    re.I,
)
SPAN = re.compile(r"\b(\d+)\s*(?:-|\u2013|to|through|until)\s*(\d+)\b")


def song_of(state: Row, sections: dict[str, tuple[int, int]] | None = None) -> Song:
    """The song as the checks take it, from `chat_words.state`."""
    tracks = [t["name"] for t in state["tracks"] if t["kind"] not in ("return", "main")]
    main = [t["name"] for t in state["tracks"] if t["kind"] == "main"]
    returns = [t["name"] for t in state["tracks"] if t["kind"] == "return"]
    return Song([*tracks, *main], returns, state["bars"], sections or {})


VAGUE = re.compile(  # what a person wants to hear, and not what to do
    r"\b(?:big(?:ger)?|huge|fuller|fatter|thicker|thinner|warm(?:er|th)?|cold(?:er)?|dark(?:er)?|bright(?:er)?|airy|airier|punch(?:y|ier)?|"
    r"energy|energetic|hype|impact|hit(?:s|ting)? harder|wide(?:r)?|space|spacious|room|breathe|dreamy|dreamier|lush|intimate|tighter|looser|"
    r"cleaner|clearer|muddy|muddiness|busy|empty|emptier|boring|interesting|exciting|tension|build[- ]up more|lift|groove|groovier|vibe|feel(?:s|ing)?|"
    r"stands? out|cut through|sit(?:s)? better|pop(?:s)?|glue|smooth(?:er)?|harsh|better|special|surprise|dramatic|softer|calm(?:er)?)\b",
    re.I,
)


DOES = re.compile(  # what to do, plainly
    r"\b(?:un)?mut(?:e|es|ed|ing)\b|\b(?:kill|remove|delete|solo|copy|paste|fade|pan|panned|swell|hp|lp|high-?pass|low-?pass|shelf|cut (?!through)"
    r"|take .{1,40}\bout|bring .{1,40}\bback)\b", re.I,
)  # fmt: skip


def vague(song: Song, text: str) -> bool:
    """Does the message say what it should be like, and not what to do? Then there is more than one good answer to it.
    Only when it is plain: at most one track, no size, no word that says to take something out, and no question."""
    message = Message(song, text)
    if len(message.hits) > 1 or any(n.unit or n.way for n in message.numbers) or DOES.search(message.text):
        return False
    if re.match(r"\s*(?:what|which|how|why|when|where|who|is|are|does|do|did)\b", text, re.I):
        return False
    named = [(a, b) for a, b, _found in message.hits]
    return any(not any(a < m.end() and m.start() < b for a, b in named) for m in VAGUE.finditer(message.text))


def _message(song: Song, text: str) -> Message:
    out = Message(song, text)
    names = [(a, b) for a, b, _found in out.hits]
    for m in SECTION.finditer(out.text):  # not where it is part of a track's name
        if not any(a < m.end() and m.start() < b for a, b in [*names, *out.spots]):
            out.spots.append(m.span())
    return out


def doubts(song: Song, text: str, made: Sequence[tuple[Edit, Edit]], before: Sequence[Row] = ()) -> list[tuple[Edit, str]]:  # fmt: skip
    """The edits that the message doesn't back up, each with why.

    `made`: what the model wrote and the edit that it became, for each edit. `before`: earlier messages, with "message" and
    "edits". The edits of one rule ("all hats") are doubted once."""
    message = _message(song, text)
    loose = vague(song, text)
    earlier = [_message(song, row["message"]) for row in before]
    known = [tuple(e["bars"]) for row in before for e in row["edits"] if e.get("bars")]
    known += [(int(a), int(b)) for row in before for a, b in SPAN.findall(row["message"])]
    out, seen = list[tuple[Edit, str]](), set[str]()
    for raw, edit in made:
        together = {e["track"] for _r, e in made if {**e, "track": ""} == {**edit, "track": ""}}
        changed = [e for row in before for e in row["edits"] if e.get("track") == edit.get("track")]
        why = _place(message, edit, [e for _raw, e in made], changed)
        if message.spots or not loose:  # "make it bigger": where is left to the model
            why = why or _said(_bars, message, earlier, known, edit)
        if "track" in raw and message.hits:
            why = why or _said(message.names, edit["track"], together)
        if not changed:
            why = why or _said(_size, message, raw, edit)
        same = json.dumps({**edit, "track": ""}, sort_keys=True) + why
        if why and not ("tracks" in raw and same in seen):
            out.append((edit, why))
        seen.add(same)
    return out


def _said(check: Callable[..., object], *about: Any) -> str:
    """Why the message doesn't back this up, or ""."""
    try:
        check(*about)
    except Unclear as why:
        return str(why)
    except ProjectError:
        return ""
    return ""


def _place(message: Message, edit: Edit, all_: Sequence[Edit], changed: Sequence[Edit]) -> str:
    """An edit of the whole song, though the message, or the one that it goes on from, is about a part of it."""
    if edit.get("bars"):
        return ""
    whole = "an EQ is always for the whole song" if edit["do"] == "eq" else "this changes the whole song"
    if message.spots:
        some = any(e.get("bars") for e in all_)
        everywhere = not (some or WHOLE_SONG.search(message.text)) or message.opens_with_a_place()
        return f"you named a place, and {whole}" if everywhere or message.said_in_a_place(edit) else ""
    last = next((e for e in reversed(changed) if e["do"] == edit["do"]), None)
    if last and last.get("bars") and not message.hits and not WHOLE_SONG.search(message.text):
        return f"the last one was for bars {last['bars'][0]} to {last['bars'][1]}, and {whole}"
    return ""


def _bars(message: Message, earlier: Sequence[Message], known: Sequence[tuple[int, ...]], edit: Edit) -> None:
    if not edit.get("bars") or tuple(edit["bars"]) in known:
        return
    first, last = edit["bars"]
    for one in earlier:
        if not _said(one.bars, first, last):
            return
    try:
        message.bars(first, last)
    except Unclear:
        raise Unclear(f"you didn't say bar{f's {first} to {last}' if last > first else f' {first}'}") from None
    if "goal" in edit:
        message.goal(edit["goal"])


def _size(message: Message, raw: Edit, edit: Edit) -> None:
    """The number of an edit, where the message has one of that kind, and the side of a pan."""
    do, track = edit["do"], str(edit.get("track", ""))
    name = {
        "level": "by" if "by" in edit else "to",
        "send": "by" if "by" in edit else "to",
        "pan": "far",
        "eq": "hz",
    }.get(do)
    if name is None or not isinstance(raw.get(name), int | float):
        return
    kind = "hz" if do == "eq" else str(do)
    if any(n.unit in say_several.UNIT_OF[kind] and (n.unit or n.way) for n in message.numbers):
        step = name == "by" if name in ("by", "to") else None
        message.number(kind, float(raw[name]), track if "track" in raw else "", step=step)
        if do == "pan" and edit.get("side") in ("left", "right"):
            message.side(edit["side"], abs(float(raw[name])), track)
