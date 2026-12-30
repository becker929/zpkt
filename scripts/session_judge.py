"""What has to hold after a message to `zpkt daw chat`, checked by code: the song's state, and its sound, which is measured.

A step of a session (scripts/sessions.py) says it in `must`, a list of rows with one of these in each:

    {"silent": WHO, "bars": [1, 8]}     nobody hears what these tracks have there. Measured: without it, Main is still the same
    {"plays": WHO, "bars": [1, 8]}      each of them is heard there. Measured: with it muted, Main is another. "every": true, in each bar
    {"only": WHO}                       no other track was changed (its clips, switches, levels and devices)
    {"changed": WHO}                    each of these was
    {"no_edit": true}                   nothing was written into the song, not even a line that does nothing
    {"as": [EDIT, ...]}                 the song sounds as with these edits: the same bars, levels, pans and sends. A fader counts in the bars with clips
    {"hears": [1, 8]}                   what the answer plays begins in these bars
    {"solos": WHO}                      these tracks have a key of their own, and each of them has a sound
    {"names": WHO}                      the answer names these tracks. "no_others": true, and no other one
    {"counts": WHO}                     it says how many these are, as a digit or a word
    {"says": PATTERN}                   the answer's words, as a regular expression. Also "says_not"
    {"no_doubts": true}                 it is said without a doubt
    {"any": [[...], [...]]}             one of these lists holds, where more than one answer is right
    {"level": WHO, "by": [-3, -1]}      each fader moved by so much in all bars with its clips, or with "to" it stands there. In dB
    {"untouched": [1, 8]}               in these bars the same tracks are heard as before, at the same levels
    {"offers": {"first": [EDIT, ...], "also": [[EDIT, ...]], "may": [[EDIT, ...]]}}    versions to choose from, and the song unchanged:
                                        "first" is A, each of "also" is among them, "may" can be, and there is no other. With
                                        "any_first": "also" A may be one of those, and with "may" one of either. {} is: nothing to choose from, since only one thing is meant
    {"joins": WHO, "every": 4, "bars": [61, 84]}      one is heard alone, and every 4 bars one more. None of them leaves
    {"at_most": 3, "bars": [1, 8], "always": WHO, "each": WHO}      so many tracks in a bar, these in each, and each of those in some
    {"heard_as": [69, 76], "bars": [1, 8]}      bar for bar the same tracks are heard as there
    {"rotates": WHO}                    each has the level that the next one had, and the last one that of the first

WHO is a list of names, {"but": [names]} for all tracks with clips but these, {"heard": true, "bars": [1, 8]} for those that are
heard there (or not), {"muted": true} for those that are off, by themselves or with their bus, or {"listed": [1, 2]} for the first two
of the list that the chat gave last. "bars" are both included, or "here": what the person heard as they typed. Without them it
is the whole song.

**Why the sound.** The chat reads mutes and buses from the project, and answers by them. A test that read them in the same way
would make the same mistakes. So whether a track is heard is found by taking it away. **A sidechain is no sound.** Without the kick the
bass is no longer ducked, so Main is another one, though the kick may be behind a muted bus. So what listens to a sidechain is
switched off, with the track and without it. **What it can't tell**: whether it is good.
"""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import chat_words, edits
from zpkt.daw.model import Project
from zpkt.daw.words import BAR

Row = dict[str, Any]
Run = Callable[[Sequence[str], Callable[[str], object]], int]
HEARD = 10 ** (-60 / 20)  # a difference with a peak below this is taken for none
AT_ONCE = 8  # songs that one render makes: each takes its room on the disk until it is measured
FADE_S = 0.05  # at the begin of a bar, where a mute that begins there still fades
FILE = re.compile(r"Main \[(?P<what>.*)\]: (?P<file>/.+\.wav)")
RANGE = re.compile(
    r"(?P<name>[^\W\d][^,.;:()\n]*?\s)(?P<a>\d+)\s*(?:-|\u2013|to)\s*(?P<b>\d+)\b(?!\s*(?:db|hz|%))", re.I
)
NUMBERS = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"]
KINDS = ("silent", "plays", "only", "changed", "no_edit", "as", "hears", "solos", "names", "counts", "says", "says_not", "no_doubts", "any", "level", "untouched", "offers",
         "joins", "at_most", "heard_as", "rotates")  # fmt: skip


