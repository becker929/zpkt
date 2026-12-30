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
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any

from zpkt.daw import chat_ears, chat_heard, planlog, say_several
from zpkt.daw.model import Project, ProjectError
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
    """The song as the checks take it, from `chat_words.state`. `sections`: else those that the person named (`Book`)."""
    sections = sections or {name: (a, b) for name, (a, b) in (state.get("sections") or {}).items()}
    tracks = [t["name"] for t in state["tracks"] if t["kind"] not in ("return", "main")]
    main = [t["name"] for t in state["tracks"] if t["kind"] == "main"]
    returns = [t["name"] for t in state["tracks"] if t["kind"] == "return"]
    return Song([*tracks, *main], returns, state["bars"], sections or {})


def without_names(song: Song, text: str, main: bool = True) -> str:
    """The message with a # for each letter of a track's name, for a look at its other words: "Loop" may be a track.
    `main`: also of the words for all of it, such as "the whole song"."""
    message = Message(song, text)
    bare = message.text
    for a, b, found in message.hits:
        if main or found != ["Main"]:
            bare = bare[:a] + "#" * (b - a) + bare[b:]
    return bare


VAGUE = re.compile(  # what a person wants to hear, and not what to do
    r"\b(?:big(?:ger)?|huge|fuller|fatter|thicker|thinner|warm(?:er|th)?|cold(?:er)?|dark(?:er)?|bright(?:er)?|airy|airier|punch(?:y|ier)?|"
    r"energy|energetic|hype|impact|hit(?:s|ting)? harder|wide(?:r)?|space|spacious|room|breathe|dreamy|dreamier|lush|intimate|tighter|looser|"
    r"cleaner|clearer|muddy|muddiness|busy|empty|emptier|boring|interesting|exciting|tension|build[- ]up more|lift|groove|groovier|vibe|feel(?:s|ing)?|"
    r"stands? out|cut through|sit(?:s)? better|pop(?:s)?|glue|smooth(?:er)?|harsh|better|special|surprise|dramatic|softer|calm(?:er)?)\b",
    re.I,
)


WHOLE_TRACKS = {"rename", "delete", "group", "ungroup"}  # of zpkt.daw.chat_tracks: they are about the empty ones too
DOES = re.compile(  # what to do, plainly
    r"\bre-?name\b|\bempty (?:tracks?|bus(?:es)?|groups?|channels?|ones)\b|\b(?:un)?mut(?:e|es|ed|ing)\b|\b(?:kill|remove|delete|solo|copy|paste|fade|pan|panned|swell|hp|lp|high-?pass|low-?pass|shelf|cut (?!through)"
    r"|take .{1,40}\bout|bring .{1,40}\bback)\b", re.I,
)  # fmt: skip


def sized(song: Song, text: str) -> bool:
    """Does the message have a size, such as "2 dB"?"""
    return any(n.unit or n.way for n in Message(song, text).numbers)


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


OPTIONS = re.compile(  # to choose from, so none of them is made. Not the saved versions of the song
    r"(?<!saved )(?<!old )(?<!my )(?<!the )(?<!which )(?<!what )\b(?:options|versions|alternatives|variations|variants|choices)\b"
    r"|\b(?:each|every|all)\b[^.;!?]*\b(?:as|on|in|with|for) (?:its|their|an?|separate) (?:own )?(?:options?|versions?|buttons?|keys?)\b"
    r"|\b(?:[2-8]|two|three|four|five|six|seven|eight) (?:\w+ )?(?:ways|ideas|takes)\b", re.I,
)  # fmt: skip
COUNT = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
MANY = re.compile(rf"\b([2-8]|{'|'.join(COUNT)})\s+(?:\w+\s+){{0,2}}?(?:options|versions|alternatives|variations|variants|choices|ways|ideas|takes)\b", re.I)  # fmt: skip


def options(text: str) -> int:
    """How many versions the message asks for, to choose from: 3 where it gives no number, and 0 if it asks for none."""
    if not OPTIONS.search(text) or re.match(
        r"\s*(?:what|which|how|why|when|where|who|is|are|does|do|did|open|save|delete)\b", text, re.I
    ):
        return 0
    found = MANY.search(text)
    return COUNT.get(found[1].lower(), 0) or int(found[1]) if found else 3


def _message(song: Song, text: str) -> Message:
    out = Message(song, text)
    names = [(a, b) for a, b, _found in out.hits]
    for m in SECTION.finditer(out.text):  # not where it is part of a track's name
        if not any(a < m.end() and m.start() < b for a, b in [*names, *out.spots]):
            out.spots.append(m.span())
    return out


