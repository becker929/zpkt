"""What the model of `zpkt daw chat` sees of the song beside its list of tracks, and what it can look up by itself.

The list of tracks doesn't say which bars the person hears, nor that a track with an odd name plays the kick. So a model that
sees no more has to guess. Here is what it needs for that, in parts. **Each part is off until its name
stands in `daw_chat_tells`** in `rig.toml`, because it leaves this machine:

    here      the bars and the version that the person hears, what plays there, and what the last edit changed there
    sounds    what each track plays, measured from its sound: "kick on every beat" (`zpkt daw parts`). Of a muted one too
    names     what the clips and samples of each track are called
    all       the knobs of all plug-ins, and the notes
    looks     the model may ask for any of it, and for a measurement, before it answers

**What never goes**: the sound itself, a path, a key, another song, or anything outside this song.

`here` stands behind the message and the rest behind the song, so what a host keeps in its cache stays the same between two
messages. A look is a line like an edit, `{"do":"look","at":"track","track":"Bass"}`. In the night of December 28 one host broke the fields
of tool calls in 5 to 11 of 84 answers, and no line was ever broken. `CALL` is the same look as a tool call, to compare them.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import Any

from zpkt.daw import chat_ears, chat_kinds, chat_words, in_rust, planlog
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.render import expand_notes
from zpkt.daw.words import BAR

Row = dict[str, Any]
Run = Callable[[Sequence[str], Callable[[str], object]], int]
TELLS = ("here", "sounds", "names", "all", "looks")
MOST_LOOKS = 4  # rounds of looking things up for one message
LONG = 6000  # letters of what one look finds
PITCHES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")

ABOUT = """THE PERSON HEARS tells you what they mean, and not where to edit. "This", "here" and "that bass" mean what plays in those bars.
An edit is for the whole song, without "bars": "mute vocals and kick" mutes them everywhere, also where the person doesn't listen now. Give "bars"
only when the message names bars or a part of the song, says "here", or goes on from an edit that had bars. Never take them from THE PERSON HEARS otherwise.
A question is about the whole song too: "how many voices are there" counts muted ones as well. Only "now", "here" and "what do I hear" ask for those bars.
Name the tracks in your answer. The person doesn't see this list, and a bus or a group is no track to them.
What a track plays counts more than its name: a track called "Rim" may play the bass. When a name and what is played don't agree, go by what is played, and say so.
Several tracks that play one thing together are layers of it: edit all of them.
A track that is not heard now is listed too, with what is muted. "Unmute the kick" means the tracks that play it, and every bus that is muted on their way.
When something is wanted in bars where it doesn't play, copy the bars where it plays to there, all of its layers.
When the person says that something is gone or wrong, first see whether it plays there, and whether your last edit did it. If it did, take that back.
If it didn't, make no edit and say what plays there and what is off."""
LOOKS = """Before you answer you can look things up in the song. Write only lines like these then, up to 6 at once. You get what they find, and go on from there.
Look only for what you need and don't see here. A message that is clear gets its edits at once.
{"do":"look","at":"track","track":T}  all of a track: level, bus, clips and their sounds' names, effects, what it plays
{"do":"look","at":"sounds","bars":[33,40]}  what each track plays there, measured from its sound
{"do":"look","at":"find","word":"glass"}  tracks, clips, samples and effects with this in their name
{"do":"look","at":"knobs","track":T}  the knobs of its plug-ins, with their values
{"do":"look","at":"notes","track":T,"bars":[33,36]}  the notes that it plays
{"do":"look","at":"measure","ask":"how loud is the bass in bars 33 to 40?"}  loudness, masking and the like
{"do":"look","at":"history"}  what was changed in this conversation, and what of it stands"""
CALL = {  # the same as one tool, for a model that is asked that way
    "type": "function",
    "function": {
        "name": "look", "description": "Looks something up in the song. What each `at` finds stands in the rules.",
        "parameters": {"type": "object", "required": ["at"], "properties": {
            "at": {"type": "string", "enum": ["track", "sounds", "find", "knobs", "notes", "measure", "history"]},
            "track": {"type": "string"}, "word": {"type": "string"}, "ask": {"type": "string"},
            "bars": {"type": "array", "items": {"type": "integer"}}}},
    },
}  # fmt: skip


@dataclass
class Hears:
    """What plays for the person while they write."""

    bars: tuple[int, int]
    version: str = "the song as it is"
    came: list[str] = field(default_factory=list)  # tracks that the last edit brought in there
    went: list[str] = field(default_factory=list)  # and those that it took out
    last: list[str] = field(default_factory=list)  # the last edit, in words


def rules(tells: Collection[str]) -> str:
    """What stands behind the rules, "" with all of it off."""
    out = [ABOUT] if {"here", "sounds"} & set(tells) else []
    return "".join(f"\n\n{text}" for text in [*out, *([LOOKS] if "looks" in tells else [])])


