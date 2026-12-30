"""Clips by the beat: "start the vocals on beat 2", "the hats half a beat later", "shift them back".

A kind of edit of `zpkt daw chat` (zpkt.daw.chat_kinds). A plain move goes from bar to bar. This one takes whole clips, and puts
them on any beat. The lines that it makes are those that `zpkt daw set` has had for long: `Vox: move 0 16 to 1`.

    {"do": "shift", "track": "Vox", "by": 1}                                all of its clips a beat later. -1 is earlier
    {"do": "shift", "track": "Vox", "clip": [1, 1], "to": [1, 2]}           the clip at bar 1, beat 1 begins at beat 2
    {"do": "shift", "track": "Vox", "bars": [1, 8], "by": 0.5, "copy": true}   those that begin in these bars, once more
    {"do": "shift_back"}                                                    the last move, and nothing but that

**The model hears where the clips begin and end** (`chat_words.clips_of`), as bar and beat: only for the tracks that such a message
is about, and only then. No name of a clip goes along.

**"Try beats 2, 3 and 4" is one message with several meanings** (`chat_words.readings`): each is heard, and none is made until the
person takes one. `readings` puts the names in, where the model wrote the places one after another.

As an edit that is whole, `from` and `until` are the beats of the song that move, and `beats` is how far. `bars` are those in
which something sounds new.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_checks, chat_ears, chat_words, say_several
from zpkt.daw.chat_kinds import Edit, Kind
from zpkt.daw.model import Clip, Project, ProjectError
from zpkt.daw.words import BAR

Row = dict[str, Any]
NEAR = 0.05  # beats: a clip that begins so close to a place begins there
LONGER = 512  # bars that a song may grow by at once
SOME = (
    r"(?:an?|one|two|three|four|five|six|seven|half an?|a half|a quarter(?: of an?)?|a few|a couple(?: of)?|[\d.,/]+)"
)
UNIT = r"(?:beats?|(?:quarter|eighth|sixteenth|8th|16th|1/4|1/8|1/16)s?(?:[- ]notes?)?|(?:quarter|half|1/2)[- ]notes?)"
SOONER = r"(?:earlier|later|sooner|forwards?|backwards?|ahead|to the (?:left|right))"
OTHER = r"(?:db|louder|quieter|up|down|pitch|octaves?|semitones?|fader|level|volume|pan|percent|%|left|right|cent(?:er|re)|bars? \d+ ?(?:-|–|to) ?\d+)"
ASKS = re.compile(
    rf"\b{SOME} {UNIT} {SOONER}\b|\b(?:by|for) {SOME} {UNIT}\b"
    r"|\bbeats? (?:\d|one\b|two\b|three\b|four\b)|\b(?:first|second|third|fourth|last|other|different|another|next|1st|2nd|3rd|4th) beats?\b"
    r"|\b(?:off|down|up)-?beats?\b|\bthe (?:one|two|three|four)\b(?= of (?:the |each |every )?(?:bars?|measures?))"
    r"|\b(?:first|last|latter|former|other|two|three|both|those|these|that|which) (?:\w+ ){0,2}?(?:clips?|cop(?:y|ies))\b"
    rf"|\b{SOME} (?:bars?|measures?) {SOONER}\b|\b(?:start|begin|come in|play|move|shift|put)\w*\b[^.;,!?]*\b(?:earlier|later|sooner)\b"
    r"|\bclips?\b[^.;,!?]*\b(?:start|begin|move|shift|sit|line up|align)\w*\b|\b(?:start|begin|move|shift|slide|line up|align|place|put)\w*\b[^.;,!?]*\bclips?\b"
    rf"|(?<!pitch )(?<!pitch-)\b(?:shift(?:ed|ing|s)?|slid(?:e|es|ing)|nudg(?:e|ed|es|ing))\b(?![^.;,!?]*(?<!\w){OTHER}(?!\w))",
    re.I,
)
BACK = re.compile(
    r"\b(?:shift|move|put|slide|nudge|bring)\w*\b[^.;!?]*\bback\b|\bback (?:to )?(?:where|to their|to its|to the (?:old|original))\b|\bwhere (?:they|it) (?:were|was|sat)\b"
    r"|\bundo\b[^.;!?]*\b(?:move|shift|nudge)\b",
    re.I,
)
PLACES = re.compile(r"\bbeats?\b", re.I)
WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "first": 1, "second": 2, "third": 3, "fourth": 4}
MOVES = ("shift", "move")
THE_CLIPS = re.compile(  # and not "the clips of the pad", which has a # for each letter of a track's name
    r"\b(?:the|those|these|both|two|three|four)\s+(?:(?:two|three|four|new|copied|moved)\s+)?(?:clips|copies)\b(?! (?:of|in|on|from) (?:the )?#)"
    r"|\b(?:the|that|this)\s+(?:(?:new|copied|moved)\s+)?(?:clip|copy)\b(?! (?:of|in|on|from) (?:the )?#)",
    re.I,
)
THEM = re.compile(r"\b(?:them|they|those|these)\b", re.I)
EVERY = re.compile(r"\b(?:all|every|each|whole|entire|everything)\b", re.I)
FIRST_BAR = re.compile(r"\b(?:first|1st) (?:measure|bar)\b(?! (?:of|in) (?!the (?:song|track|arrangement)\b))", re.I)
NEAR_THE_START = 8  # bars: for clips that begin in these, "the first measure" is bar 1 of the song


class Beats(Kind):
    name = "beats"
    does = frozenset({"shift", "shift_back"})
    clips = True

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        bare = chat_checks.without_names(chat_checks.song_of(song), message, main=False)
        last = before[-1] if before else {}
        moved = [e["do"] for v in [last, *(last.get("versions") or [])] for e in v.get("edits") or []]
        return bool(ASKS.search(bare) or "shift" in moved or (song.get("moved") and BACK.search(bare)))

    def forms(self, message: str, project: Project, song: Row) -> str:
        last = song.get("moved") or {}
        back = (
            f'{{"do":"shift_back"}}  takes back the last move alone, and what was edited since stays. The last move: {"; ".join(map(chat_words.in_plain, last["edits"]))}'
            if last
            else "No clip was moved so far, so there is no move to take back. When the message wants that, say so, and say where the clips are."
        )  # fmt: skip
        put = song.get("put") or {}
        those = "; ".join(f'"track":{json.dumps(name, ensure_ascii=False)},"bars":{json.dumps(bars)}' for name, bars in put.items())  # fmt: skip
        mine = f'"The clips" or "those clips" are those that your last edits put there, and not the others of that track. Write them so: {those}.' if put else '"The clips" are all of T.'  # fmt: skip
        some = ',"bars":' + json.dumps(next(iter(put.values()))) if put else ""
        return f"""{{"do":"shift","track":T,"by":1}}  the clips of T begin that many beats later. "by":-1 is earlier, 0.5 is half a beat and 4 a bar. Clips can go to any beat