CORRECTS = re.compile(
    r"\b(?:no|not|instead|rather|make (?:that|it)|meant?|only|just|back|again|total|altogether|than)\b", re.I
)


def as_said(song: Song, text: str, edits: Sequence[Edit]) -> list[Edit]:
    """A post hoc model adapter (zpkt.daw.adapters has those of the small model). "Hats down 2 dB" is 2 dB from now. The
    quick model once made it 1 dB, because an earlier message had left the hats 1 dB down: it reckoned from the song of
    before. So where a message has one size, a plain change, and all its level edits go that way, they get that size."""
    message = Message(song, text)
    sizes = [n for n in message.numbers if n.unit in say_several.UNIT_OF["level"] and (n.unit or n.way) and not n.gone]
    levels = [edit for edit in edits if edit["do"] == "level"]
    if len(sizes) != 1 or CORRECTS.search(message.text) or not levels:
        return list(edits)
    (size,) = sizes
    way = size.sign or size.way
    plain = (
        size.step is not False and way and size.value and all("by" in edit and edit["by"] * way > 0 for edit in levels)
    )
    return [
        {**edit, "by": way * (int(size.value) if size.value.is_integer() else size.value)}
        if plain and edit in levels
        else edit
        for edit in edits
    ]


ONE_OF = re.compile(r"\b(?:the|all|both|every|each|my|any|more|less|no)\s+(\w+)\b", re.I)


ALL = re.compile(  # every track there is
    r"\b(?:all|every|each)\s+(?:single\s+)?(?:of\s+)?(?:the\s+|my\s+)?(?:other\s+)?(?:tracks?|channels?|stems?)\b|\beverything\b"
    r"|\ball\s+of\s+(?:it|them)\b", re.I,
)  # fmt: skip
HELPER = re.compile(
    r"\b(?:clicks?|click track|metro(?:nomes?)?|mon|monitors?|monitoring|ref|refs|references?|guides?|count[- ]?in)\b",
    re.I,
)


ALL_ON = re.compile(rf"\b(?:un-?mute|turn on|switch on|bring back)\s+(?:{ALL.pattern})", re.I)
BUT = re.compile(r"\b(?:except|but|besides|apart|other|others|rest|not|bars?|until|from|\d+)\b", re.I)


def all_on(text: str, project: Project, edits: Sequence[Edit]) -> list[Edit]:
    """A post hoc adapter for "unmute all tracks": all means all. The model left out those that are muted in some bars only,
    since the message gave no bars. The edits that are still missing."""
    if not ALL_ON.search(text) or BUT.search(ALL_ON.sub(" ", text)) or any(edit["do"] == "mute" for edit in edits):
        return []
    done = {edit["track"] for edit in edits if edit["do"] == "unmute" and not edit.get("bars")}
    off = [t["name"] for t in project.tracks if not t.get("on", True) or any(not on for _at, on in (t.get("moves") or {}).get("on") or [])]  # fmt: skip
    return [{"do": "unmute", "track": name} for name in off if name not in done]


ALL_OFF = re.compile(
    rf"\bmute\s+(?:{ALL.pattern}|all|everyone)\s+(?:but|except(?:\s+for)?|besides|apart from|other than)\b", re.I
)
ALL_MUTED = re.compile(rf"\W*(?:(?:please|now|ok(?:ay)?|just|can you|could you)\W+)*mute\s+(?:{ALL.pattern}|all)(?:\W+(?:please|now))*\W*", re.I)  # fmt: skip


def of_all(text: str) -> bool:
    """Is it about all tracks at once? Then it has one meaning."""
    return bool(ALL_ON.search(text) or ALL_OFF.search(text) or ALL_MUTED.fullmatch(text))


HOW_MANY = re.compile(rf"\b(\d+|{'|'.join(COUNT)})\b", re.I)