class Unmeasured(RuntimeError):
    """The sound that a check needs could not be made."""


@dataclass
class After:
    """A message, what came of it, and the song before and after."""

    turn: Row
    before: Project
    now: Project
    run: Run
    listed: Sequence[str] = ()  # the tracks of the list that the chat gave before this message
    here: Sequence[int] = ()  # the bars that the person heard then
    heard: dict[tuple[str, ...], np.ndarray] = field(default_factory=dict)  # Main without these tracks
    renders: int = 0


def with_clips(song: Project) -> list[str]:
    return [t["name"] for t in song.tracks if t["kind"] in ("audio", "midi") and t["clips"]]


def who(those: Any, after: After) -> list[str]:
    song = after.now
    names = [t["name"] for t in song.tracks]
    if isinstance(those, dict):
        if "but" in those:
            return [name for name in with_clips(song) if name not in who(those["but"], after)]
        if "listed" in those:
            return [after.listed[n - 1] for n in those["listed"] if n <= len(after.listed)]
        if "muted" in those:
            return [name for name in with_clips(song) if muted(song, name) == those["muted"]]
        if "heard" not in those:
            raise ValueError(f"which tracks are {those}?")
        some, bars = with_clips(song), span(those, song, after.here)
        without(after, [(), *([name] for name in some)])
        return [name for name in some if any(differs(after, [name], bars)) == those["heard"]]
    if gone := [name for name in those if name not in names]:
        raise ValueError(f"this song has no track {gone[0]!r}")
    return list(those)


def muted(song: Project, name: str) -> bool:
    """Is it off as a whole, by its own switch or by one of the groups that it is in?"""
    by, at = {t["id"]: t for t in song.tracks}, song.track(name)
    while at:
        if not at["on"]:
            return True
        out = str(at["out"])
        at = by.get(int(out.removeprefix("track:")) if out.startswith("track:") else at["group"])
    return False