"to":[1,2] in place of "by": the first of these clips begins at bar 1, beat 2, and the others keep their distance to it.
Which clips: "clip":[5,3] only the one that begins at bar 5, beat 3. "bars":[1,8] those that begin in these bars. Neither of them: all of T.
"tracks" may be there in place of "track", also as a list of names. They move together. "copy":true leaves the clips where they are, and puts copies there.
{back}
{mine}
"The first measure" is bar 1 of the song, so its beat 2 is "to":[1,2]. Only for clips that begin after bar {NEAR_THE_START} it is the bar that they begin in.
Several clips of a track move in one edit: "to" is the place of the first of them. Never send two edits that go to the same place.
When the message has several places to try, each is one meaning, with a line before its edit. Each begins from the song as it is now:
{{"do":"reading","says":"start on beat 2"}}
{{"do":"shift","track":T{some},"to":[1,2]}}
{{"do":"reading","says":"start on beat 3"}}
{{"do":"shift","track":T{some},"to":[1,3]}}"""

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        if raw["do"] == "shift_back":
            return _back(project, song)
        names, by_rule = _tracks(raw, song), "track" not in raw or len(_tracks(raw, song)) > 1
        spans, whole = dict[str, tuple[float, float, int]](), {k: raw[k] for k in ("clip", "bars") if raw.get(k)}
        for name in names:
            if span := _taken(project, name, raw, song):
                spans[name] = span
        if not spans:
            where = f" in {_bars(raw['bars'])}" if raw.get("bars") else ""
            if raw.get("clip"):
                some = "; ".join(chat_words.clips_told(project, name) for name in names[: chat_words.MOST_TRACKS])
                raise ProjectError(f"no clip begins at {json.dumps(raw['clip'])}. The clips are: {some}")
            raise chat_words.Never(f"{chat_ears.some(names)} {'have' if by_rule else 'has'} no clip{where}")
        first = min(begin for begin, _end, _n in spans.values())
        by = _beat(raw["to"]) - first if raw.get("to") is not None else raw["by"]
        if isinstance(by, bool) or not isinstance(by, int | float) or not math.isfinite(by):
            raise ProjectError('"by" is a number of beats')
        last = max(end for _begin, end, _n in spans.values())
        if last + by <= 0:
            raise chat_words.Never("that is before the song begins")
        if last + by > (song["bars"] + LONGER) * BAR:
            raise ProjectError(f'"{"to" if raw.get("to") is not None else "by"}" is far behind the end of the song')
        return [
            _edit(name, begin, end, float(by), n, project, copy=raw.get("copy") is True, **whole)
            for name, (begin, end, n) in spans.items()
        ]

    def lines(self, edit: Edit, project: Project) -> list[str]:
        begin, until, by = edit["from"], edit["until"], edit["beats"]
        begin = max(begin, -by)  # what would be before the song goes
        if not by or begin >= until:
            return []
        verb = "copy" if edit.get("copy") else "move"
        return [f"{edit['track']}: {verb} {_number(begin)} {_number(until)} to {_number(max(0.0, begin + by))}"]

    def plain(self, edit: Edit) -> str:
        begin, by, n = edit["from"], edit["beats"], edit["clips"]
        now, who = _place(max(0.0, begin + by)), edit["track"]
        if "back" in edit:
            return f"{who} back where it was, from {now}"
        if edit.get("copy"):
            return f"{who}: {'the clip' if n == 1 else f'{n} clips'} from {_place(begin)} also from {now}"
        if n == 1:
            return f"{who}: the clip from {_place(begin)} now starts at {now}"
        what = f"{n} clips" if n else "what plays there"
        return f"{who}: {what} {_far(by)}, the first now at {now}"

    def doubt(self, message: str, raw: Edit, edit: Edit, project: Project) -> str:
        """What the move costs, and a way or a beat that the message doesn't say."""
        if "back" in edit:
            return edit.get("lost", "")
        said, by = message.lower(), edit["beats"]
        if "by" in raw and by:
            other = r"\b(?:earlier|sooner)\b" if by > 0 else r"\blater\b"
            same = r"\blater\b" if by > 0 else r"\b(?:earlier|sooner)\b"
            if re.search(other, said) and not re.search(same, said):
                return f"you said {'earlier' if by > 0 else 'later'}, and this is {_far(by)}"
        beats = _beats_said(message)
        if raw.get("to") is not None and beats and chat_words.bar_and_beat(_beat(raw["to"]))[1] not in beats:
            return f"you didn't say beat {chat_words.short_beat(chat_words.bar_and_beat(_beat(raw['to']))[1])}"
        spans = [[int(a), int(b)] for a, b in chat_words.SPAN.findall(message)]
        if "by" in raw and edit.get("those") and spans and list(edit["those"]) not in spans:
            return f"you didn't say {_bars(edit['those'])}"
        bar, own = (chat_words.bar_and_beat(max(0.0, at))[0] for at in (edit["from"] + by, edit["from"]))
        if by and beats and bar == own != 1 and FIRST_BAR.search(message):
            return f"you said the first measure, and this is bar {bar}, where {'it begins' if edit['clips'] == 1 else 'they begin'}"
        some = [_cost(edit, project), _stays(project, edit)]
        return ". ".join(why for why in some if why)

    def told(self, edit: Edit) -> Edit:
        if "back" in edit:
            return {"do": "shift_back"}
        out = {"do": "shift", "track": edit["track"], "by": edit["beats"]}
        return out | {k: edit[k] for k in ("clip", "copy") if edit.get(k)} | ({"bars": edit["those"]} if edit.get("those") else {})  # fmt: skip

    def checked(self, raw: Edit, edit: Edit) -> Edit:
        """The clips say for themselves where they are. Only a move of all of them is held against a place in the message."""
        if "back" in edit or edit.get("clip") or edit.get("those") or raw.get("to") is not None:
            return {**edit, "placed": True}
        return {k: v for k, v in edit.items() if k != "bars"}

    def readings(self, message: str, meant: list[tuple[str, list[str]]], project: Project, song: Row) -> list[tuple[str, list[str]]]:  # fmt: skip
        """Three post hoc model adapters. Two clips that are sent to the same place would cover each other, so they go there together
        (`_together`). "The clips" are those of the last edits, and "the first measure" is bar 1 (`_as_meant`). And "try beats 2, 3
        and 4", answered with three moves of the same clips and no names, would end at the last place. So each of them becomes a
        meaning."""
        meant = [
            (says, [_as_meant(message, _together(text), project, song) for text in texts]) for says, texts in meant
        ]
        if len(meant) != 1 or len(meant[0][1]) != 1:
            return meant
        found, said, broken = chat_words.read(meant[0][1][0])
        if said or broken or len(found) < 2 or any(raw.get("do") != "shift" for raw in found):
            return meant
        same = dict[str, list[Edit]]()
        for raw in found:
            same.setdefault(json.dumps({k: v for k, v in raw.items() if k not in ("to", "by")}, sort_keys=True), []).append(raw)  # fmt: skip
        many = {len(some) for some in same.values()}
        if len(many) != 1 or not 2 <= (n := many.pop()) <= chat_words.MOST_READINGS:
            return meant
        out = list[tuple[str, list[str]]]()
        for at in range(n):
            some = [each[at] for each in same.values()]
            out.append((_says(some[0]), ["\n".join(json.dumps(raw) for raw in some)]))
        return out if len({says for says, _texts in out}) == n else meant