def all_off(text: str, state: Row, now: Row, edits: Sequence[Edit]) -> list[Edit]:
    """A post hoc adapter for "mute all tracks", which a model once called impossible, and "mute all but the three saw tracks", where
    one left the kick on. The mutes that are still missing. `now`: the song with these edits. Only where it is certain what
    stays: nothing, as many as the message counts, or names in full."""
    if ALL_MUTED.fullmatch(text):
        return [{"do": "mute", "track": t["name"]} for t in now["tracks"] if t.get("plays") and t["heard"]]
    message = Message(song_of(state), text)
    if not (said := ALL_OFF.search(message.text)) or re.search(r"\bbars?\b", text, re.I) or not edits:
        return []
    if any(edit["do"] != "mute" or edit.get("bars") for edit in edits):
        return []
    rows = {t["name"]: t for t in now["tracks"]}
    sounds = [name for name, t in rows.items() if t.get("plays") and t["heard"]]
    behind = message.text[said.end() :]
    hits = [hit for hit in message.hits if hit[0] >= said.end()]
    stay = {name for _a, _b, some in hits for name in some}
    many = HOW_MANY.search(behind)
    counted = many and (COUNT.get(many[1].lower()) or int(many[1])) == sum(name in stay for name in sounds)
    in_full = bool(hits) and all(len(some) == 1 and message.text[a:b].lower() == some[0].lower() for a, b, some in hits)
    if not (counted or in_full) or any(rows[name]["kind"] == "group" for name in stay if name in rows):
        return []
    return [{"do": "mute", "track": name} for name in sounds if name not in stay]


MUTES = re.compile(  # "mute vocals and kick", and nothing else but a place
    r"\W*(?i:(?:(?:please|now|ok(?:ay)?|just|can you|could you)\W+)*mute)\s+(?P<what>[a-z]+(?:(?:\s*,\s*and\s+|\s*(?:,|&|\+)\s*|\s+and\s+)[a-z]+)*"
    r"|(?:all|the|my|all the|all my)\s+(?P<many>[a-z]+))(?:\s+(?:in|from|for|over)\s+bars?\s+\d+(?:\s*(?:-|\u2013|to)\s*\d+)?)?(?:\W+(?:please|now|too))*\W*"
)  # fmt: skip


def _of_a_kind(state: Row, word: str) -> list[str]:
    """The tracks that a common word means: "vocals" is each voice, and "fills" each track with a fill in its name. [] if it is no such
    word, or if it is one track's name: "mute bass" is about Bass, and not about Sub bass."""
    many = word.endswith("s") and not word.endswith("ss")
    if not many and any(t["name"].lower() == word for t in state["tracks"]):
        return []
    part, root = planlog.role(word), word.removesuffix("s") if many else word
    rows = [t for t in state["tracks"] if t.get("plays") and not HELPER.search(t["name"])]
    by_name = [t["name"] for t in rows if re.search(rf"\b{re.escape(root)}s?\b", t["name"], re.I)]
    return [t["name"] for t in rows if t["name"] in by_name or (part and t["role"] == part)]


def kinds_muted(text: str, state: Row) -> list[list[str]]:
    """For "mute vocals and kick" the tracks of each kind, else []. A bare word means all of its kind. "Mute the kick" may be the one that is
    heard, and "mute Vocals" is a track of that name: those are left to the model."""
    if not (said := MUTES.fullmatch(text)):
        return []
    words = [said["many"]] if said["many"] else re.split(r"\s*,\s*and\s+|\s*[,&+]\s*|\s+and\s+", said["what"])
    if said["many"] and not (re.search(r"[^s]s$", said["many"]) or said["what"].startswith("all")):
        return []
    found = [_of_a_kind(state, word) for word in words]
    return found if all(found) else []


def all_of_them(text: str, state: Row, now: Row, edits: Sequence[Edit]) -> list[Edit]:
    """A post hoc adapter for "mute vocals and kick", where a model left "Vocals leftover" on, and "mute fills", where it muted one of three. The
    mutes that are still missing. `now`: the song with these edits."""
    kinds = kinds_muted(text, state)
    if not kinds or not edits or any(e["do"] != "mute" or e.get("bars") != edits[0].get("bars") for e in edits):
        return []
    bars = edits[0].get("bars")
    rows = {t["name"]: t for t in now["tracks"]}
    left = [name for name in dict.fromkeys(name for some in kinds for name in some)
            if chat_ears.within(rows[name]["heard"], *(bars or (1, now["bars"])))]  # fmt: skip
    return [{"do": "mute", "track": name, **({"bars": bars} if bars else {})} for name in left]


ONLY_HERE = re.compile(r"\b(?:currently|at the moment|right now|where i am|this bit|while|when|during|until|before|after)\b", re.I)  # fmt: skip
PLACED = frozenset(
    ["level", "pan", "send", "send_off", "eq", "mute", "unmute"]
)  # edits that are for the whole song without "bars"