def span(row: Row, song: Project, here: Sequence[int] = ()) -> tuple[int, int]:
    end = max(1, -int(-song.end_beat() // BAR))
    bars = row.get("bars")
    a, b = (here if bars == "here" else bars) or (1, end)
    return int(a), min(int(b), end)


# ---- the sound ---------------------------------------------------------------------------------------------------------


def unkeyed(song: Project) -> list[str]:
    """The lines that switch off whatever listens to a sidechain."""
    return [
        line
        for t in song.tracks
        for d in t["devices"]
        if d.get("key") and d["on"]
        for line in ([f"{t['name']}/{d['index']}.on@"] if d.get("switch") else [])
        + [f"{t['name']}/{d['index']}.on=false"]
    ]


def without(after: After, groups: Sequence[Sequence[str]]) -> None:
    """Renders Main as it is now without each of these groups of tracks, a few in one run."""
    import soundfile as sf

    variants, keys = dict[tuple[str, ...], str](), unkeyed(after.now)
    for key in {tuple(sorted(group)) for group in groups} - after.heard.keys():
        if any(";" in name for name in key):
            raise Unmeasured("a track has ';' in its name")
        lines = chat_words.tried(after.now, [{"do": "mute", "track": name} for name in key])[1]
        variants[key] = "; ".join([*lines, *keys]) or "as is"
    every, sounds = sorted(set(variants.values())), dict[str, np.ndarray]()
    for some in (every[n : n + AT_ONCE] for n in range(0, len(every), AT_ONCE)):
        said = list[str]()
        with nobodys(after) as folder:
            after.run(["render", str(after.now.dir), "--rest", "--into", folder, *(f"--variant={one}" for one in some)], said.append)  # fmt: skip
            files = {found["what"]: found["file"] for line in said if (found := FILE.fullmatch(line))}
            if set(files) != set(some):
                raise Unmeasured("no sound to measure: " + (said[-1] if said else "the render said nothing")[:200])
            sounds |= {one: sf.read(files[one], dtype="float32", always_2d=True)[0] for one in some}
    after.heard.update((key, sounds[variant]) for key, variant in variants.items())
    after.renders += len(variants)


def nobodys(after: After) -> tempfile.TemporaryDirectory[str]:
    """For a render that is measured and gone: beside the song, since the machine's own disk may have little room."""
    return tempfile.TemporaryDirectory(prefix=".zpkt-judge-", dir=after.now.dir.parent)


def rests(after: After, name: str, bars: tuple[int, int]) -> bool:
    """Does nothing leave this track in these bars? What a return or a later effect still rings with is no fault of it, nor is the
    short fade with which a mute begins, so the first beat doesn't count."""
    import soundfile as sf

    said, found = list[str](), ""
    with nobodys(after) as folder:
        after.run(["render", str(after.now.dir), "--rest", "--into", folder, f"--track={name}"], said.append)
        for line in said:
            if line.startswith((f"{name}: ", f"{name} [")) and line.endswith(".wav"):
                found = line[line.index(": /") + 2 :]
        if not found:
            return False
        sound, rate = sf.read(found, dtype="float32", always_2d=True)
    after.renders += 1
    beat = rate * 60 / after.now.tempo
    part = sound[round(((bars[0] - 1) * BAR + 1) * beat) : round(bars[1] * BAR * beat)]
    return float(np.abs(part).max(initial=0.0)) <= HEARD


def apart(after: After, names: Sequence[str], bars: tuple[int, int]) -> list[float]:
    """For each of these bars: how far is Main from itself without these tracks? The peak of the difference."""
    without(after, [(), names])
    one, other = after.heard[()], after.heard[tuple(sorted(names))]
    long, out = 44100 * 60 / after.now.tempo * BAR, list[float]()
    for bar in range(bars[0], bars[1] + 1):
        x, y = (sound[round((bar - 1) * long + 44100 * FADE_S) : round(bar * long)] for sound in (one, other))
        n = max(len(x), len(y))
        x, y = (np.pad(z, ((0, n - len(z)), (0, 0))) for z in (x, y))
        out.append(float(np.abs(x - y).max(initial=0.0)))
    return out


def differs(after: After, names: Sequence[str], bars: tuple[int, int]) -> list[bool]:
    return [peak > HEARD for peak in apart(after, names, bars)]


def _loud(after: After, names: Sequence[str], bars: tuple[int, int]) -> str:
    """Tracks with the level at which each is heard."""
    return _some([f"{name} ({20 * np.log10(max(1e-6, *apart(after, [name], bars))):.0f} dB)" for name in names])


LEFT = 10 ** (-40 / 20)  # a track rings on after a mute, by its reverb. Below this it is taken for gone


def in_bars(after: After, names: Sequence[str], bars: tuple[int, int]) -> dict[int, list[str]]:
    """Which of these tracks are heard in each of these bars."""
    without(after, [(), *([name] for name in names)])
    each = {name: apart(after, [name], bars) for name in names}
    return {bar: [name for name in names if each[name][n] > LEFT] for n, bar in enumerate(range(bars[0], bars[1] + 1))}


# ---- the song's state --------------------------------------------------------------------------------------------------


def by_bar(track: Row, its: Any, field: str, last: int) -> dict[int, float]:
    """The fader in dB or the side of a track in each bar where it has clips, as an envelope draws it. A bus has them everywhere.

    A fader that goes down "in bars 1 to 8" is down for good, if the track has no other bars."""
    points = (its.get("moves") or {}).get(field) or [[0.0, its.get(field) or 0.0]]
    bars = [bar for a, b in track.get("plays") or [] for bar in range(a, b + 1)] or list(range(1, last + 1))
    middle = np.interp([BAR * (bar - 0.5) for bar in bars], [beat for beat, _at in points], [at for _beat, at in points])  # fmt: skip
    if field == "volume":
        middle = np.where(middle > 1e-5, 20 * np.log10(np.maximum(middle, 1e-5)), -99.0)
    return {bar: round(float(at), 2) for bar, at in zip(bars, middle, strict=True)}


def look(song: Project) -> list[Row]:
    """What a person would call the same song: for each track the bars where it is heard, its sends and effects, and its level and
    side bar by bar."""
    told = chat_words.state(song)
    return [
        {"name": t["name"], "heard": t["heard"], "db": by_bar(t, its, "volume", told["bars"]), "pan": by_bar(t, its, "pan", told["bars"]),
         "sends": t["sends"], "devices": len(its["devices"])}
        for t, its in zip(told["tracks"], song.tracks, strict=True)
    ]  # fmt: skip


def changed(before: Project, now: Project) -> list[str]:
    """The tracks that are not as they were, new ones too."""
    was = {t["name"]: json.dumps(t, sort_keys=True) for t in before.tracks}
    return [t["name"] for t in now.tracks if was.get(t["name"]) != json.dumps(t, sort_keys=True)]


def levels(song: Project) -> dict[str, float]:
    return {t["name"]: -99.0 if t["db"] is None else t["db"] for t in chat_words.state(song)["tracks"]}


def between(rows: Sequence[Row], bars: Sequence[int]) -> list[Row]:
    """What `look` tells, for these bars alone."""
    part = lambda spans: [(max(a, bars[0]), min(b, bars[1])) for a, b in spans if a <= bars[1] and b >= bars[0]]  # noqa: E731
    these = lambda each: {bar: at for bar, at in each.items() if bars[0] <= bar <= bars[1]}  # noqa: E731
    return [{**row, "heard": part(row["heard"]), "db": these(row["db"]), "pan": these(row["pan"])} for row in rows]


def _span(each: dict[int, float]) -> str:
    """The level of these bars in words: -6, or -8 and -6 where it moves."""
    return " and ".join(f"{db:g}" for db in dict.fromkeys((min(each.values()), max(each.values()))))


def _offers(want: Row, after: After) -> str:
    """Are the versions of this message the readings that it can have?"""
    made = after.turn["versions"]
    if not want:
        return "it offers versions, though only one thing is meant" if made else ""
    if changed(after.before, after.now):
        return "it changed the song before anybody chose"
    if not made:
        return "it offers nothing to choose from"
    can = lambda some: look(chat_words.tried(after.before, whole(some, after.before))[0])  # noqa: E731
    first, also, may = can(want["first"]), [can(some) for some in want.get("also", [])], [can(some) for some in want.get("may", [])]  # fmt: skip
    its = [look(edits.apply(after.before, row["lines"])) for row in made]
    out = (
        []
        if its[0] == first or its[0] in {"also": also, "may": [*also, *may]}.get(want.get("any_first", ""), [])
        else ["the likeliest one is not A"]
    )
    out += ["one reading is missing"] if any(one not in its for one in [first, *also]) else []
    out += [f"{made[n]['name']} is no reading of it" for n, one in enumerate(its) if one not in [first, *also, *may]]
    return "; ".join(out)


# ---- the answer --------------------------------------------------------------------------------------------------------


def answer(turn: Row) -> str:
    """All that the card says, in the order of the page."""
    keys = [row["name"] for row in turn.get("solos") or []]
    left = [f"{row['edit']}: {row['why']}" for row in turn["left_out"]]
    return "\n".join(
        [*turn["changed"], turn["said"], turn["failed"], turn.get("silent") or "", *left, ", ".join(keys)]
    ).strip()


def named(text: str, names: Sequence[str]) -> list[str]:
    """The tracks that a text names. "Pad 1-3" names three, and "Pad 2" doesn't name "Pad"."""
    text = RANGE.sub(lambda m: ", ".join(f"{m['name']}{n}" for n in range(int(m["a"]), min(int(m["b"]), int(m["a"]) + 20) + 1)), text)  # fmt: skip
    found = dict[int, str]()
    for name in sorted(names, key=len, reverse=True):
        for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I):
            found[m.start()] = name
            text = text[: m.start()] + "\0" * len(m[0]) + text[m.end() :]
    return list(dict.fromkeys(found[at] for at in sorted(found)))


def counted(text: str, names: Sequence[str]) -> int | None:
    """How many tracks an answer says there are. The numbers of its list, of bars and in names are no count."""
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "\0", text, flags=re.I)
    text = re.sub(r"\bbars? \d+(?:\s*(?:-|\u2013|to)\s*\d+)?", "\0", text, flags=re.I)
    text = re.sub(r"\bno edit\b", "", text, flags=re.I)
    number = rf"\b(\d+|{'|'.join(NUMBERS)}|none|nothing)\b"
    voices = r"(?:tracks?|voices?|of them)\b"
    ways = (rf"{number} {voices}", rf"{number}(?: \w+){{1,2}} {voices}", number)
    found = next((its for way in ways if (its := re.search(way, text, re.I))), None)
    if not found:
        return None
    word = found[1].lower()
    return int(word) if word.isdigit() else NUMBERS.index(word) if word in NUMBERS else 0


