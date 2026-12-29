"""Which tracks of a song are heard, and in which bars, as `zpkt daw chat` tells it to its model and to the person.

A track with clips can be silent: it is muted, or the bus that it plays into is. And a bus has no clips, and is heard where
its members are. On December 29, 2026, the first try on a real song edited silent bars and silent buses, and said nothing.

This goes by the project alone: clips, switches, faders and where each track plays into. What a plug-in makes of it nobody
knows before the render, so the last word is the sound's own (`compared`).

`heard` is the same rule as zpkt_words::audible, which the chat in Rust and `zpkt daw hear` go by. Change both together.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Sequence
from typing import Any

import numpy as np

from zpkt.daw import lacks
from zpkt.daw.model import Project, Track
from zpkt.daw.words import BAR

Row = dict[str, Any]
FAINT = 10 ** (-60 / 20)  # a fader or a send this low is as good as shut
SILENT = 10 ** (-80 / 20)  # the loudest sample of a sound that nobody hears
ALIKE = 10 ** (-90 / 20)  # of the difference between two sounds that nobody can tell apart


FEW = 4  # tracks that a sentence names. Of more it gives the count, and their names are behind it


def listed(names: Sequence[str]) -> str:
    return f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else "".join(names)


def some(names: Sequence[str]) -> str:
    """The first of many names, and how many more there are."""
    return listed(names) if len(names) <= FEW else f"{', '.join(names[:3])} and {len(names) - 3} more"


def spans(bars: Collection[int]) -> list[list[int]]:
    """Bars as stretches, first and last."""
    out = list[list[int]]()
    for bar in sorted(bars):
        if out and bar == out[-1][1] + 1:
            out[-1][1] = bar
        else:
            out.append([bar, bar])
    return out


def _clips(track: Track) -> set[int]:
    out = set[int]()
    for clip in track["clips"]:
        if not clip.get("off"):
            first = math.floor(clip["start"] / BAR) + 1
            out |= set(range(first, max(first, math.ceil(clip["end"] / BAR)) + 1))
    return out


def _open(track: Track, bars: int) -> set[int]:
    """The bars in which it is switched on, also where that is drawn."""
    drawn = (track.get("moves") or {}).get("on") or []
    if not drawn:
        return set(range(1, bars + 1)) if track.get("on", True) else set()
    out, now = set[int](), bool(drawn[0][1])
    for bar in range(1, bars + 1):
        begins = now
        for at, on in drawn:
            if at <= (bar - 1) * BAR:
                begins = bool(on)
        if begins or any(on for at, on in drawn if (bar - 1) * BAR < at < bar * BAR):
            out.add(bar)
    return out


def heard(project: Project) -> list[Row]:
    """For each track of the project, in its order: {"bars": those where it is heard, "why": why it never is, or "",
    "empty": has it no clip, and nothing that plays into it one, switched on or not?}."""
    tracks, bars = project.tracks, max(1, math.ceil(project.end_beat() / BAR))
    open_ = {t["id"]: _open(t, bars) for t in tracks}
    shut = {t["id"] for t in tracks if t["volume"] < FAINT and "volume" not in (t.get("moves") or {})}
    returns = project.returns
    feeds = {t["id"]: project.feeders(t) for t in tracks}
    into = {f["id"]: t for t in tracks for f in feeds[t["id"]]}
    made, out = dict[int, set[int]](), dict[int, tuple[set[int], str]]()

    def own(track: Track, seen: frozenset[int] = frozenset()) -> set[int]:
        """The bars in which something comes out of it."""
        me = track["id"]
        if me in made or me in seen:
            return made.get(me, set())
        comes = _clips(track) if track["kind"] in ("audio", "midi") else set[int]()
        for one in feeds[me]:
            comes |= own(one, seen | {me})
        if track["kind"] == "return" and track in returns:
            at = returns.index(track)
            for one in tracks:
                if one["kind"] != "return" and at < len(one["sends"]) and one["sends"][at] >= FAINT:
                    comes |= own(one, seen | {me})
        made[me] = set() if me in shut else comes & open_[me]
        return made[me]

    def onward(track: Track, seen: frozenset[int] = frozenset()) -> tuple[set[int], str]:
        """The bars in which what comes out of it reaches the end by where it plays into, and what stands in its way."""
        me = track["id"]
        if track["kind"] == "main":
            return set(range(1, bars + 1)), ""
        if me in out or me in seen:
            return out.get(me, (set[int](), "it goes nowhere"))
        found, why = set[int](), "it goes nowhere"
        if (to := into.get(me)) is not None:
            found, why = onward(to, seen | {me})
            found = found & open_[to["id"]] if to["id"] not in shut else set()
            if not found and not why:
                why = f"{to['name']} is {'all the way down' if to['id'] in shut else 'muted'}"
        out[me] = found, why
        return out[me]

    def by_returns(track: Track) -> set[int]:
        """The bars in which what it sends to a return reaches the end. A return sends nothing on."""
        found = set[int]()
        for at, back in enumerate(returns):
            if track["kind"] != "return" and at < len(track["sends"]) and track["sends"][at] >= FAINT:
                found |= onward(back)[0] & open_[back["id"]] if back["id"] not in shut else set()
        return found

    full = {t["id"] for t in tracks if t["kind"] in ("audio", "midi") and _clips(t)}
    more = full
    while more:  # and what those play into, on and on
        next_ = {into[one]["id"] for one in more if one in into}
        for track in tracks:
            if track["id"] in more and track["kind"] != "return":
                next_ |= {
                    back["id"]
                    for n, back in enumerate(returns)
                    if n < len(track["sends"]) and track["sends"][n] >= FAINT
                }
        more = next_ - full
        full = full | more

    rows = list[Row]()
    for track in tracks:
        comes, (reach, way) = own(track), onward(track)
        reach = reach | by_returns(track)
        why = ""
        if not comes & reach:
            me = track["id"]
            silent = "it is all the way down" if me in shut else "it is muted" if not open_[me] else ""
            why = silent or ("nothing plays on it" if not comes else way or "nothing of it comes through")
        rows.append({"bars": comes & reach, "why": why, "empty": track["id"] not in full})
    return rows


def at(song: Row, first: int, last: int) -> list[str]:
    """The tracks with clips that are heard in these bars. `song`: zpkt.daw.chat_words.state."""
    return [t["name"] for t in song["tracks"] if t.get("plays") and within(t["heard"], first, last)]


def within(those: Sequence[Sequence[int]], first: int, last: int) -> bool:
    return any(a <= last and first <= b for a, b in those)


def unheard(edits: Sequence[Row], before: Row, after: Row) -> list[tuple[str, str]]:
    """The tracks of edits that nobody will hear there, each with why. One that is heard before or after is none."""
    out = dict[str, str]()
    for edit in edits:
        first, last = edit.get("bars") or (1, after["bars"])
        if "goal" in edit:
            first, last = edit["goal"], edit["goal"] + last - first
        rows = [next((t for t in song["tracks"] if t["name"] == edit["track"]), None) for song in (before, after)]
        if any(row is None or within(row["heard"], first, last) for row in rows):
            out.pop(edit["track"], None)
            continue
        row = rows[1]
        assert row is not None
        where = f"in bar{'' if first == last else 's'} {first}{'' if first == last else f' to {last}'}"
        out[edit["track"]] = row["hush"] or f"nothing plays on it {where}"
    return list(out.items())


def hushed(rows: Sequence[tuple[str, str]], edited: int) -> tuple[str, str]:
    """What `unheard` found, in words, and in one line where that is long. Of many tracks nobody has to hear that the empty
    ones are silent."""
    if edited > FEW:
        rows = [(name, why) for name, why in rows if not why.startswith("nothing plays on it")]
    every = "; ".join(f"{name}: {why}" for name, why in rows) + "." * bool(rows)
    return every, f"{len(rows)} of these tracks: {some([name for name, _why in rows])}." if len(rows) > 2 else ""


GONE = re.compile(rf"(?:(?P<out>{lacks.LEFT_OUT})|{lacks.PLAYED_WITHOUT}): (?P<name>.+): (?P<what>.+?)")


def gone(line: str) -> Row | None:
    """A track that a render had to go without, or a bus that it played without some of its devices: `zpkt daw render --rest`
    says so in a line (zpkt.daw.lacks)."""
    found = GONE.fullmatch(line)
    return {"track": found["name"], "what": found["what"], "heard": not found["out"]} if found else None


def missing(rows: Sequence[Row], before: Sequence[Row], edited: Collection[str]) -> tuple[list[str], str]:
    """What a person has to know of `gone`: a line for each, and one line for all. `before`: what the last sound went
    without. That is named once, and again when one of them is edited."""
    if not rows:
        return [], ""
    out = sorted((row for row in rows if not row["heard"]), key=lambda row: row["track"] not in edited)
    less = [row for row in rows if row["heard"]]
    every = [f"{row['track']}: {row['what']}" for row in out]
    every += [f"{row['track']} plays without its {listed(row['what'].split(', '))}" for row in less]
    names = [row["track"] for row in out]
    count = f"{len(names)} track{'s' * (len(names) != 1)} can't be played yet"
    if list(rows) == list(before) and not {row["track"] for row in rows} & set(edited):
        return every, f"Still left out: {count}" if names else f"{every[0]}, as before" if len(
            less
        ) == 1 else f"Still without some effects of {some([row['track'] for row in less])}"
    if not names:
        return every, every[0] if len(
            less
        ) == 1 else f"{some([row['track'] for row in less])} play without some effects"
    also = f". {some([row['track'] for row in less])} play{'s' * (len(less) == 1)} without some effects" if less else ""
    return every, (
        f"{names[0]} can't be played yet, so it's left out" if len(names) == 1 else f"{count}: {some(names)}"
    ) + also


def compared(old: np.ndarray | None, new: np.ndarray | None) -> str:
    """What the sound itself says of an edit: "silent" before and after, the "same", or ""."""
    if new is None or not new.size:
        return ""
    if max(float(np.abs(one).max()) for one in (old, new) if one is not None and one.size) < SILENT:
        return "silent"
    if old is None or old.shape != new.shape:
        return ""
    return "same" if float(np.abs(old - new).max()) < ALIKE else ""


def short(why: str) -> str:
    """The renderer's own words, in one line for a person."""
    if found := re.search(
        r"zpkt daw cannot play \d+ tracks? of this song yet[^\n]*\n(?P<list>.*?)(?:\nGive each|\Z)", why, re.S
    ):
        names = "; ".join(line.strip() for line in found["list"].splitlines() if line.strip())
        return f"zpkt daw can't play this yet. {names}"
    last = next((line.strip() for line in reversed(why.splitlines()) if line.strip()), "")
    return last[:200] or "the render said nothing"