def song(project: Project, state: Row, parts: Sequence[Row], tells: Collection[str]) -> str:
    """What stands behind the song."""
    out = list[str]()
    if "sounds" in tells and parts:
        out += [
            "WHAT THE TRACKS PLAY, measured from their sound:",
            *(plays(part) for part in parts if not part.get("muted")),
        ]
        off = [
            plays(part) for part in parts if part.get("muted") and not part.get("down")
        ]  # an unmute brings these back
        out += ["AND WHAT WOULD PLAY, IF IT WERE ON:", *off] if off else []
    if "names" in tells or "all" in tells:
        out += ["CLIPS AND THEIR SOUNDS:", *(line for t in project.tracks if (line := clips(t)))]
    if "all" in tells:
        out += ["KNOBS:", *(line for t in state["tracks"] if t.get("plugs") for line in knobs(project, t["name"]))]
        out += [
            "NOTES:",
            *(f"{t['name']}: {text}" for t in project.tracks if (text := notes(t, (1, state["bars"]), project))),
        ]
    return "".join(f"\n{line}" for line in out)


def now(hears: Hears | None, state: Row, parts: Sequence[Row], tells: Collection[str]) -> str:
    """What stands behind the message."""
    if "here" not in tells or hears is None:
        return ""
    first, last = hears.bars
    names = chat_ears.at(state, first, last)
    there = [part for part in parts if _in(part, hears.bars)]
    known = {name: part for part in there if not part.get("muted") for name in part["tracks"]}
    told, seen = list[str](), set[str]()
    for name in names:
        if name in seen:
            continue
        part = known.get(name)
        layers = [one for one in part["tracks"] if one in names] if part else [name]
        seen |= set(layers)
        told.append(" + ".join(layers) + (f" ({part['kind']} {part['beat']})" if part else ""))
    out = [
        f"THE PERSON HEARS: bars {first} to {last} of {hears.version}.",
        f"Heard there: {', '.join(told) or 'nothing'}.",
    ]
    if off := [f"{' + '.join(part['muted'])} ({part['kind']} {part['beat']}{_layers(part)}; {_off(part)})" for part in there if part.get("muted") and not part.get("down")]:  # fmt: skip
        out.append(f"Not heard there: {', '.join(off)}.")
    if hears.last:
        did = f"it brought in {chat_ears.listed(hears.came)}" if hears.came else ""
        did += f"{' and ' if did else 'it '}took out {chat_ears.listed(hears.went)}" if hears.went else ""
        out.append(
            f"Your last edit: {'; '.join(hears.last)}. In these bars {did or 'every track that was heard before it is still heard'}."
        )
    return "\n\n" + "\n".join(out)


def look(raw: Row, project: Project, state: Row, parts: Sequence[Row], turns: Sequence[Row], run: Run) -> str:
    """What one look finds."""
    at, name = str(raw.get("at")), str(raw.get("track", ""))
    head = " ".join(str(raw[key]) for key in ("at", "track", "word", "bars", "ask") if raw.get(key))
    return f"{head}:\n{_found(at, name, raw, project, state, parts, turns, run)}"[:LONG]


def _found(
    at: str,
    name: str,
    raw: Row,
    project: Project,
    state: Row,
    parts: Sequence[Row],
    turns: Sequence[Row],
    run: Run,
) -> str:
    bars = _bars(raw.get("bars"), state["bars"])
    if at == "sounds":
        some = [plays(part) for part in parts if _in(part, bars)]
        return "\n".join(some) or "Nothing could be measured there."
    if at == "find":
        return find(str(raw.get("word", "")), project, state)
    if at == "history":
        return history(turns)
    if at == "measure":
        lines = list[str]()
        run(["hear", "--json", "--", str(project.dir), str(raw.get("ask", ""))], lines.append)
        got: Row = next((json.loads(line) for line in reversed(lines) if line.startswith('{"')), {})
        return str(got.get("text") or got.get("failed") or "zpkt can't measure that")
    if at not in ("track", "knobs", "notes"):
        return f"there is no look at {at!r}"
    try:
        track = project.track(name)
    except ProjectError as why:
        return str(why)
    if at == "knobs":
        return "\n".join(knobs(project, name)) or "It has no plug-in with knobs."
    if at == "notes":
        return notes(track, bars, project) or "No notes there."
    row = next(t for t in state["tracks"] if t["name"] == name)
    told = chat_words.told({**state, "tracks": [row, *(t for t in state["tracks"] if t["kind"] in ("return", "main"))]})
    out = [told.splitlines()[-1]] if row["kind"] not in ("return", "main") else []
    out += [f"It was called {track['was']} before"] if "was" in track else []
    out += [f"Plays into it: {', '.join(t['name'] for t in state['tracks'] if t.get('into') == name)}"] if row["kind"] == "group" else []  # fmt: skip
    out += [plays(part) for part in parts if name in part["tracks"]]
    out += [f"Effects: {', '.join(d['name'] + ('' if d.get('on', True) else ' (off)') for d in track['devices'])}"] if track["devices"] else []  # fmt: skip
    return "\n".join([*out, *([clips(track, 24)] if clips(track) else [])])


# ---- the parts of it ---------------------------------------------------------------------------------------------------