def plays_bars(turn: Row) -> list[int]:
    """The first and last bar that the answer plays."""
    its = turn.get("plays") or {}
    if its:
        return [its["from"], its["to"] or its["from"] + 31]
    return list(turn["bars"]) if turn["before"] or turn["after"] or turn["versions"] or turn.get("solos") else []


# ---- the verdict -------------------------------------------------------------------------------------------------------


def _some(names: Sequence[str]) -> str:
    return ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")


def _bars(bars: Sequence[int]) -> str:
    return f"bars {bars[0]} to {bars[1]}"


def _one(must: Row, after: After) -> str:
    turn, now = after.turn, after.now
    kind = next((name for name in KINDS if name in must), "")
    if not kind:
        raise ValueError(f"nothing to check in {must}")
    bars, want = span(must, now, after.here), must[kind]
    if kind == "any":
        tried = ["; ".join(found for one in some if (found := _one(one, after))) for some in want]
        return "" if "" in tried else " / or ".join(tried)
    if kind == "silent":
        names = who(want, after)
        if not any(differs(after, names, bars)):
            return ""
        loud = [name for name in names if any(differs(after, [name], bars))]
        if bars != span({}, now) and loud and all(rests(after, name, bars) for name in loud):
            return ""
        return f"still heard in {_bars(bars)}: {_loud(after, loud, bars) or _some(names)}"
    if kind == "plays":
        names = who(want, after)
        without(after, [(), *([name] for name in names)])
        test = all if must.get("every") else any
        quiet = [name for name in names if not test(differs(after, [name], bars))]
        return f"not heard in {_bars(bars)}: {_loud(after, quiet, bars)}" if quiet else ""
    if kind == "only":
        more = [name for name in changed(after.before, now) if name not in who(want, after)]
        return f"changed too: {_some(more)}" if more else ""
    if kind == "changed":
        same = [name for name in who(want, after) if name not in changed(after.before, now)]
        return f"not changed: {_some(same)}" if same else ""
    if kind == "no_edit":
        wrote = [line for line in now.data.get("edits", []) if line not in after.before.data.get("edits", [])]
        if now.data == after.before.data:
            return ""
        return f"it wrote into the song: {_some(wrote or changed(after.before, now))}"
    if kind == "as":
        right = look(chat_words.tried(after.before, whole(want, after.before))[0])
        off = [one["name"] for one, other in zip(look(now), right, strict=False) if one != other]
        return f"not as it should be: {_some(off)}" if off else ""
    if kind == "hears":
        its = plays_bars(turn)
        if its and want[0] <= its[0] <= want[1]:
            return ""
        return f"it plays {_bars(its)}, not {_bars(want)}" if its else f"nothing plays {_bars(want)}"
    if kind == "solos":
        its_own = {row["name"]: row["file"] for row in turn.get("solos") or []}
        none = [name for name in who(want, after) if not _sounds(its_own.get(name, ""))]
        return f"can't be heard alone: {_some(none)}" if none else ""
    if kind == "offers":
        return _offers(want, after)
    if kind == "level":
        then, its = ({t["name"]: t["db"] for t in look(song)} for song in (after.before, now))
        lo, hi = must.get("by") or must["to"]
        moved = lambda name: [db - ("by" in must) * then[name].get(bar, db) for bar, db in its[name].items()]  # noqa: E731
        off = [name for name in who(want, after) if not all(lo <= by <= hi for by in moved(name))]
        return f"not {'moved by' if 'by' in must else 'at'} {lo:g} to {hi:g} dB: " + _some([f"{n} ({_span(then[n])} to {_span(its[n])})" for n in off]) if off else ""  # fmt: skip
    if kind == "rotates":
        then, its, some = levels(after.before), levels(now), who(want, after)
        off = [f"{name} is at {its[name]:g} dB, not {then[some[(n + 1) % len(some)]]:g}" for n, name in enumerate(some)
               if abs(its[name] - then[some[(n + 1) % len(some)]]) > 0.05]  # fmt: skip
        return "; ".join(off)
    if kind == "untouched":
        off = [one["name"] for one, other in zip(between(look(now), want), between(look(after.before), want), strict=False) if one != other]  # fmt: skip
        return f"{_bars(want)} should stay as they were: {_some(off)}" if off else ""
    if kind == "joins":
        some, every = who(want, after), int(must["every"])
        heard, had = in_bars(after, some, bars), list[str]()
        for bar, there in heard.items():
            many = min(len(some), 1 + (bar - bars[0]) // every)
            if len(there) != many or not set(had) <= set(there):
                return f"bar {bar} should have {many} of them, and those that were there: {_some(there) or 'none'}"
            had = there
        return "" if heard[bars[0]] == [some[0]] else f"it begins with {_some(heard[bars[0]])}, not {some[0]}"
    if kind == "at_most":
        heard = in_bars(after, with_clips(now), bars)
        out = [f"bar {bar} has {len(there)}: {_some(there)}" for bar, there in heard.items() if len(there) > want][:2]
        out += [f"{name} is not in every bar" for name in who(must["always"], after) if not all(name in there for there in heard.values())]  # fmt: skip
        gone = [name for name in who(must["each"], after) if not any(name in there for there in heard.values())]
        return "; ".join([*out, *([f"never heard: {_some(gone)}"] if gone else [])])
    if kind == "heard_as":
        here, there = in_bars(after, with_clips(now), bars), in_bars(after, with_clips(now), (want[0], want[1]))
        off = [f"bar {a} has {_some(here[a]) or 'nothing'}, and bar {b} {_some(there[b]) or 'nothing'}" for a, b in zip(here, there, strict=True) if set(here[a]) != set(there[b])]  # fmt: skip
        return "; ".join(off[:2])
    names = [t["name"] for t in now.tracks]
    if kind == "names":
        said, wanted = named(answer(turn), names), who(want, after)
        less, more = [n for n in wanted if n not in said], [n for n in said if n not in wanted]
        out = [f"the answer leaves out {_some(less)}"] if less else []
        out += [f"it names {_some(more)} too"] if more and must.get("no_others") else []
        return "; ".join(out)
    if kind == "counts":
        n = len(who(want, after))
        return "" if counted(answer(turn), names) == n else f"it doesn't say that there are {n}"
    if kind == "says":
        return "" if re.search(want, answer(turn), re.I) else f"the answer doesn't say /{want}/"
    if kind == "says_not":
        return f"the answer says /{want}/" if re.search(want, answer(turn), re.I) else ""
    doubts = turn["doubts"]
    return f"{len(doubts)} doubts, such as: {doubts[0]['edit']}, {doubts[0]['why']}" if doubts else ""


def _sounds(file: str) -> bool:
    import soundfile as sf

    return bool(file) and Path(file).is_file() and float(np.abs(sf.read(file)[0]).max(initial=0.0)) > HEARD


def whole(edits: Sequence[Row], song: Project) -> list[Row]:
    """Edits as the model writes them, complete."""
    state = {**chat_words.state(song), "sections": {}}
    return [one for raw in edits for one in chat_words.edits_of(raw, state)]


def wrong(musts: Sequence[Row], after: After) -> list[str]:
    """What doesn't hold, in words. An edit that is written and can't be heard for a fault is always wrong."""
    out = [f"no sound: {after.turn['no_sound']}"] if after.turn["no_sound"] else []
    return out + [found for must in musts if (found := _one(must, after))]