def not_only_here(song: Song, text: str, edits: Sequence[Edit], here: tuple[int, int] | None, before: Sequence[Row] = ()) -> list[Edit]:  # fmt: skip
    """A post hoc adapter for a model that knows which bars the person hears. "Mute vocals and kick" became a mute of bars 1 to 5, since those
    were playing. What is heard tells what a message is about, and not where its edits end. So where the message has no place, and
    no earlier one gave these bars, an edit of the heard bars is one of the whole song. A small part of them stays: "the last hit"."""
    message = _message(song, text)
    if not here or message.spots or chat_heard.HERE.search(text) or ONLY_HERE.search(text) or vague(song, text):
        return list(edits)
    known = [tuple(e["bars"]) for row in before for e in row["edits"] if e.get("bars")]
    known += [(int(a), int(b)) for row in before for a, b in SPAN.findall(row["message"])]

    def as_heard(edit: Edit) -> bool:
        bars = edit.get("bars")
        if not bars or edit["do"] not in PLACED or tuple(bars) in known:
            return False
        alike = [e for e in edits if (e["do"], e["track"]) == (edit["do"], edit["track"])]
        its = min(bars[1], here[1]) - max(bars[0], here[0]) + 1  # of the heard bars
        same = abs(bars[0] - here[0]) <= 1 and 2 * its >= here[1] - here[0] + 1  # they begin together
        around = bars[0] <= here[0] and here[1] <= bars[1]
        return (same or around) and all(e.get("bars") in (bars, None) for e in alike)

    return [{k: v for k, v in edit.items() if k != "bars"} if as_heard(edit) else edit for edit in edits]


