"""Counting in a list. "The third is the one to keep, mute the first two": which tracks that means, said by code and not by the model.

The chat gives a list: tracks alone, numbered on their keys, or an answer that names some. A person then counts in it. On
December 29, 2026, the model counted, took another list, and kept the wrong synth. So the words that count become names before
anything else reads the message. "This" is the track whose key plays, where one is heard alone.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_ears

Row = dict[str, Any]
NTH = {word: n for n, words in enumerate(
    ("first 1st", "second 2nd", "third 3rd", "fourth 4th", "fifth 5th", "sixth 6th", "seventh 7th", "eighth 8th", "ninth 9th", "tenth 10th",
     "eleventh 11th", "twelfth 12th"), 1) for word in words.split()}  # fmt: skip
COUNT = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
_NTH = rf"(?:{'|'.join(NTH)}|last|final)"
_SO_MANY = rf"(?:\s+(?P<many>[2-8]|{'|'.join(COUNT)})\b)?"
# What stands behind such a word where it means a track. "The second drop" and "the last change" mean something else.
GOES_ON = (
    r"(?=\s*(?:$|[.,;:!?)&]|-\s)|\s+(?:is|isn't|was|are|aren't|were|should|shouldn't|must|can|needs?|sounds?|has|have|plays?|to|and|or|in|at|by|up|down|out"
    r"|off|on|back|too|instead|but|from|louder|quieter|again|with|then|for|only|alone|as|so|because|contains?|goes)\b)"
)
_LIST = r"(?:\s+(?:in|of|from|on)\s+(?:your|the|that|my)\s+(?:(?:earlier|last|first|previous)\s+)?(?:sequence|list|order|solos?|options?|row|keys)\b)?"
_ONE = r"(?:\s+(?:ones?|tracks?|sounds?|solos?|options?|keys?|layers?))?"
COUNTED = re.compile(
    rf"\b(?:the|your|that|my)\s+(?P<nths>{_NTH}(?:(?:\s*,\s*|\s+)(?:(?:and|or)\s+)?(?:the\s+)?{_NTH})*){_SO_MANY}{_ONE}{_LIST}{GOES_ON}"
    rf"|(?:\b(?:number|option|key|solo)\s*|#)(?P<n>\d{{1,2}})\b{_LIST}{GOES_ON}", re.I,
)  # fmt: skip
THIS = re.compile(rf"\b(?:this|that|it)(?:\s+(?:one|track|sound|solo|key))?{GOES_ON}", re.I)
TAKES_BACK = re.compile(r"\b(?:undo|take (?:it |that )?back|revert|versions?|bars?|time)\b", re.I)


def given(turns: Sequence[Row], names: Sequence[str]) -> list[str]:
    """The tracks of the list that was given last, in its order. []: there is none, or versions came after it."""
    for turn in reversed(turns):
        if turn["versions"]:
            return []
        if turn.get("listed"):
            return list(turn["listed"])
        if not turn["edits"] and len(some := mentioned(turn["said"], names)) > 1:
            return some
    return list(dict.fromkeys(edit["track"] for edit in turns[-1]["edits"])) if turns else []


def mentioned(text: str, names: Sequence[str]) -> list[str]:
    """The tracks that a text names, in its order. "Pad" isn't named by "Pad 2"."""
    found, rest = dict[int, str](), text
    for name in sorted(names, key=len, reverse=True):
        for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", rest, re.I):
            found[m.start()] = name
            rest = rest[: m.start()] + "\0" * len(m[0]) + rest[m.end() :]
    return list(dict.fromkeys(found[at] for at in sorted(found)))


def numbered(names: Sequence[str]) -> str:
    return chat_ears.listed([f"{n} {name}" for n, name in enumerate(names, 1)])


class NotThere(Exception):
    """The list is shorter than that."""


def in_names(message: str, listed: Sequence[str], alone: str, names: Sequence[str]) -> str:
    """The message with names in place of words that count in the list. `alone`: the track that is heard alone now."""
    named = [m.span() for name in names for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", message, re.I)]

    def free(m: re.Match[str]) -> bool:
        return not any(a < m.end() and m.start() < b for a, b in named)

    def one(m: re.Match[str]) -> str:
        if not free(m):
            return m[0]
        if m["n"]:
            places = [int(m["n"])]
        else:
            words = re.findall(_NTH, m["nths"], re.I)
            places = [NTH.get(word.lower(), len(listed)) for word in words]
            if m["many"]:
                many = COUNT.get(m["many"].lower()) or int(m["many"])
                first = places[-1] if words[-1].lower() in NTH else len(listed) - many + 1
                places = [*places[:-1], *range(first, first + many)]
        if any(not 1 <= place <= len(listed) for place in places):
            raise NotThere(f"That list has {len(listed)}: {numbered(listed)}")
        return chat_ears.listed(list(dict.fromkeys(listed[place - 1] for place in places)))

    if len(listed) > 1 and not TAKES_BACK.search(message):
        message = COUNTED.sub(one, message)
    if alone and (it := THIS.search(message)) and not mentioned(message[: it.start()], names):
        message = message[: it.start()] + alone + message[it.end() :]
    return message