# ---- which clips, and where ----------------------------------------------------------------------------------------------


def _beat(place: Any) -> float:
    """[bar, beat] as a beat of the song. A bar alone is its first beat."""
    bar, beat = place if isinstance(place, list) and len(place) == 2 else (place, 1)
    if type(bar) is not int or isinstance(beat, bool) or not isinstance(beat, int | float) or not (bar >= 1 and 1 <= beat < BAR + 1):  # fmt: skip
        raise ProjectError(f"a place is [bar, beat], and the beat goes from 1 to {BAR:g}: {json.dumps(place)}")
    return (bar - 1) * BAR + beat - 1.0


def _number(beat: float) -> str:
    return repr(float(beat)).removesuffix(".0")


def _place(beat: float) -> str:
    bar, its = chat_words.bar_and_beat(beat)
    return f"bar {bar}" if its == 1 else f"bar {bar}, beat {chat_words.short_beat(its)}"


def _far(by: float) -> str:
    size = abs(by)
    many = size / BAR
    if size >= BAR and many.is_integer():
        what = f"{many:g} bar{'s' * (many != 1)}"
    else:
        what = "half a beat" if size == 0.5 else f"{chat_words.short_beat(size)} beat{'s' * (size != 1)}"
    return f"{what} {'later' if by > 0 else 'earlier'}"


