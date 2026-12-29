"""Who is heard: "which tracks are audible?" is answered from the song on this machine, with names and bars. No model is asked.

Only tracks with clips count. A bus is no sound of its own, and a track into a muted bus isn't heard (zpkt.daw.chat_ears).
"""

from __future__ import annotations

import re
from typing import Any

from zpkt.daw import chat_ears, chat_words

Row = dict[str, Any]
ASKS = re.compile(r"^\W*(?:(?:and|so|ok(?:ay)?|now|but|hey|please|can you|tell me|show me|list|say|name)\W+)*(?:which|what(?:'s|s)?|how many|who(?:'s)?|list|name)\b", re.I)  # fmt: skip
HEARD = re.compile(
    r"\b(?:audible|unmuted|not muted|play|plays|playing|sound|sounds|sounding|hear|hearing|heard|active|on)\b", re.I
)
MUTED = re.compile(r"\b(?:muted|silent|inaudible|not audible|not playing|off)\b", re.I)
ELSE = frozenset(re.findall(r"\S+", (  # what such a question may say besides
    "and so ok okay now but hey please can you tell me show list say name which what what's whats how many who who's are is am i we do does "
    "of the my all these those tracks track instruments instrument sounds things channels stems elements parts here there right currently "
    "at in on from to through until bar bars moment this song whole entire section part that actually still not")))  # fmt: skip


def wanted(message: str, song: Row) -> str:
    """ "heard", "muted", or "" for another message."""
    text = message.replace("\u2019", "'")
    if not ASKS.search(text):
        return ""
    muted = MUTED.search(text) and not re.search(r"\bnot muted\b", text, re.I)
    rest = (MUTED if muted else HEARD).sub(" ", chat_words.SPAN.sub(" ", text))
    if not (muted or HEARD.search(text)) or any(word not in ELSE and not word.isdigit() for word in re.findall(r"[\w']+", rest.lower())):  # fmt: skip
        return ""
    if (
        not muted
        and re.search(r"\bon\b", text, re.I)
        and not re.search(r"\bon\b\W*(?:$|now|right|here|in\b|at\b)", text, re.I)
    ):
        return ""
    return "muted" if muted else "heard"


def answer(what: str, song: Row, bars: tuple[int, int]) -> tuple[list[str], str]:
    """The tracks, and the answer."""
    first, last = bars
    rows = [t for t in song["tracks"] if t.get("plays")]
    where = "in the song" if bars == (1, song["bars"]) else f"in bar{'' if first == last else 's'} {first}{'' if first == last else f' to {last}'}"  # fmt: skip
    if what == "muted":
        some = [t for t in rows if not chat_ears.within(t["heard"], first, last) and any(a <= last and first <= b for a, b in t["plays"])]  # fmt: skip
        told = [f"{t['name']} ({(t['hush'] or 'muted there').removeprefix('it is ')})" for t in some]
        return [t["name"] for t in some], (
            f"{_count(some)} silent {where}, though there are clips: {_told(told)}."
            if some
            else f"Nothing with clips is silent {where}."
        )
    some = [t for t in rows if chat_ears.within(t["heard"], first, last)]
    told = []
    for track in some:
        its = [(max(a, first), min(b, last)) for a, b in track["heard"] if a <= last and first <= b]
        told.append(track["name"] + ("" if its == [bars] else f" ({', '.join(f'{a} to {b}' if a < b else f'{a}' for a, b in its)})"))  # fmt: skip
    return [
        t["name"] for t in some
    ], f"{_count(some)} heard {where}: {_told(told)}." if some else f"Nothing is heard {where}."


def _count(some: list[Row]) -> str:
    return f"{len(some)} track{' is' if len(some) == 1 else 's are'}"


def _told(names: list[str]) -> str:
    return chat_ears.listed([f"{n} {name}" for n, name in enumerate(names, 1)] if len(names) > 1 else names)
