"""Who is heard: "which tracks are audible?" is answered from the song on this machine, with names and bars. No model is asked.

Only tracks with clips count. A bus is no sound of its own, and a track into a muted bus isn't heard (zpkt.daw.chat_ears).
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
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

AGAIN = re.compile(r"\W*(?:(?:and|so|ok(?:ay)?)\W+)*(?:(?:which|what)(?: (?:ones?|are they|tracks?|are those))?|(?:name|list) them)\W*", re.I)  # fmt: skip
HERE = re.compile(r"\b(?:here|there|these bars|this (?:part|section)|(?:that|do|can) i hear)\b", re.I)
IN_BARS = re.compile(r"\bbars?\s+(\d+)\s*(?:-|\u2013|to)\s*(\d+)", re.I)
CLAIMS = re.compile(r"\b(?:heard|audible|plays?|playing|sounds)\b", re.I)
DOUBTS = re.compile(r"\b(?:not|no|nothing|nobody|never|muted|silent|off|if|once|until|would|will|could|can|may|where|when)\b|n't\b", re.I)  # fmt: skip


def wanted(message: str, song: Row, before: Sequence[Row] = ()) -> str:
    """ "heard", "muted", or "" for another message. `before`: the conversation, for "how many are audible?" and then "which ones?"."""
    text = message.replace("\u2019", "'")
    if AGAIN.fullmatch(text):
        return wanted(before[-1]["message"], song, before[:-1]) if before and before[-1].get("here") else ""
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


def answer(what: str, song: Row, bars: tuple[int, int], shut: Collection[str] = ()) -> tuple[list[str], str]:
    """The tracks, and the answer. `shut`: they have clips there, but no sound comes through their gate."""
    first, last = bars
    rows = [t for t in song["tracks"] if t.get("plays")]
    where = "in the song" if bars == (1, song["bars"]) else f"in bar{'' if first == last else 's'} {first}{'' if first == last else f' to {last}'}"  # fmt: skip
    if what == "muted":
        silent = {t["name"]: _silent(t, first, last) for t in rows}
        some = [t for t in rows if silent[t["name"]]]
        told = [f"{t['name']} ({_why(t, silent[t['name']], first, last)})" for t in some]
        return [t["name"] for t in some], (
            f"{_count(some)} silent {where}, though there are clips: {_told(told)}."
            if some
            else f"Nothing with clips is silent {where}."
        )
    some = [t for t in rows if chat_ears.within(t["heard"], first, last) and t["name"] not in shut]
    told = []
    for track in some:
        its = [(max(a, first), min(b, last)) for a, b in track["heard"] if a <= last and first <= b]
        told.append(track["name"] + ("" if its == [bars] else f" ({', '.join(f'{a} to {b}' if a < b else f'{a}' for a, b in its)})"))  # fmt: skip
    said = f"{_count(some)} heard {where}: {_told(told)}." if some else f"Nothing is heard {where}."
    for name in shut:
        said += f" {name} has clips there, but its gate lets nothing through."
    return [t["name"] for t in some], said


def also_asked(message: str, song: Row, bars: tuple[int, int]) -> str:
    """What the song knows, for a message with such a question and something else: "What is audible? How many tracks have a kick?" A
    model named the buses too. It is told only what stands in its list of tracks already."""
    parts = [part for part in re.split(r"(?<=[?!.;])\s+", message.strip()) if part]
    if len(parts) < 2 or not any(wanted(part, song) == "heard" for part in parts):
        return ""
    first, last = bars
    names = chat_ears.at(song, first, last)
    where = "in the song" if bars == (1, song["bars"]) else f"in bars {first} to {last}"
    return f"\n(Heard {where}, without buses and groups, which are no tracks of their own: {', '.join(names) or 'nothing'}.)"


def _bars_in(spans: Iterable[Sequence[int]], first: int, last: int) -> set[int]:
    return {bar for a, b in spans for bar in range(max(a, first), min(b, last) + 1)}


def _silent(track: Row, first: int, last: int) -> set[int]:
    """The bars in which it has clips and nobody hears them."""
    return _bars_in(track["plays"], first, last) - _bars_in(track["heard"], first, last)


def _why(track: Row, silent: set[int], first: int, last: int) -> str:
    if track["hush"]:
        return str(track["hush"]).removeprefix("it is ")
    if silent == _bars_in(track["plays"], first, last) and (first, last) != (1, last):
        return "muted there"
    return f"muted in {', '.join(f'{a} to {b}' if a < b else f'{a}' for a, b in chat_ears.spans(silent))}"


def put_right(said: str, song: Row) -> str:
    """An answer of the model that calls something heard, with what the song knows better behind it. Once it said that a copy is
    heard, on a bus on which nothing plays."""
    wrong = dict[str, str]()
    for part in chat_words.sentences(said):
        if not CLAIMS.search(part) or DOUBTS.search(part):
            continue
        bars = [(int(a), int(b)) for a, b in IN_BARS.findall(part)]
        for track in song["tracks"]:
            if track["kind"] in ("return", "main") or not re.search(rf"(?<!\w){re.escape(track['name'])}(?!\w)", part):
                continue
            if not track["heard"]:
                wrong[track["name"]] = f"{track['name']} isn't heard: {track['hush']}"
            elif len(bars) == 1 and not chat_ears.within(track["heard"], *bars[0]):
                spans = ", ".join(f"{a} to {b}" if a < b else f"{a}" for a, b in track["heard"])
                wrong[track["name"]] = f"{track['name']} is heard in bars {spans} only"
    return f"{said} But {'; '.join(wrong.values())}." if wrong else said


def _count(some: list[Row]) -> str:
    return f"{len(some)} track{' is' if len(some) == 1 else 's are'}"


def _told(names: list[str]) -> str:
    return chat_ears.listed([f"{n} {name}" for n, name in enumerate(names, 1)] if len(names) > 1 else names)