def _bars(bars: Sequence[int]) -> str:
    return f"bar {bars[0]}" if bars[0] == bars[1] else f"bars {bars[0]} to {bars[1]}"


def _clips(project: Project, name: str) -> list[Clip]:
    track = next(t for t in project.tracks if t["name"] == name)
    return sorted(track["clips"], key=lambda clip: clip["start"])


def _tracks(raw: Edit, song: Row) -> list[str]:
    """The tracks with clips that an edit is about. A bus is the tracks that play into it."""
    some = raw.get("tracks") or raw["track"]
    some = some if isinstance(some, list) else [some]
    each = [one if isinstance(one, dict) else str(one) for one in some]
    out, kinds = list[str](), {t["name"]: t["kind"] for t in song["tracks"]}
    for one in each:
        for found in chat_words.spread_out({"do": "shift", "tracks" if isinstance(one, dict) else "track": one}, song):
            name = found["track"]
            inside = chat_words.members(song, name) if kinds[name] == "group" else [name]
            some = [n for n in inside if kinds[n] in ("audio", "midi")]
            if not some:
                raise chat_words.Never(f"{name} is a {kinds[name]} track: it has no clips")
            out += some
    return list(dict.fromkeys(out))


def _taken(project: Project, name: str, raw: Edit, song: Row) -> tuple[float, float, int] | None:
    """The beats from the first of the clips that are meant to the end of the last, and how many clips there are. They stand
    side by side, so nothing else is between them. 0 clips: none begins there, and it is a piece of a longer one."""
    clips = _clips(project, name)
    if raw.get("clip"):
        at = _beat(raw["clip"])
        clips = [clip for clip in clips if abs(clip["start"] - at) < NEAR]
    elif raw.get("bars"):
        first, last = raw["bars"]
        if type(first) is not int or type(last) is not int or not 1 <= first <= last <= song["bars"]:
            raise ProjectError(f'"bars" goes from a first to a last bar, up to {song["bars"]}')
        begin, end = (first - 1) * BAR, last * BAR
        there = [clip for clip in clips if begin - NEAR <= clip["start"] < end - NEAR]
        if not there and any(clip["start"] < end and clip["end"] > begin for clip in clips):
            return begin, end, 0
        clips = there
    return (clips[0]["start"], max(clip["end"] for clip in clips), len(clips)) if clips else None


