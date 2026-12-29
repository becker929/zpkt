"""Tracks alone, to listen to: "give me every instrument soloed on its own option".

It is no edit, and the song stays as it is. No model is asked, and nothing leaves this machine. Each track of the message that
sounds in the bars that the person hears gets a key of its own, as many as there are. On December 29, 2026, the chat had no such
thing. So a person asked for mutes instead, and ten of them stayed in the song.

What plays is a track as it leaves its own fader, before the bus that it goes into.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_checks, chat_ears, chat_words
from zpkt.daw.say_several import Message

Row = dict[str, Any]
SOLO = re.compile(r"\bsolo(?:s|ed|ing|'?d)?\b", re.I)
A_SOLO = re.compile(  # a part of the song or of a player
    r"\b(?:in|into|during|before|after|until|through|over|for|of|from)\s+(?:the|my|his|her|their|that|this|a)\s+(?:\w+\s+)?solo\b"
    r"|\b(?:a|an)\s+(?:\w+\s+)?solo\b|\bsolo(?:\s+(?:section|part|is|starts|begins|ends|has|needs|sounds)\b|\s*(?:bars?\s*)?\d)", re.I,
)  # fmt: skip
ALONE = re.compile(
    r"\b(?:hear|listen(?:ing)? to|play|give me|show me)\b[^.;!?]*\b(?:alone|by (?:itself|themselves)|on (?:its|their) own|isolated"
    r"|in isolation|separately|(?:one|1) (?:at a time|by (?:one|1)|after (?:another|the other)))\b", re.I,
)  # fmt: skip
CHANGES = re.compile(  # what else would change the song
    r"\d\s*(?:db|%|hz|khz|ms)\b|\b(?:up|down|louder|quieter|softer|pan(?:ned)?|copy|move|cut|fade|boost|add|delete|replace|repeat|eq|compress|drive"
    r"|clip|loop|turn|remove|raise|lower|bring|swap)\b", re.I,
)  # fmt: skip
MUTES = re.compile(r"\b(?:un)?mut(?:e|es|ed|ing)\b", re.I)
IT = re.compile(r"\b(?:it|this|that|these|those|them)\b", re.I)


def wanted(message: str, song: Row) -> bool:
    """Does this message only want to hear tracks alone? "Instead of solo, use mutes" does too: nobody wants these in the song."""
    its = chat_checks.song_of(song)
    bare = chat_checks.without_names(its, message, main=False)
    solo = SOLO.search(bare) and not A_SOLO.search(bare)
    if not (solo or ALONE.search(bare)) or CHANGES.search(bare):
        return False
    return not (MUTES.search(bare) and _named(message, song)[0])


def _named(message: str, song: Row) -> tuple[list[str], set[str]]:
    """The tracks that the message names, and those that it leaves out."""
    said = Message(chat_checks.song_of(song), message)
    rows = {t["name"] for t in song["tracks"] if t["kind"] not in ("return", "main")}
    every = [name for _a, _b, found in said.hits for name in found if name in rows]
    return [name for name in dict.fromkeys(every) if name not in said.unwanted], said.unwanted


def bars_of(message: str, song: Row, most: int) -> tuple[int, int] | None:
    """The bars that the message names."""
    spans = [(int(a), int(b)) for a, b in chat_words.SPAN.findall(message)]
    spans += [span for _name, span in chat_words.places_of(message, song)]
    a, b = next(((a, b) for a, b in spans if 1 <= a <= b <= song["bars"]), (0, 0))
    return (a, min(b, a + most - 1)) if a else None


def tracks_of(
    message: str, song: Row, bars: tuple[int, int], last: Sequence[str]
) -> tuple[list[str], tuple[int, int], str]:
    """The tracks to hear, in the song's order, the bars, and what to say. `last`: the tracks of the message before, for "solo it"."""
    named, but = _named(message, song)
    if not named and IT.search(message) and not re.search(r"\b(?:each|every|all)\b", message, re.I):
        named = list(last)
    rows = {t["name"]: t for t in song["tracks"]}
    if not named:
        return [name for name in dict.fromkeys(chat_ears.at(song, *bars)) if name not in but], bars, ""
    some = [name for name in rows if name in named]
    here = [name for name in some if chat_ears.within(rows[name]["heard"], *bars)]
    away = [name for name in some if name not in here]
    if here or not any(rows[name]["heard"] for name in away):
        why = "; ".join(f"{name}: {rows[name]['hush'] or f'it plays in {_spans(rows[name])}'}" for name in away)
        return here, bars, f"Not here. {why}." if why else ""
    first, end = max((span for name in away for span in rows[name]["heard"]), key=lambda span: span[1] - span[0])
    place = first, min(end, first + bars[1] - bars[0])
    there = [name for name in away if chat_ears.within(rows[name]["heard"], *place)]
    verb = "doesn't" if len(some) == 1 else "don't"
    return (
        there,
        place,
        f"{chat_ears.some(some)} {verb} sound in the bars that you hear, so this plays from bar {first}.",
    )


def _spans(track: Row) -> str:
    return "bars " + chat_ears.some([f"{a} to {b}" if a < b else f"{a}" for a, b in track["heard"]])