def left_alone(state: Row, text: str, edits: Sequence[Edit]) -> tuple[list[str], list[str]]:
    """A post hoc adapter for "all tracks": a person means the music. So these tracks are no part of it: helpers such as a click or
    a monitor track, and empty ones. Not if the message names them, and a helper that is heard can still be muted."""
    if not (said := ALL.search(text)):
        return [], []
    rows, bare = {t["name"]: t for t in state["tracks"]}, text[: said.start()] + text[said.end() :]
    named = {name for name in rows if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", bare, re.I)}
    helpers, empty = list[str](), list[str]()
    for name in dict.fromkeys(edit["track"] for edit in edits if edit["do"] not in WHOLE_TRACKS):
        row = rows.get(name)
        if row is None or name in named or row["kind"] in ("return", "main"):
            continue
        if row["empty"] and not re.search(r"\bempty\b", bare, re.I):
            empty.append(name)
        elif HELPER.search(name) and not HELPER.search(bare):
            silenced = any(edit["track"] == name and edit["do"] in ("mute", "cut") for edit in edits)
            helpers += [] if row["heard"] and silenced else [name]
    return helpers, empty


def left_out(song: Song, text: str, edits: Sequence[Edit], roles: Collection[str]) -> list[str]:
    """What the message asks for by a common name that no track of this song has: "mute all claps" in a song without one.
    `roles`: the parts that its tracks have by their names. The quick model leaves such a part out without a word."""
    message, out = Message(song, text), list[str]()
    spoken = [(a, b) for a, b, _found in message.hits]
    for m in ONE_OF.finditer(message.text):
        part = planlog.role(m[1])
        if part is None or part in roles or part in ("reverb", "delay", "effect", "drums") or SECTION.search(m[0]):
            continue
        if not any(a < m.end(1) and m.start(1) < b for a, b in spoken) and m[1].lower() not in out:
            out.append(m[1].lower())
    return out


NOT_IT = r"(?<!don't )(?<!do not )(?<!not )(?<!without )(?<!never )(?<!no )"
FADER = re.compile(r"\b(?:db|fader|level|volume|louder|quieter|left|right|cent(?:er|re)|pan)\b", re.I)
ASKED = (  # a word that says what to do, and the edits of which one does it
    (
        rf"{NOT_IT}\b(?:shift|nudge|slide|move)\b|\bstart(?:s|ing)? (?:\w+ ){{0,4}}?(?:on|at) (?:the )?(?:down-?beat|up-?beat|beat|bar)\b",
        {"shift", "shift_back", "move", "copy", "repeat", "cut", "group", "ungroup"},
    ),
    (rf"{NOT_IT}\b(?:copy|duplicate|repeat|loop|replace)\b", {"copy", "repeat", "shift", "move", "cut"}),
    (rf"{NOT_IT}\bmute\b", {"mute", "cut", "fade_out", "delete"}),
    (rf"{NOT_IT}\bun-?mute\b", {"unmute"}),
    (rf"{NOT_IT}\bpan\b", {"pan"}),
    (rf"{NOT_IT}\bfade\b", {"fade", "fade_in", "fade_out"}),
)  # fmt: skip
CLAUSE = re.compile(r"(?<=[.!?;])\s+|\n+|,?\s+\b(?:and(?: also| then)?|also|then|but)\b\s+", re.I)


def undone(song: Song, text: str, edits: Sequence[Edit]) -> list[str]:
    """The parts of a message that say plainly what to do, and that no edit does: "unmute vocals. Also shift the two clips". On
    December 29, 2026, the quick model made the first half of that, and said nothing of the other."""
    if re.match(r"\s*(?:what|which|how|why|when|where|who|is|are|does|do|did)\b", text, re.I):
        return []
    made, out = {edit["do"] for edit in edits}, list[str]()
    parts, bare = CLAUSE.split(text), CLAUSE.split(without_names(song, text, main=False))
    for its, part in zip(
        bare, parts if len(parts) == len(bare) else bare, strict=True
    ):  # the one in the person's words
        for n, (says, do) in enumerate(ASKED):
            if re.search(says, its, re.I) and not made & do and not (n == 0 and FADER.search(its)):
                out.append(re.sub(r"^(?:and|also|then|but)\s+", "", part.strip(" ,.;!"), flags=re.I))
                break
    return out


def doubts(song: Song, text: str, made: Sequence[tuple[Edit, Edit]], before: Sequence[Row] = (),
           into: Mapping[str, str | None] | None = None, *, one_of: bool = False) -> list[tuple[Edit, str]]:  # fmt: skip
    """The edits that the message doesn't back up, each with why.

    `made`: what the model wrote and the edit that it became, for each edit. `before`: earlier messages, with "message" and
    "edits". `into`: the bus that each track plays into. The edits of one rule ("all hats") are doubted once.
    `one_of`: they are one of several versions, which are heard before one is made. zpkt chose their bars and tracks, so a
    track is not doubted, and bars only are when the message has a place."""
    message = _message(song, text)
    loose = one_of or vague(song, text)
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
        if "track" in raw and message.hits and not one_of and not _covers(message, edit["track"], into or {}):
            why = why or _said(message.names, edit["track"], together)
        if not changed:
            why = why or _said(_size, message, raw, edit)
        same = json.dumps({**edit, "track": ""}, sort_keys=True) + why
        if why and not ("tracks" in raw and same in seen):
            out.append((edit, why))
        seen.add(same)
    return out


def _covers(message: Message, track: str, into: Mapping[str, str | None]) -> bool:
    """ "All pads" fits "Pads" and "Pad group", and the one plays into the other: so either of them is meant."""

    def chain(name: str) -> set[str]:
        out, now = {name}, into.get(name)
        while now and now not in out:
            out.add(now)
            now = into.get(now)
        return out

    return any(
        len(found) > 1 and track in found and all(track in chain(one) or one in chain(track) for one in found)
        for _a, _b, found in message.hits
    )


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
    if edit.get("bars") or edit.get("placed"):
        return ""
    if message.spots:
        some = any(e.get("bars") for e in all_)
        everywhere = not (some or WHOLE_SONG.search(message.text)) or message.opens_with_a_place()
        return (
            "you named a place, and this changes the whole song" if everywhere or message.said_in_a_place(edit) else ""
        )
    last = next((e for e in reversed(changed) if e["do"] == edit["do"]), None)
    if last and last.get("bars") and not message.hits and not WHOLE_SONG.search(message.text):
        return f"the last one was for bars {last['bars'][0]} to {last['bars'][1]}, and this changes the whole song"
    return ""


def _bars(message: Message, earlier: Sequence[Message], known: Sequence[tuple[int, ...]], edit: Edit) -> None:
    if not edit.get("bars") or edit.get("placed") or tuple(edit["bars"]) in known:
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
    way = kind != "hz"  # "cut the mud in bars 13 to 16" has a way, and no number of an EQ
    if any(n.unit in say_several.UNIT_OF[kind] and (n.unit or (way and n.way)) for n in message.numbers):
        step = name == "by" if name in ("by", "to") else None
        message.number(kind, float(raw[name]), track if "track" in raw else "", step=step)
        if do == "pan" and edit.get("side") in ("left", "right"):
            message.side(edit["side"], abs(float(raw[name])), track)
