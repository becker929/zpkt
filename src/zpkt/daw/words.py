"""What a sentence about a song says for certain: its tracks, its numbers and its bars. Plain code, no model.

`zpkt daw say` (zpkt.daw.say) hands a sentence to a small model, which says what kind of edit is meant. The model may
guess. So everything that can be read off the words is read here, before it and without it:

    read(project, "Drop the hats three dB in the last 8 bars")
      .text     "Drop the Hats 2 3 dB in bars 89 to 96"     the project's own names, digits, bars counted out
      .tracks   ["Hats 2"]
      .numbers  [3 dB, a step, down]
      .places   [(89, 96)]

What cannot be read for certain is asked (`Unclear`), never guessed: a name that fits two tracks, "in the break".
Bars are counted from 1 with both ends included, as on the app's pages.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from zpkt.daw.model import Project, ProjectError, Track

BAR = 4.0  # beats


class Unclear(ProjectError):
    """The sentence leaves something open. Says what, so that the next try can say it."""


@dataclass
class Number:
    """A number of the sentence. `step`: "3 dB louder" (True) or "to -3 dB" (False); None: the words do not say.
    `way`: -1 for "lower", "left" or a minus sign, 1 for the other way, 0 when nothing says it. `near` and `about`:
    the words and the tracks around it, up to the next number."""

    value: float  # without its sign
    unit: str  # "db", "hz", "%", "bpm", "bars", "x" or ""
    way: int
    step: bool | None
    signed: bool
    near: set[str] = field(default_factory=set)
    about: set[str] = field(default_factory=set)


@dataclass
class Said:
    asked: str  # as it was typed
    text: str  # with the project's names, digits and counted bars; of "hats and clap" only the first
    tracks: list[str]  # the tracks it names, in its order; "Main" for the whole song
    alike: dict[str, list[str]]  # "hats and clap": what is said of the first goes for the others
    returns: list[str]
    numbers: list[Number]
    places: list[tuple[int, int]]  # bars, both included
    goal: int | None = None  # "... to bar 33"
    bars: int = 0  # the song's length
    words: set[str] = field(default_factory=set)  # its other words, in small letters


# ---- names -----------------------------------------------------------------------------------------------------------

TOKEN = re.compile(r"[a-z]+|\d+", re.I)
# Words an order is made of. A track is not named by one of these alone ("Left pad" is, "left" is not).
PLAIN = {"chop"} | frozenset(
    [
        "a",
        "an",
        "and",
        "at",
        "the",
        "to",
        "in",
        "on",
        "of",
        "by",
        "is",
        "it",
        "its",
        "up",
        "down",
        "left",
        "right",
        "low",
        "high",
        "lower",
        "cut",
        "drop",
        "raise",
        "turn",
        "put",
        "set",
        "move",
        "copy",
        "pan",
        "send",
        "mute",
        "unmute",
        "solo",
        "add",
        "remove",
        "bar",
        "bars",
        "beat",
        "beats",
        "db",
        "hz",
        "with",
        "from",
        "for",
        "main",
        "mix",
        "master",
        "level",
        "volume",
        "track",
        "tracks",
        "bus",
        "group",
        "song",
        "out",
        "off",
        "more",
        "less",
        "bit",
        "fade",
        "boost",
        "pull",
        "push",
        "make",
        "back",
        "all",
        "new",
        "one",
        "two",
        "three",
        "four",
        "over",
        "into",
        "for",
        "this",
        "that",
        "them",
        "then",
        "audio",
        "midi",
        "return",
        "pass",
        "shelf",
        "bell",
        "filter",
        "eq",
        "gain",
    ]
)
DOING = re.compile(
    r"\b(?:ride|chop|pluck|sweep|stab|lead|loop)\s+(?:it|the|a|an|that|this|my)\b", re.I
)  # orders, not names
WHOLE = re.compile(
    r"\b(?:the\s+)?(?:master|main|whole (?:song|mix|track))(?:\s+(?:bus|out|track))?\b|(?<!in )\bthe (?:song|mix)\b",
    re.I,
)
NOT_SOUND = re.compile(
    r"\b(?:tempo|bpm|beats per minute|key|long|longer|shorter|length|minutes|minor|major|title|export)\b", re.I
)


def _root(word: str) -> str:
    word = word.lower()
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _parts(name: str) -> list[str]:
    """A name in small pieces: "HiHats_2" as hi, hat, 2."""
    split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    return [_root(piece) for piece in TOKEN.findall(split)]


def _find(text: str, names: Sequence[str]) -> list[tuple[int, int, list[str]]]:
    """Where the text names one of these: (from, until, the names that fit). A name said in full comes before one that
    is said in part, and a longer one before a shorter."""
    spots = [(m.start(), m.end(), _root(m[0])) for m in TOKEN.finditer(text)]
    pieces = {name: _parts(name) for name in names}
    out, i = [], 0
    while i < len(spots):
        best: tuple[int, list[str]] = (0, [])
        for long in range(len(spots) - i, 0, -1):
            run = [piece for _a, _b, piece in spots[i : i + long]]
            joined = "".join(run)
            full = [n for n, held in pieces.items() if held and (held == run or "".join(held) == joined)]
            if long == 1 and run[0] in PLAIN:
                full = []
            if full:
                same = [n for n in full if n.lower() == text[spots[i][0] : spots[i + long - 1][1]].lower()]
                best = (long, same or full)
                break
            told = [piece for piece in run if piece not in PLAIN and not piece.isdigit() and len(piece) > 1]
            if told and run[0] in told and (run[-1] in told or run[-1].isdigit()):
                part = [n for n, held in pieces.items() if any(held[k : k + long] == run for k in range(len(held)))]
                if part:
                    best = (long, part)
                    break
        long, found = best
        order = DOING.match(text, spots[i][0])
        if found and order and long == 1 and not re.search(r"\b(?:the|my|that|this)\s+$", text[: spots[i][0]], re.I):
            found = []
        if found:
            out.append((spots[i][0], spots[i + long - 1][1], found))
        i += max(long, 1)
    return out


def _one(text: str, found: tuple[int, int, list[str]], tracks: Sequence[Track]) -> str:
    names = found[2]
    if len(names) > 1:
        raise Unclear(f"{text[found[0] : found[1]]!r} fits {len(names)} tracks: {', '.join(names)}. Say which one")
    if sum(t["name"] == names[0] for t in tracks) > 1:
        raise Unclear(
            f"two tracks are called {names[0]!r}, and an edit names its track: give one another name in the set"
        )
    return names[0]


MARK = 0xE000  # a letter of nobody's: the first name found is written as this one, the second as the next
A = "[\ue000-\uf8ff]"
LIST = re.compile(rf"({A})((?:\s*,\s*(?:the\s+)?{A})*\s*,?\s*(?:and|&|\+)\s+(?:the\s+)?{A})", re.I)


def _words(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[a-z']+", text, re.I)}


# ---- numbers ---------------------------------------------------------------------------------------------------------

COUNT = {
    word: n
    for n, word in enumerate(["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"], 1)
} | {"sixteen": 16, "a couple of": 2, "a couple": 2, "half a": 0.5, "a": 1, "another": 1}  # fmt: skip
UNIT = r"dbs?|decibels?|k?hz|hertz|k|%|percent|bpm|bars?|beats?|semitones?|st|ms|x"
SPELLED = re.compile(
    rf"\b({'|'.join(sorted(COUNT, key=len, reverse=True))})(\s+and a half)?(?=\s+(?:more\s+|extra\s+)?(?:{UNIT})\b)",
    re.I,
)
NUMBER = re.compile(
    rf"(?<![\w.])(?P<sign>[+\-\u2212])?\s?(?P<value>\d+(?:\.\d+)?|\.\d+)\s*(?P<unit>{UNIT})?(?![\w%])", re.I
)
DOWN = "lower|down|drop|quieter|softer|less|reduce|decrease|pull|cut|dip|attenuate|tuck|slower|slow|under|below|off"
UP = "raise|up|boost|louder|bump|push|lift|increase|hotter|higher|faster|speed|above|forward"
WAYS = re.compile(rf"\b(?:(?P<down>(?:{DOWN})(?:s|ed|ing)?|left)|(?P<up>(?:{UP})(?:s|ed|ing)?|right))\b", re.I)
WEAK = re.compile(r"\b(?:give|another|extra|add|more)\b", re.I)  # up, when nothing else says a way
AWAY = re.compile(r"\b(?:take|taking|knock|shave|chop|trim|lose)\b.*\b(?:off|away|out|from)\b", re.I)
WISHED = re.compile(r"\b(?:than|too)\b", re.I)  # "2 dB louder than I wanted", "2 dB too quiet"
GOAL = re.compile(r"(?:\b(?:to|at|from|to about|to around|at about|at around|is|be)|=)\s*$", re.I)
MORE = re.compile(r"\s*(?:louder|quieter|softer|hotter|higher|lower|more|less|up|down|off)\b", re.I)  # right behind it
FAR = re.compile(r"\b(?:by|another|extra)\s*(?:about\s+|around\s+)?$", re.I)
PUT = re.compile(r"\b(?:set|put|make|volume|level|fader|gain)\b", re.I)
SPLIT = re.compile(r"[,;]|\.(?!\d)|\band\b|\bthen\b|\bbut\b|\bwhile\b", re.I)


def _unit(text: str | None) -> tuple[str, float]:
    unit = (text or "").lower()
    if unit in ("k", "khz"):
        return "hz", 1000.0
    kinds = {
        "decibel": "db",
        "decibels": "db",
        "dbs": "db",
        "hertz": "hz",
        "percent": "%",
        "bar": "bars",
        "beat": "beats",
    }
    return kinds.get(unit, unit), 1.0


def _way(text: str, begin: int, end: int) -> int:
    """Which way the words around a number point: those right behind it first ("3 dB quieter"), else the nearest one
    in front of it, which may stand a clause earlier ("drop the hats and the clap 3 dB")."""
    behind = SPLIT.split(text[end:], maxsplit=1)[0]
    if WISHED.search(behind):
        return 0
    hit = WAYS.search(behind) or next(reversed(list(WAYS.finditer(text[:begin]))), None)
    if hit:
        return -1 if hit["down"] else 1
    around = SPLIT.split(text[:begin])[-1] + text[begin:end] + behind
    if AWAY.search(around):
        return -1
    return 1 if WEAK.search(around) and "less" not in around.lower() else 0


def _numbers(text: str, held: Sequence[str]) -> list[Number]:
    out, since = [], 0
    for m in NUMBER.finditer(text):
        unit, times = _unit(m["unit"])
        front, way = text[: m.start()], _way(text, m.start(), m.end())
        clause = SPLIT.split(front)[-1]
        step: bool | None
        if WISHED.search(SPLIT.split(text[m.end() :], maxsplit=1)[0]):
            step = None
        elif MORE.match(text[m.end() :]) and not re.search(r"\b(?:from|to)\s*$", front, re.I):
            step = True  # "it should be 2 dB louder"
        elif GOAL.search(front) or re.match(r"\s*send\b", text[m.end() :], re.I):  # "a -18 dB send"
            step = False
        elif FAR.search(front):
            step = True
        elif m["sign"] == "-":  # "set the hats volume -6 dB" is a level. "hats -6 dB" can be both
            step = False if PUT.search(clause) and not WAYS.search(clause) else None
        else:
            step = True if way or m["sign"] else None
        if m["sign"]:
            sign = 1 if m["sign"] == "+" else -1
            way = 0 if step and way == -sign else sign  # "3 dB louder" said with a minus: nobody knows which way
        behind = SPLIT.split(text[m.end() :], maxsplit=1)[0]
        around = text[since : m.start()] + " " + behind
        about = {held[ord(c) - MARK] for c in around if 0 <= ord(c) - MARK < len(held)}
        out.append(Number(float(m["value"]) * times, unit, way, step, bool(m["sign"]), _words(around), about))
        since = m.end() + (len(behind) if any(ord(c) >= MARK for c in behind) else 0)
    return out


# ---- places ----------------------------------------------------------------------------------------------------------

TO = r"\s*(?:to|-|\u2013|until|till|through|thru|and)\s*"
PARTS = "break|breakdown|drop|build|buildup|build-up|intro|outro|verse|chorus|hook|bridge|end|beginning|start"
PART = re.compile(
    rf"\b(?:in|at|during|before|after|over|through|for|into|until|from)\s+the\s+(?:\w+\s+)?(?:{PARTS})\b", re.I
)


def _places(text: str, bars: int) -> tuple[str, list[tuple[int, int]], int | None]:
    """The text with each place written as "bars 17 to 24", the places, and the bar something is moved to."""
    places: list[tuple[int, int]] = []
    lone: dict[tuple[int, int], int] = {}  # places that only one bar was named for

    def put(first: float, last: float, one: bool = False) -> str:
        if first > bars:
            raise Unclear(f"bar {first:g} is after the song's end: it has {bars} bars")
        if not 1 <= first <= last:
            raise Unclear(f"bars {first:g} to {last:g} are no stretch of the song")
        places.append((int(first), int(min(last, bars))))
        if one:
            lone[places[-1]] = int(first)
        return f"bars {places[-1][0]} to {places[-1][1]}"

    goal: list[int] = []

    def aim(m: re.Match[str]) -> str:
        goal.append(int(m[1]))
        return f"to bar {m[1]}"

    def open_end(m: re.Match[str]) -> str:
        """ "Remove the hats from bar 12": that bar, or all of the rest? Taken for the rest it could cut half a song."""
        raise Unclear(f"from bar {m[1]} until where? Say 'from bar {m[1]} on', or the bars, as in: bars 33 to 48")

    rules = (
        (
            r"\b(?:the\s+)?last\s+(?:(\d+)\s+)?bars?\s+before\s+bar\s+(\d+)\b",
            lambda m: put(int(m[2]) - int(m[1] or 1), int(m[2]) - 1),
        ),
        (r"\b(?:the\s+)?first\s+(\d+)\s+bars\b", lambda m: put(1, int(m[1]))),
        (r"\b(?:the\s+)?last\s+(\d+)\s+bars\b", lambda m: put(max(1, bars - int(m[1]) + 1), bars)),
        (r"\b(?:the\s+)?(first|last)\s+bar\b", lambda m: put(1, 1) if m[1].lower() == "first" else put(bars, bars)),
        (rf"\bbars?\s+(\d+){TO}(?:bar\s+)?(\d+)\b", lambda m: put(int(m[1]), int(m[2]))),
        (
            r"\bfrom bar\s+(\d+)\s+(?:and\s+)?(?:on|onwards?|(?:to|until|till) the (?:very )?end)\b",
            lambda m: "in " + put(int(m[1]), bars, True),
        ),
        (r"\bfrom bar\s+(\d+)\b", open_end),
        (r"\bafter bar\s+(\d+)\b", lambda m: "in " + put(int(m[1]) + 1, bars)),
        (r"\b(?:until|till|up to|before) bar\s+(\d+)\b", lambda m: "in " + put(1, int(m[1]) - 1)),
    )
    done = "\0"  # a place that was written already is not read again
    for pattern, write in rules:
        text = re.sub(pattern, lambda m, write=write: done + write(m).replace("bar", done), text, flags=re.I)  # type: ignore[misc]
    onto = r"(?:to|at)" if re.search(r"\b(?:move|copy|repeat|duplicate|paste|shift)\b", text, re.I) else "to"
    text = re.sub(rf"\b{onto} bar\s+(\d+)\b", lambda m: aim(m).replace("bar", done), text, flags=re.I)
    text = re.sub(r"\bbar\s+(\d+)\b", lambda m: put(int(m[1]), int(m[1]), True).replace("bar", done), text, flags=re.I)
    text = text.replace(done + "in ", "in ").replace(done + done, "bar").replace(done, "bar")
    if len(places) == 2 and not goal and len(alone := [p for p in places if p in lone]) == 1:
        # "the same hats again at bar 33 as in bars 17 to 24"
        text = re.sub(rf"\b(?:in )?bars {alone[0][0]} to {alone[0][1]}\b", f"at bar {lone[alone[0]]}", text).replace(
            "at at ", "at "
        )
        places.remove(alone[0])
        goal.append(lone[alone[0]])
    return text, places, goal[0] if goal else None


# ---- the sentence ----------------------------------------------------------------------------------------------------


def read(project: Project, asked: str) -> Said:
    """What the sentence says, or `Unclear`."""
    text = " ".join(asked.replace("\u2212", "-").split())
    if not text:
        raise Unclear("say what to change, for example: lower the hats by 3 dB")
    bars = max(1, int(-(-project.end_beat() // BAR)))
    text = SPELLED.sub(lambda m: f"{COUNT[m[1].lower()] + (0.5 if m[2] else 0):g}", text)
    text = re.sub(r"\bminus\s+(?=\d)", "-", text, flags=re.I)
    text = re.sub(rf"(\d+)(\s+(?:{UNIT}))\s+and a half\b", r"\1.5\2", text, flags=re.I)
    text = re.sub(r"\bbeats (?:per|a) minute\b", "BPM", text, flags=re.I)
    places_text, places, goal = _places(text, bars)

    tracks = [t for t in project.tracks if t["kind"] != "main"]
    sends = {t["name"] for t in tracks if t["kind"] == "return"}
    held, rest, at = list[str](), "", 0
    for found in _find(places_text, list(dict.fromkeys(t["name"] for t in tracks))):
        rest += places_text[at : found[0]] + chr(MARK + len(held))  # a name may hold a number, or a word like "low"
        held.append(_one(places_text, found, tracks))
        at = found[1]
    rest += places_text[at:]
    whole = next((t["name"] for t in project.tracks if t["kind"] == "main"), None)
    song = WHOLE.search(rest) if whole and not NOT_SOUND.search(rest) else None
    if whole and song and (re.search("master|main", song[0], re.I) or not set(held) - sends):
        rest = rest[: song.start()] + chr(MARK + len(held)) + rest[song.end() :]
        held.append(whole)
    if not places and (part := PART.search(rest)):
        raise Unclear(f"a project does not know where {part[0]!r} is. Say the bars, as in: bars 33 to 48")

    alike: dict[str, list[str]] = {}

    def first(m: re.Match[str]) -> str:
        names = [held[ord(c) - MARK] for c in m[0] if ord(c) >= MARK]
        if sends & set(names):
            return m[0]
        alike[names[0]] = [name for name in dict.fromkeys(names) if name != names[0]]
        return m[1]

    rest = LIST.sub(first, rest)
    bare = re.sub(r"\bbars \d+ to \d+|\b(?:to|at) bar \d+", " ", rest)
    named = [name for name in dict.fromkeys(held) if name not in sends]
    return Said(
        asked, re.sub(A, lambda m: held[ord(m[0]) - MARK], rest), named, alike,
        [name for name in dict.fromkeys(held) if name in sends], _numbers(bare, held), places, goal, bars, _words(bare),
    )  # fmt: skip
