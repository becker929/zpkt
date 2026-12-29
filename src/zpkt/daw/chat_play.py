"""Playing, and nothing else: "play from bar 1", "loop 9 to 16", "give me a player from the drop".

It is no edit. No model is asked, nothing leaves this machine, and the song stays as it is. On December 29, 2026, the chat had
no such thing. So a person asked for an edit that does nothing, only to be taken to bar 1, and a line for it stayed in the song.

A message is taken for this only if every word of it is about playing or a place. "Loop bars 1 to 8 four times" is an edit.
"""

from __future__ import annotations

import re
from typing import Any

from zpkt.daw import chat_checks, chat_words

Row = dict[str, Any]
LONG = 32  # bars that play from a place, where the message gives no end (the page's wide part)
MOST = 64  # bars that go round at most: a phone has to hold them
START = re.compile(
    r"\b(?:play(?:back|er)?|hear|listen|loop|jump|skip|go(?: back)? to|take me|start(?: playing| the song| it)?(?: again)? (?:at|from|in)|focus)\b", re.I,
)  # fmt: skip
PLACE = re.compile(
    r"\b(?:bars?\s*)?(?P<a>\d+)(?:\s*(?:-|\u2013|to|through|until|and)\s*(?:bars?\s*)?(?P<b>\d+))?(?!\w|%|\.\d)"
    r"|\bfirst\s+(?P<many>\d+|two|three|four|five|six|seven|eight|sixteen)?\s*bars?\b|\bthe\s+(?:very\s+)?(?P<top>beginning|start|top)\b", re.I,
)  # fmt: skip
MANY = {**chat_checks.COUNT, "sixteen": 16}
ELSE = frozenset(  # what such a message may say besides
    re.findall(
        r"\S+",
        "please can could would you we i id i'd want would like need to let let's lets me us just only now ok okay so then and again back "
        "once more a an the this that it its there here for from at in on of with over around round bar bars until end song whole entire "
        "full track everything all mix part section loop looped looping playing playback play player hear listen go give show start "
        "starting focus jump skip take",
    )
)


def wanted(message: str, song: Row) -> tuple[int, int | None] | None:
    """The first bar and the last one to play. No last one: it plays on from there. None: the message wants something else."""
    text = message.replace("\u2019", "'")
    if not START.search(text):
        return None
    places = chat_words.places_of(message, song)
    rest, found = PLACE.sub(" ", text), list(PLACE.finditer(text))
    if len(places) == 1 and not found:  # "play the drop"
        rest = re.sub(
            rf"\b(?:{'|'.join(map(re.escape, places[0][0].split()))})\b", " ", chat_checks.SECTION.sub(" ", rest)
        )
    if any(word not in ELSE for word in re.findall(r"[\w']+", rest.lower())) or len(found) > 1:
        return None
    if places and not found:
        first, last = places[0][1]
        return first, None if re.search(r"\bfrom\b", text, re.I) else last
    if not found:
        whole = re.search(r"\b(?:song|everything|mix|track|all)\b", text, re.I) and re.search(r"\bplay|\bhear|\blisten", text, re.I)  # fmt: skip
        return (1, None) if whole else None
    one = found[0]
    if one["top"]:
        return 1, None
    if one["a"] is None:
        many = (one["many"] or "1").lower()
        return 1, MANY.get(many) or int(many)
    first, last = int(one["a"]), int(one["b"] or 0)
    if not last and re.search(r"\bloop|\bfocus|\bonly\b|\bjust\b", text, re.I):
        last = first
    return first, last or None