def plays(part: Row) -> str:
    """ "Rim + Low 2, layers of one sound: bass in eighths, bars 17 to 24"."""
    spans = ", ".join(f"{a} to {b}" if a < b else f"{a}" for a, b in part["bars"])
    bus = f" into {part['into']}" if part.get("into") else ""
    many = f", layers of one sound{bus}" if len(part["tracks"]) > 1 else ""
    who = " + ".join(part.get("muted") or [])
    off = f". {who if who != ' + '.join(part['tracks']) else 'It'} isn't heard: {_off(part)}" if who else ""
    return f"{' + '.join(part['tracks'])}{many}: {part['kind']} {part['beat']}, bars {spans}{off}"


def _off(part: Row) -> str:
    some = [(part["by"], "muted"), (part.get("down") or [], "turned all the way down, so an unmute is not enough")]
    return " and ".join(
        f"{chat_ears.listed(names)} {'is' if len(names) == 1 else 'are'} {how}" for names, how in some if names
    )


def _layers(part: Row) -> str:
    """With whom a muted layer makes one sound, where the others are heard."""
    others = [name for name in part["tracks"] if name not in part["muted"]]
    return f" with {' + '.join(others)}" if others else ""


def clips(track: Any, most: int = 6) -> str:
    """The names of a track's clips and samples with their bars. Of a file only its own name."""
    held = dict[str, set[int]]()
    for clip in track["clips"]:
        file = re.split(r"[/\\]", str(clip.get("file") or ""))[-1].rsplit(".", 1)[0]
        name = str(clip.get("name") or "").rsplit(".", 1)[0]
        if called := " / ".join(dict.fromkeys(one for one in (name, file) if one)):
            first = math.floor(clip["start"] / BAR) + 1
            held.setdefault(called + " (off)" * bool(clip.get("off")), set()).update(range(first, max(first, math.ceil(clip["end"] / BAR)) + 1))  # fmt: skip
    some = [f'"{name}" {" ".join(f"{a}-{b}" for a, b in chat_ears.spans(bars)[: planlog.SPANS])}' for name, bars in held.items()]  # fmt: skip
    more = f"; and {len(some) - most} more" if len(some) > most else ""
    return f"{track['name']}: {'; '.join(some[:most])}{more}" if some else ""


def knobs(project: Project, track: str) -> list[str]:
    """All knobs of a track's plug-ins. A value that looks like a path is left out."""
    out = list[str]()
    for row in in_rust.knobs(project.dir, track, None):
        some = [f"{k['name']} {k['shows']}" for k in row.get("knobs", []) if not re.search(r"[/\\].*[/\\]", str(k["shows"]))]  # fmt: skip
        out += [f"{row['track']}, {row['key']}: {'; '.join(some)}"] if some else []
    return out


def notes(track: Any, bars: tuple[int, int], project: Project) -> str:
    """The notes that a track plays in these bars: "33:1 C1 0.5" is C1 in bar 33 on beat 1, half a beat long."""
    begin, end = (bars[0] - 1) * BAR, bars[1] * BAR
    out = [
        f"{int((begin + at) // BAR) + 1}:{(begin + at) % BAR + 1:g} {PITCHES[int(pitch) % 12]}{int(pitch) // 12 - 2} {long:.3g}"
        for pitch, at, long, _loud in expand_notes(track["clips"], begin, end)
    ]
    return "; ".join(out)


def find(word: str, project: Project, state: Row) -> str:
    """Everything whose name has these words in it, or most of their letters."""
    wanted = re.sub(r"[\W_]+", "", word.lower())
    if not wanted:
        return "say a word to find"

    def fits(name: str) -> bool:
        return wanted in re.sub(r"[\W_]+", "", name.lower())

    out = list[str]()
    for track, row in zip(project.tracks, state["tracks"], strict=True):
        own = [f"the track {track['name']}"] if fits(track["name"]) else []
        own += [f"it was called {track['was']}"] if fits(track.get("was", "")) else []
        some = {one.strip('"') for one in re.findall(r'"[^"]+"', clips(track, 1000)) if fits(one)}
        some |= {name for name in row.get("plugs") or [] if fits(name)}
        if own or some:
            out.append(f"{track['name']}: {', '.join([*own, *sorted(some)])}")
    return "\n".join(out[:40]) or f"Nothing here is called {word}."


def history(turns: Sequence[Row]) -> str:
    out = list[str]()
    for turn in turns:
        if turn["edits"]:
            back = " (taken back)" if turn["kept"] in ("before", "now") else ""
            edits = [chat_kinds.plain(e) or chat_words.in_plain(e) for e in turn["edits"]]
            out.append(f'"{turn["message"]}": {"; ".join(edits[:20])}{back}')
    return "\n".join(out) or "Nothing was changed yet."


def _in(part: Row, bars: tuple[int, int]) -> bool:
    return chat_ears.within(part["bars"], *bars)


def _bars(told: Any, end: int) -> tuple[int, int]:
    try:
        first, last = int(told[0]), int(told[-1])
    except (TypeError, ValueError, IndexError):
        return 1, end
    return (max(1, first), min(last, end)) if first <= last else (1, end)