def _edit(name: str, begin: float, until: float, by: float, n: int, project: Project, copy: bool = False,
          clip: Any = None, bars: Any = None, **more: Any) -> Edit:  # fmt: skip
    low, high = min(begin, begin + by), max(until, until + by)
    low = max(0.0, low if not copy else begin + by)
    high = high if not copy else until + by
    span = [int((low + 1e-6) // BAR) + 1, max(1, math.ceil((high - 1e-6) / BAR))]
    out = {"do": "shift", "track": name, "from": begin, "until": until, "beats": by, "clips": n, "bars": span,
           **({"copy": True} if copy else {}), **({"clip": clip} if clip else {}), **({"those": bars} if bars else {}), **more}  # fmt: skip
    if by and (over := _over(out, project)):
        out["over"] = over
    return out


def _over(edit: Edit, project: Project) -> list[float]:
    """Where the clips begin that lose a piece, because this one lands on them."""
    begin, until, by = edit["from"], edit["until"], edit["beats"]
    out = list[float]()
    for clip in _clips(project, edit["track"]):
        moves = begin - 1e-9 <= clip["start"] and clip["end"] <= until + 1e-9 and not edit.get("copy")
        if not moves and clip["start"] < until + by - 1e-6 and clip["end"] > begin + by + 1e-6:
            out.append(clip["start"])
    return out


def _cost(edit: Edit, project: Project) -> str:
    """What isn't heard any more after the move."""
    out = list[str]()
    if edit["from"] + edit["beats"] < -1e-6:
        gone = min(edit["until"], -edit["beats"]) - edit["from"]
        out.append(f"the first {_far(gone).rsplit(' ', 1)[0]} of it would be before the song, and is cut off")
    if some := edit.get("over"):
        many = f" and {len(some) - 1} more" if len(some) > 1 else ""
        out.append(f"it covers a piece of the clip from {_place(some[0])}{many}")
    if edit.get("those") and edit["clips"] and edit["until"] > edit["those"][1] * BAR + NEAR:
        out.append(f"the last clip goes on until {_place(edit['until'])}, and all of it moves")
    return " and ".join(out)


def _stays(project: Project, edit: Edit) -> str:
    """The clips move. A mute or a level that is drawn over time stays where it is."""
    track = next(t for t in project.tracks if t["name"] == edit["track"])
    here = {"on": "mutes", "volume": "level moves", "pan": "pan moves"}
    some = [
        here[what]
        for what, points in (track.get("moves") or {}).items()
        if what in here and any(edit["from"] <= at < edit["until"] for at, _value in points)
    ]
    return f"the {' and '.join(some)} of {edit['track']} stay where they are" if some else ""


# ---- several places ------------------------------------------------------------------------------------------------------


def _together(text: str) -> str:
    """The answer with one move for clips of a track that were sent to the same place one by one. The first of them goes there, and
    the others keep their distance."""
    found, said, _broken = chat_words.read(text)
    out = list[Edit]()
    for raw in found:
        try:
            if raw.get("do") != "shift" or raw.get("to") is None or not raw.get("clip"):
                raise ProjectError("it isn't one of these")
            bar, key = int(_beat(raw["clip"]) // BAR) + 1, {k: v for k, v in raw.items() if k != "clip"}
        except ProjectError:
            out.append(raw)
            continue
        some = [one for one in out if one.get("clip") or one.get("bars")]
        twin = next((one for one in some if {k: v for k, v in one.items() if k not in ("clip", "bars")} == key), None)
        if twin is None:
            out.append(raw)
            continue
        own = twin.pop("clip", None)
        first, last = [int(_beat(own) // BAR) + 1] * 2 if own else twin["bars"]
        twin["bars"] = [min(first, bar), max(last, bar)]
    if len(out) == len(found):
        return text
    return "\n".join([*([said] if said else []), *(json.dumps(raw) for raw in out)])


def _as_meant(message: str, text: str, project: Project, song: Row) -> str:
    """The answer with the clips and the bar that the message means. On December 29, 2026, the model moved every clip of a track for
    "try starting the clips on different beats in the first measure", and on the beats of the bar that they were in."""
    found, said, _broken = chat_words.read(text)
    checked = chat_checks.song_of(song)
    bare = chat_checks.without_names(checked, message, main=False)
    clips = {t["name"] for t in song["tracks"] if t["kind"] in ("audio", "midi", "group")}
    names_one = any(name in clips for _a, _b, some in say_several.Message(checked, message).hits for name in some)
    those = not EVERY.search(bare) and (THE_CLIPS.search(bare) or (THEM.search(bare) and not names_one))
    beats, out = _beats_said(message) if FIRST_BAR.search(message) else set[float](), list[Edit]()
    for raw in found:
        own = raw
        if raw.get("do") == "shift":
            with contextlib.suppress(ProjectError, KeyError, TypeError, ValueError):
                if those:
                    own = _those(own, project, song)
                if beats:
                    own = _in_bar_1(own, beats, project, song)
        out.append(own)
    if out == found:
        return text
    return "\n".join([*([said] if said else []), *(json.dumps(raw) for raw in out)])


def _those(raw: Edit, project: Project, song: Row) -> Edit:
    """A move of all clips of a track as one of those that the last edits put there."""
    names, put = _tracks(raw, song), song.get("put") or {}
    if raw.get("clip") or raw.get("bars") or not all(name in put for name in names):
        return raw
    some = list[int]()
    for name in names:
        first, last = put[name]
        bars = [chat_words.bar_and_beat(clip["start"])[0] for clip in _clips(project, name)]
        there = [bar for bar in bars if first <= bar <= last]
        if not there or len(there) == len(bars):
            return raw
        some += there
    return {**raw, "bars": [min(some), max(some)]}


def _in_bar_1(raw: Edit, beats: set[float], project: Project, song: Row) -> Edit:
    """A move inside the bar that the clips begin in as one to the same beat of bar 1, if they begin near the start of the song."""
    spans = [span for name in _tracks(raw, song) if (span := _taken(project, name, raw, song))]
    first = min(begin for begin, _end, _n in spans)
    own = chat_words.bar_and_beat(first)[0]
    bar, beat = chat_words.bar_and_beat(_beat(raw["to"]) if raw.get("to") is not None else first + raw["by"])
    if not 1 < own <= NEAR_THE_START or bar != own or beat not in beats:
        return raw
    return {**{k: v for k, v in raw.items() if k not in ("to", "by")}, "to": [1, int(beat) if beat.is_integer() else beat]}  # fmt: skip


def _says(raw: Edit) -> str:
    """A name for one of several places."""
    if raw.get("to") is not None:
        try:
            bar, beat = chat_words.bar_and_beat(_beat(raw["to"]))
        except ProjectError:
            return json.dumps(raw["to"])
        return f"start on beat {chat_words.short_beat(beat)} of bar {bar}"
    by = raw.get("by")
    return _far(float(by)) if isinstance(by, int | float) else ""


def _beats_said(message: str) -> set[float]:
    """The beats that a message names: "beats 2, 3 and 4", "different beats in the first measure: 2, 3, 4"."""
    if not (found := PLACES.search(message)):
        return set()
    words = r"\d+(?:\.\d+)?|" + "|".join(WORDS)
    before = re.findall(rf"\b({words})\s*$", message[: found.start()], re.I)
    rest = re.sub(r"\b(?:bars?|measures?)\s+\d+|\b(?:first|second|third|fourth|\d+(?:st|nd|rd|th)?)\s+(?:bars?|measures?)", " ", message[found.end() :], flags=re.I)  # fmt: skip
    return {float(WORDS.get(word.lower(), 0) or word) for word in [*before, *re.findall(rf"\b({words})\b", rest, re.I)]}


# ---- back ----------------------------------------------------------------------------------------------------------------


def last_moved(turns: Sequence[Row]) -> Row | None:
    """The last move that is in the song and wasn't taken back: {"id", "edits"}. `turns`: those that changed something and stand,
    the oldest first."""
    gone = {edit["back"] for turn in turns for edit in turn["edits"] if "back" in edit}
    for turn in reversed(turns):
        its = [e for e in turn["edits"] if e["do"] in MOVES and "back" not in e and not e.get("copy")]
        if its and turn["id"] not in gone:
            return {"id": turn["id"], "edits": its}
    return None


def put_there(turns: Sequence[Row], tracks: Sequence[str]) -> Row:
    """The bars in which the last edits put clips, for each of these tracks: {"Vox": [2, 10]}. `turns`: those that stand, the oldest
    first."""
    out = Row()
    for turn in reversed(turns):
        found = dict[str, list[int]]()
        for edit in turn["edits"]:
            if edit["do"] in ("copy", "move"):
                (a, b), goal = edit["bars"], edit["goal"]
                first, last = goal, goal + b - a
            elif edit["do"] == "repeat":
                first, last = edit["goal"], edit["into"][1]
            elif edit["do"] == "shift" and "from" in edit:
                first = chat_words.bar_and_beat(max(0.0, edit["from"] + edit["beats"]))[0]
                last = math.ceil(round((edit["until"] + edit["beats"]) / BAR, 6))
            else:
                continue
            found[edit["track"]] = [*found.get(edit["track"], []), first, last]
        for name, bars in found.items():
            if name in tracks and name not in out:
                out[name] = [min(bars), max(bars)]
    return out


def _back(project: Project, song: Row) -> list[Edit]:
    """The last move the other way round, for each track that it moved."""
    last = song.get("moved")
    if not last:
        raise chat_words.Never("there is no move to take back")
    out, names = list[Edit](), {t["name"] for t in song["tracks"]}
    for edit in reversed(last["edits"]):
        if edit["track"] not in names:
            raise chat_words.Never(f"the last move was of {edit['track']}, and there is no such track now")
        if edit["do"] == "move":
            (a, b), goal = edit["bars"], edit["goal"]
            begin, until, by = (a - 1) * BAR, b * BAR, float((goal - a) * BAR)
        else:
            begin, until, by = max(edit["from"], -edit["beats"]), edit["until"], edit["beats"]
        there = [c for c in _clips(project, edit["track"]) if begin + by - 1e-4 <= c["start"] and c["end"] <= until + by + 1e-4]  # fmt: skip
        if not there:
            raise chat_words.Never(f"the clips of {edit['track']} are not where the last move put them")
        lost = list[str]()
        if edit.get("over"):
            lost.append(f"the clip from {_place(edit['over'][0])} had lost a piece to that move")
        if edit["do"] == "shift" and edit["from"] + edit["beats"] < -1e-6:
            lost.append("its first beats had been cut off by that move")
        more = {"back": last["id"], **({"lost": f"{' and '.join(lost)}, and only Undo on that message brings it back"} if lost else {})}  # fmt: skip
        out.append(
            _edit(edit["track"], there[0]["start"], max(c["end"] for c in there), -by, len(there), project, **more)
        )
    return out


KIND = Beats()
