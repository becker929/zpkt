"""The third form of a model for `zpkt daw say`: one message in, several edits out.

The first two forms (zpkt.daw.say, zpkt.daw.say_daw) read one sentence with one place in it. This one reads the message as
it was typed, and answers with every edit in order. Each edit says everything itself, its bars too:

    SONG:{"tracks":["Hats","Bass","Main"],"returns":[],"sections":{"Drop":[33,48]},"devices":{}}
    "hats down 3 dB, and pull the bass out of the last 4 bars of the drop"
    {"edits":[{"do":"level","track":"Hats","by":-3},{"do":"mute","track":"Bass","bars":[45,48]}]}

What the model says is held against the message (`Message`). A track, a number, a side or a place that the message does not
say is refused. One such edit is turned down with its reason, and the others stay (`reading`). The model may leave a part
open itself: "ask" and "cannot" stand for that part alone.

The checks are looser than for one sentence, because a message points back ("them", "the same bars") and works places out
("the last 4 bars of the drop"). So they catch what is made up or swapped. They cannot tell every wrong meaning.

Nothing here runs until a model that reads this form is loaded: `say.form` tries each model once on a few orders.
"""

from __future__ import annotations

import contextlib
import difflib
import itertools
import json
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from zpkt.daw import adapters, edits, host, orders, say, words
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.words import Unclear

Edit = dict[str, Any]
FIRST = (
    "Write as JSON the edits this message asks for, in order. Copy its numbers. "
    "If a part is unclear, ask. If zpkt has no edit for a part, say cannot."
)
# Each edit's fields in their order. "?" may be left out; "a|b" is one of the two.
EDITS: dict[str, str] = {
    "level": "track by|to bars?",
    "pan": "track side far? bars?",
    "send": "track return by|to bars?",
    "send_off": "track return bars?",
    "eq": "track band hz db?",
    "mute": "track bars?",
    "unmute": "track bars?",
    "cut": "track bars?",
    "fade": "track from? to bars",
    "fade_in": "track to? bars",
    "fade_out": "track bars",
    "fade_pan": "track from to bars",
    "move": "track goal bars",
    "copy": "track goal bars",
    "tempo": "by|to",
    "knob": "track device knob by|to bars?",
    "ask": "for part",
    "cannot": "part",
}
MAIN = "Main"  # the master, as a project calls it
MOST = 30  # edits in one answer: "everything except the kick" is one for each track


@dataclass
class Song:
    """What the model is told of a song, and what an answer may name."""

    tracks: list[str]  # Main is the last one
    returns: list[str]
    bars: int
    sections: dict[str, tuple[int, int]] = field(default_factory=dict)
    devices: dict[str, dict[str, list[str]]] = field(default_factory=dict)  # track, device, its knobs


def song_of(
    project: Project,
    sections: dict[str, tuple[int, int]] | None = None,
    devices: dict[str, dict[str, list[str]]] | None = None,
) -> Song:
    """A project knows neither its sections nor what the knobs of its plug-ins are called. Who knows them says so."""
    tracks = [t["name"] for t in project.tracks if t["kind"] not in ("return", "main")]
    main = [t["name"] for t in project.tracks if t["kind"] == "main"]
    bars = max(1, math.ceil(project.end_beat() / words.BAR))
    return Song([*tracks, *main], [t["name"] for t in project.returns], bars, sections or {}, devices or {})


def shown(song: Song, text: str) -> Song:
    """The song as the model is told it: with a master only when the message speaks of it (`adapters.masters_name`)."""
    tracks = [name for name in song.tracks if name != MAIN]
    master = adapters.masters_name(text, [*tracks, *song.returns]) if MAIN in song.tracks else None
    return replace(song, tracks=[*tracks, *([master] if master else [])])


def told(song: Song) -> str:
    held = {
        "tracks": song.tracks, "returns": song.returns, "sections": {k: list(v) for k, v in song.sections.items()},
        "devices": song.devices,
    }  # fmt: skip
    return "SONG:" + json.dumps(held, separators=(",", ":"), ensure_ascii=False)


def messages(song: Song, text: str) -> list[dict[str, str]]:
    """What the model reads. The words stay as they were typed. `song`: as it is `shown`."""
    return [
        {"role": "system", "content": f"{FIRST}\n{told(song)}"},
        {"role": "user", "content": " ".join(text.split())},
    ]


def schema(song: Song) -> dict[str, Any]:
    """The JSON schema of an answer: only these edits, and only names that this song has."""
    text, number, whole = {"type": "string"}, {"type": "number"}, {"type": "integer"}
    everything = [*song.tracks, *song.returns]
    knobs = [(track, device, names) for track, held in song.devices.items() for device, names in held.items() if names]
    kinds: dict[str, dict[str, Any]] = {
        "track": {**text, "enum": everything}, "return": {**text, "enum": song.returns}, "goal": whole, "part": text,
        "bars": {"type": "array", "items": whole, "minItems": 2, "maxItems": 2},
        "side": {**text, "enum": ["left", "right", "center"]}, "band": {**text, "enum": list(orders.BANDS)},
        "for": {**text, "enum": ["amount", "meaning"]},
    }  # fmt: skip
    variants = list[dict[str, Any]]()

    def add(do: str, form: str, held: dict[str, Any]) -> None:
        # llama.cpp lets a field that may be left out come only after all the others. "from" stands before "to" in a fade,
        # so a model that wants to say it could not. Hence one form with it and one without.
        early = re.search(r"\S+\?(?= (?:\S+ )*\S*[^?\s](?:\s|$))", form)
        if early:
            add(do, form.replace(early[0], early[0][:-1], 1), held)
            add(do, " ".join(one for one in form.split() if one != early[0]), held)
            return
        names = [one.rstrip("?") for one in form.split()]
        variants.append(
            {
                "type": "object",
                "properties": {"do": {"const": do}, **{n: held.get(n) or kinds.get(n, number) for n in names}},
                "required": ["do", *(one for one in form.split() if not one.endswith("?"))],
                "additionalProperties": False,
            }
        )

    for do, fields in EDITS.items():
        if not song.returns and "return" in fields.split():
            continue
        for form in [fields.replace("by|to", one) for one in ("by", "to")] if "|" in fields else [fields]:
            if do != "knob":
                add(do, form, {})
            for track, device, names in knobs if do == "knob" else []:
                add(do, form, {"track": {"const": track}, "device": {"const": device}, "knob": {**text, "enum": names}})
    return {
        "type": "object",
        "properties": {"edits": {"type": "array", "maxItems": MOST, "items": {"anyOf": variants}}},
        "required": ["edits"],
        "additionalProperties": False,
    }


# ---- what the message says ---------------------------------------------------------------------------------------------

SMALL = {w: n for n, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
     "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
)}  # fmt: skip
TENS = {
    w: 10 * n for n, w in enumerate(["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2)
}
_WORD = "|".join([*SMALL, *TENS, "hundred", "thousand"])
SPELLED = re.compile(  # "and" only counts on after a hundred: "30 left in drop one and thirty right in drop two"
    rf"\b(?:a\s+(?=hundred|thousand))?(?:{_WORD})(?:(?:(?<=hundred)\s+and\s+|(?<=thousand)\s+and\s+|[\s-]+)(?:{_WORD}))*\b"
    rf"(?:\s+point\s+((?:{_WORD})(?:\s+(?:{_WORD}))*)\b)?", re.I,
)  # fmt: skip
UNITS = rf"(?:more\s+|extra\s+)?(?:{words.UNIT})\b"
LOOSE = [
    (re.compile(rf"\b(?:a\s+)?couple(?:\s+of)?(?=\s+{UNITS})", re.I), "2"),
    (re.compile(rf"(?<!and a )\bhalf(?:\s+a|\s+an)?(?=\s+{UNITS})", re.I), "0.5"),
    (re.compile(rf"\b(?:a|another)(?=\s+{UNITS})", re.I), "1"),
]
HALF = re.compile(rf"(\d+)(\s*(?:{words.UNIT}))?\s+and\s+a\s+half\b", re.I)  # before and after the unit


def _counted(m: re.Match[str]) -> str:
    """ "twenty five" as 25, "two hundred and fifty" as 250, "two point five" as 2.5."""

    def total(text: str) -> int:
        done, now, said = 0, 0, re.findall(r"[a-z]+", text.lower())
        if len(said) > 1 and 0 < SMALL.get(said[0], 0) < 10 and (said[1] in TENS or SMALL.get(said[1], 0) > 9):
            said.insert(1, "hundred")  # "one-eighty", "two fifty"
        for word in said:
            if word == "hundred":
                now = (now or 1) * 100
            elif word == "thousand":
                done, now = done + (now or 1) * 1000, 0
            else:
                now += SMALL.get(word, TENS.get(word, 0))
        return done + now

    whole = m[0] if m[1] is None else m[0][: m.start(1) - m.start()]
    tail = "" if m[1] is None else "." + "".join(str(SMALL.get(w, 0)) for w in re.findall(r"[a-z]+", m[1].lower()))
    # "one two three" is no number, but nobody types it: each number of a list has something between
    return f"{total(re.sub(r'point.*', '', whole, flags=re.I))}{tail}"


def plainly(text: str) -> str:
    """The message with its numbers in digits."""
    text = re.sub(r"\s*\n\s*(?:[-*\u2022]\s+)?|\s[-\u2013\u2014]\s+(?!\d)", "; ", text.strip())  # the lines of a list
    text = " ".join(text.replace("\u2212", "-").replace("\u2019", "'").split())
    text = SPELLED.sub(_counted, text)
    for rule, digit in LOOSE:
        text = rule.sub(digit, text)
    text = re.sub(r"\b(?:minus|negative)\s+(?=[\d.])", "-", text, flags=re.I)
    text = HALF.sub(lambda m: f"{m[1]}.5{m[2] or ''}", text)
    return re.sub(r"\bbeats (?:per|a) minute\b", "BPM", text, flags=re.I)


FAMILIES = [  # what people call a track, whatever its name in the song is
    {"kick", "kik", "kck", "bd"}, {"hat", "hh", "hihat"}, {"clap", "cp"}, {"snare", "sd", "snr"}, {"ride", "rd"},
    {"vocal", "vox", "voice", "vocals", "voc", "singer", "singing"}, {"bv", "bvs", "backing"}, {"perc", "percussion", "percs"},
    {"guitar", "gtr"}, {"bas", "bass", "bassline"}, {"string", "strings", "str"}, {"synth", "syn"}, {"key", "keys", "piano", "rhode", "rhds"},
    {"reverb", "verb", "rev", "rvb"}, {"delay", "echo", "dly"}, {"cymbal", "cym", "crash"}, {"tom", "toms"}, {"pad", "pads"},
]  # fmt: skip
SOUNDS = {  # a short name can stand for one of these: "Rhds", "Vox LD"
    "kick", "snare", "clap", "hat", "ride", "crash", "cymbal", "shaker", "percussion", "tom", "rim", "rimshot", "tambourine",
    "conga", "bongo", "drum", "rumble", "bas", "sub", "reese", "lead", "pad", "synth", "arp", "pluck", "stab", "chord", "string",
    "rhode", "piano", "organ", "guitar", "bras", "horn", "choir", "vocal", "double", "harmony", "backing", "lib", "sample", "loop",
    "noise", "sweep", "riser", "impact", "texture", "atmo", "atmosphere", "drone", "bell", "marimba", "melody", "bridge",
}  # fmt: skip
KNOBS = [  # what people call a knob, whatever the device calls it
    {"cutoff", "frequency", "freq", "filter"}, {"mix", "wet", "dry", "amount", "blend"}, {"decay", "time", "length", "tail"},
    {"resonance", "reso", "res", "q"}, {"rate", "speed"}, {"depth", "amount", "intensity"}, {"drive", "gain", "saturation"},
]  # fmt: skip
DRUMS = {"kick", "hat", "hh", "clap", "snare", "ride", "perc", "percussion", "tom", "cymbal", "crash", "shaker", "rim", "rimshot", "bd", "sd", "cp"}  # fmt: skip
EVERY = re.compile(
    r"\b(?:every(?:thing|one|body)|every (?:track|channel)|all (?:of )?(?:the )?(?:tracks?|channels?|rest|others?|elements)"
    r"|all of (?:it|them|that)|only|nothing but|solo|just (?:the|leave|keep)|(?:on its|on their) own|by itself|the rest|(?:the )?(?:others|other tracks)|(?:whole|entire) (?:thing|mix|song|track|lot))\b", re.I,
)  # fmt: skip
GROUP = re.compile(r"\b(?:drums?|drum kit|the kit|the beat|percussion)\b", re.I)
NOT_THESE = re.compile(
    r"(?:\b(?:except|apart from|other than|besides|excluding|bar)(?: for)?|\b(?:everything|all|rest)\b[^.;]{0,30}\bbut(?: not)?"
    r"|\bnot|n't touch|\bdont touch)\s+(?:the\s+|my\s+)?$", re.I,
)  # fmt: skip
ALSO_NOT = re.compile(r"^\s*(?:,|and|or|&|,\s*and)\s+(?:(?:both|all|also|even)\s+)?(?:of\s+)?(?:the\s+|my\s+)?$", re.I)
REST = re.compile(
    r"\b(?:every(?:thing|one|body) else|all else|(?:all )?the rest|(?:all )?(?:the )?others?|no(?:thing|body| one) else|every other)\b",
    re.I,
)
ALONE = re.compile(
    r"(?<!mute )(?<!cut )(?<!lose )(?<!kill )(?<!drop )\b(?:just|only|nothing but)\s+(?:the\s+|my\s+)?$", re.I
)
SAME = re.compile(r"\b(?:same|also|too|likewise|as well|both|each|respectively|ditto|match\w*)\b", re.I)
TAKEN_BACK = re.compile(
    r"\b(?:no|nah|wait|actually|sorry|scratch that|i mean|make (?:that|it)|rather|or rather|hmm|on second thought)\b",
    re.I,
)
CLAUSE = words.SPLIT
UNIT_OF = {"level": ("db", ""), "send": ("db", "%", ""), "pan": ("%", ""), "hz": ("hz", ""), "gain": ("db", ""),
           "tempo": ("bpm", ""), "knob": ("%", ""), "db": ("db", "")}  # fmt: skip
NAMED = {"level": "level", "send": "send", "pan": "pan", "hz": "EQ", "gain": "EQ", "tempo": "tempo", "knob": "knob"}
POINTS = re.compile(r"\b(?:it|its|it's|them|their|theirs|those|they|that|there|this|one)\b", re.I)
DOWN = re.compile(
    rf"\b(?:(?:{words.DOWN}|quiet|duck|shave|trim|knock|tame|dial back|back off)(?:s|ed|ing|ped|ping)?)\b", re.I
)
UP = re.compile(rf"\b(?:(?:{words.UP}|loud|crank|gain|add|more|extra|another|give)(?:s|ed|ing)?)\b", re.I)
TO = re.compile(r"\b(?:to|at|around|sit\w*|is|be|land\w*|=)\b|=", re.I)
SIDE = re.compile(r"\b(?:(?P<left>left|l)|(?P<right>right|r)|(?P<center>cent(?:er|re)\w*|middle|mono))\b", re.I)
OTHER_SIDE = re.compile(
    r"\b(?:other|opposite) (?:side|way|direction|one)\b|\bopposite\b|\bmirror|\bflip|\bswap|\bsame (?:distance|amount|number)\b|\bbalance"
    r"|\b(?:left|right)\b[^\w]*(?:no|nah|sorry|wait|i mean|actually|hang on)\b", re.I,
)  # fmt: skip
HARD = re.compile(r"\b(?:hard|full\w*|all the way|completely|extreme\w*|max\w*|as far as)\b", re.I)


@dataclass
class Number:
    value: float  # without its sign
    unit: str
    sign: int  # -1, 1 or 0 when none was typed
    way: int  # what the words right around it say: more is 1, less is -1
    step: bool | None  # a change (True), a new value (False), or the words do not say
    about: set[str]  # the tracks around it
    begin: int
    end: int
    gone: bool = False  # it was corrected: "3 dB, no, make that 2"


def _root(word: str) -> str:
    return words._root(word)


def _family(word: str) -> set[str]:
    word = _root(word)
    return next(({_root(w) for w in f} for f in FAMILIES if word in f or word in {_root(w) for w in f}), {word})


class Message:
    """What the words of a message back up, in one song."""

    def __init__(self, song: Song, asked: str) -> None:
        self.song, self.asked, self.text = song, asked, plainly(asked)
        self.words = words._words(self.text)
        self.hits = self._named()
        self.unwanted = {
            n
            for n in song.tracks
            if (mine := [h for h in self.hits if n in h[2]]) and all(self._left_out(h) for h in mine)
        }
        self.numbers = self._numbers()
        self.spots = list[tuple[int, int]]()  # where the message names a place
        self.parts = list[tuple[int, int]]()  # and where that place is a section
        self.sections = self._sections()
        self.spots += [
            m.span() for m in re.finditer(r"\bbars?\s+\d+|\b\d+\s+bars?\b|\b(?:first|last) bar\b", self.text, re.I)
        ]

    # -- names

    def _named(self) -> list[tuple[int, int, list[str]]]:
        """Where a track or a return is named: in full, in part, by what people call it, or with a typing mistake."""
        names = [n for n in [*self.song.tracks, *self.song.returns] if n != "Main"]
        out = [(a, b, found) for a, b, found in words._find(self.text, names)]
        pieces = {name: set(words._parts(name)) for name in names}
        for m in words.TOKEN.finditer(self.text):
            if any(a <= m.start() < b for a, b, _found in out):
                continue
            word = m[0].lower()
            if word.isdigit():
                fits = [n for n in names if len(word) > 2 and word in pieces[n]]
            elif word in words.PLAIN or len(word) < 2:
                continue
            else:
                fits = [n for n in names if _family(word) & pieces[n]]
                if not fits and len(_root(word)) > 2:  # "glock", "ukes"
                    fits = [
                        n
                        for n in names
                        if any(len(p) > len(_root(word)) + 2 and p.startswith(_root(word)) for p in pieces[n])
                    ]
                if not fits and _root(word) in SOUNDS:
                    fits = [n for n in names if any(_short_for(p, _root(word)) for p in pieces[n])]
                if not fits and len(word) > 4:
                    near = {n: max((_near(word, p) for p in pieces[n] if p[0] == word[0]), default=0.0) for n in names}
                    fits = [n for n, how in near.items() if how >= 0.8 and how == max(near.values())]
            if fits:
                out.append((m.start(), m.end(), fits))
        for m in [*words.WHOLE.finditer(self.text), *adapters.MASTER.finditer(self.text)]:
            if "Main" in self.song.tracks and not any(a <= m.start() < b for a, b, _found in out):
                out.append((m.start(), m.end(), ["Main"]))
        joined = list[tuple[int, int, list[str]]]()
        for hit in sorted(out):  # "lead vocal" is the one that is both
            both = [n for n in joined[-1][2] if n in hit[2]] if joined else []
            if both and re.fullmatch(r"(?:'s)?[ \-_]*", self.text[joined[-1][1] : hit[0]]):
                joined[-1] = (joined[-1][0], hit[1], both)
            else:
                joined.append(hit)
        return joined

    def _left_out(self, hit: tuple[int, int, list[str]]) -> bool:
        """ "everything except the kick and the clap", "but leave the pad alone" """
        front, behind = self.text[: hit[0]], self.text[hit[1] :]
        if NOT_THESE.search(front):
            return True
        if re.search(r"\bleave\s+(?:the\s+|my\s+)?$", front, re.I) and re.match(
            r"[^,.;]*\b(?:alone|be|as|where|how|untouched)\b", behind, re.I
        ):
            return True
        past = [h for h in self.hits if h[1] <= hit[0]]
        return bool(past) and ALSO_NOT.match(self.text[past[-1][1] : hit[0]]) is not None and self._left_out(past[-1])

    def plays_alone(self, track: str) -> bool:
        """ "just the crackle, everything else muted": the crackle is not."""
        if not REST.search(self.text):
            return False
        alone, past = False, 0
        for a, b, names in self.hits:  # "just the kick, the clap and the bass"
            front = self.text[past:a]
            alone = ALONE.search(front) is not None or (alone and ALSO_NOT.match(front) is not None)
            if alone and names == [track]:
                return True
            past = b
        return False

    def names(self, track: str, together: set[str]) -> None:
        """Does the message mean this track? `together`: the tracks that get the same edit."""
        if track in self.unwanted:
            raise Unclear(f"the message leaves {track} out")
        mine = [found for _a, _b, found in self.hits if track in found]
        if any(len(found) == 1 for found in mine):
            return
        if any(set(found) <= together for found in mine):
            return
        if track not in self.song.returns and track != "Main" and EVERY.search(self.text):
            return
        if GROUP.search(self.text) and DRUMS & set(words._parts(track)):
            return
        if mine:
            raise Unclear(f"which track: {', '.join(mine[0])}?")
        raise Unclear(f"the message doesn't name {track}")

    # -- numbers

    def _numbers(self) -> list[Number]:
        out, since, found = list[Number](), 0, list(words.NUMBER.finditer(self.text))
        for k, m in enumerate(found):
            unit, times = words._unit(m["unit"])
            front, rest = (
                self.text[: m.start()],
                self.text[m.end() : found[k + 1].start() if k + 1 < len(found) else None],
            )
            clause, behind = CLAUSE.split(front)[-1], CLAUSE.split(rest, maxsplit=1)[0]
            clause = clause[max((p.end() for p in words.NUMBER.finditer(clause)), default=0) :]
            sign = {"+": 1, "-": -1, "\u2212": -1}.get(m["sign"] or "", 0)
            way, told = self._way(clause, behind)
            step: bool | None = None
            if words.MORE.match(behind) and not re.search(r"\b(?:from|to|at)\s*$", clause, re.I):
                step = True
            elif words.GOAL.search(front):
                step = False
            elif (
                words.FAR.search(front) or sign > 0 or (told is not None and not sign and not TO.search(clause[told:]))
            ):
                step = True
            around = (since, m.end() + len(behind))
            about = {n for a, _b, names in self.hits if around[0] <= a < around[1] for n in names}
            out.append(Number(float(m["value"]) * times, unit, sign, way, step, about, m.start(), m.end()))
            since = m.end() + (len(behind) if any(m.end() <= a < around[1] for a, _b, _n in self.hits) else 0)
        for one, other in itertools.pairwise(out):
            between = self.text[one.end : other.begin]
            alike = one.unit == other.unit or "" in (one.unit, other.unit)
            names = any(one.end <= a < other.begin for a, _b, _n in self.hits)
            if (
                alike
                and not names
                and not re.search(r"[.!?]\s+\S+\s+\S+\s+\S+\s+\S+", between)
                and TAKEN_BACK.search(between)
            ):
                one.gone = True
        return out

    @staticmethod
    def _way(clause: str, behind: str) -> tuple[int, int | None]:
        """More or less, by the words of the same clause: (way, where that word in front of the number ends)."""
        if words.WISHED.search(behind) or words.WISHED.search(clause):
            return 0, None
        close = words.MORE.match(behind)
        if close and (DOWN.search(close[0]) or UP.search(close[0])):
            return -1 if DOWN.search(close[0]) else 1, None
        if words.AWAY.search(f"{clause} 1 {behind}"):
            return -1, len(clause)
        ends = {-1: [m.end() for m in DOWN.finditer(clause)], 1: [m.end() for m in UP.finditer(clause)]}
        last = max(((e, way) for way, found in ends.items() for e in found), default=None)
        if last:
            return last[1], last[0]
        late = [(m.start(), way) for way, rule in ((-1, DOWN), (1, UP)) if (m := rule.search(behind))]
        return (min(late)[1] if late else 0), None

    def number(self, what: str, value: float, track: str = "", step: bool | None = None) -> Number:
        """The number of the message that this one stands for."""
        size = abs(value)
        of_kind = [
            n
            for n in self.numbers
            if n.unit in UNIT_OF[what] and math.isclose(n.value, size, rel_tol=1e-3, abs_tol=1e-6)
        ]
        if not of_kind:
            raise Unclear(
                f"the message doesn't say {size:g} for the {NAMED.get(what, what)}" + (f" of {track}" if track else "")
            )
        fits = [n for n in of_kind if not n.gone]
        if not fits:
            raise Unclear(f"the {size:g} was taken back in the message")
        if track and not SAME.search(self.text):
            fits = [n for n in fits if not self._of_another(n, track, what)] or fits[:0]
            if not fits:
                raise Unclear(f"the {size:g} is said of another track than {track}")
        fits = [n for n in fits if track in n.about] or fits  # "guitar up 1, drums down 1": each has its own
        if step is None:
            return fits[0]
        right = [n for n in fits if n.step in (None, step)]
        if not right:
            raise Unclear(f"{size:g}: is that a change, or the new value?")
        signed = [n for n in right if not self._other_way(n, value, step)]
        if not signed:
            raise Unclear(f"{size:g} more or less?" if step else f"is the new value {size:g} or -{size:g}?")
        return signed[0]

    @staticmethod
    def _other_way(n: Number, value: float, step: bool) -> bool:
        if not value:
            return False
        way = -1 if value < 0 else 1
        if step:
            return way != (n.sign or n.way or way)
        return way != (n.sign or 1)

    def _of_another(self, n: Number, track: str, what: str) -> bool:
        """The number stands beside another track, and this one has a number of its own."""
        if POINTS.search(self.text[max(0, n.begin - 60) : n.end + 30]):
            return False
        others = [
            m for m in self.numbers if m is not n and not m.gone and m.unit in UNIT_OF[what] and m.value != n.value
        ]
        return bool(n.about) and track not in n.about and any(track in m.about for m in others)

    def side(self, side: str, size: float | None, track: str) -> None:
        said = {m.lastgroup for m in SIDE.finditer(self.text)}
        if side not in said and not (
            side != "center"
            and re.search(r"\b(?:other|opposite) (?:side|way|direction)\b|\bopposite\b|\bmirror", self.text, re.I)
        ):
            raise Unclear(f"the message doesn't say {side}")
        if side != "center" and OTHER_SIDE.search(self.text):
            return  # "the choir on the opposite side", "40 right, no, left"
        near = set[str | None]()
        fits = [n for n in self.numbers if n.unit in UNIT_OF["pan"] and n.value == size and not n.gone]
        once = sum(track in names for _a, _b, names in self.hits) < 2  # "10 left in the intro, 10 right in the drop"
        for n in fits if once else [n for n in fits if track in n.about] or fits:
            behind = CLAUSE.split(self.text[n.end :], maxsplit=1)[0]
            front = CLAUSE.split(self.text[: n.begin])[-1]
            hit = next(SIDE.finditer(behind), None) or next(reversed(list(SIDE.finditer(front))), None)
            near.add(hit.lastgroup if hit else side)
        if near and side not in near:
            raise Unclear(f"{size:g} to the {min(map(str, near))}, or to the {side}?")

    # -- places

    def _sections(self) -> list[tuple[int, int]]:
        """The sections that the message names, also in short: "ch2" and "the second chorus" for "CH2". Of two drops it has
        to say which, else none of them is meant."""
        out, groups = list[tuple[int, int]](), dict[tuple[str, ...], list[str]]()
        for name in self.song.sections:
            groups.setdefault(_base(name), []).append(name)
        said = [(m.start(), m.end(), _called(m[0])) for m in re.finditer(r"[^\W\d_]+|\d+", self.text)]
        told, i = [w for _a, _b, w in said], 0
        while i < len(said):
            long, names = self._section_at(told, i, groups)
            if names and self._is_a_place(said, i, long):
                begin, end = said[i][0], said[i + long - 1][1]
                after = re.match(r"\s*(\d+|ii|iii|iv)\b(?!\s*(?:db|%|hz|k|bars?|bpm|percent))", self.text[end:], re.I)
                front = [w for w in told[max(0, i - 2) : i]]
                nth = next(
                    (ORDINAL[w] for w in reversed(front) if w in ORDINAL),
                    int(ROMAN.get(after[1].lower(), after[1])) if after else None,
                )
                exact = (
                    [n for n in names if n.lower() in (self.text[begin:end].lower(), told[i])]
                    if len(names) > 1
                    else names
                )
                if nth is not None:
                    numbered = [n for n in names if _nth(n) == nth]
                    exact = numbered or (
                        [names[nth - 1 if nth > 0 else nth]] if nth and -len(names) <= nth <= len(names) else exact
                    )
                word = self.text[begin:end].lower()
                every = {"both", "all", "each", "every"} & set(front) or (
                    nth is None and re.search(r"[^s]s$", word) and told[i] != word
                )
                all_of = re.search(
                    rf"\b(?:both|every|each|all (?:of (?:them|those)|two|three|four|{len(names)}))\b", self.text, re.I
                )
                picked = names if every or (all_of and nth is None and not exact) else exact
                out += [self.song.sections[n] for n in picked]
                named = any(
                    a <= begin < b for a, b, _found in self.hits
                )  # "the solo guitar", where a section is a solo
                self.spots += [(begin, end)] if picked and not named else []
                self.parts += [(begin, end)] if picked else []
            i += max(long, 1)
        return list(dict.fromkeys(out))

    @staticmethod
    def _section_at(told: list[str], i: int, groups: dict[tuple[str, ...], list[str]]) -> tuple[int, list[str]]:
        """How many words from here on name a section, and the sections that fit."""
        whole = [g for g in groups if g and _alike(told[i : i + len(g)], g)]
        if whole:
            best = max(whole, key=len)
            return len(best), groups[best]
        part = [
            n
            for g, names in groups.items()
            if len(g) > 1 and told[i] not in FILLS and len(told[i]) > 2 and told[i] in g
            for n in names
        ]
        return (1, part) if part else (1, [])

    def _is_a_place(self, said: list[tuple[int, int, str]], i: int, long: int) -> bool:
        """ "Drop the hats" is no drop, and "a bit" no section A."""
        begin, end, word = said[i][0], said[i + long - 1][1], said[i][2]
        before = {said[i - 1][2]} if i else set[str]()
        raw = self.text[begin:end]
        after = re.match(r"\s*(?:\d+\b(?!\s*(?:db|%|hz|k|bars?))|(?:time|section|part|bit)\b)", self.text[end:], re.I)
        if len(word) == 1 or word in ("in", "out", "end", "rest", "turn", "close", "count"):
            if re.match(rf"\s*(?:section|part{'|bit' if len(word) > 1 else ''})\b", self.text[end:], re.I):
                return True
            if len(word) > 1 and raw[0].isupper() and self.text[end : end + 1] == ":":
                return True
            return bool(
                (before & BEFORE_A_SECTION and (len(word) > 1 or raw.isupper()))
                or before & {"part", "section"}
                or (raw.isupper() and word != "a")
            )
        if word in VERBS and long == 1:
            shouted = raw.isupper() and not self.text.isupper()
            return bool(after or shouted or before & BEFORE_A_SECTION or {w for _a, _b, w in said[max(0, i - 2) : i]} & set(ORDINAL)
                        or re.match(r"\s*(?:[:!,]|\.\.)", self.text[end:]))  # fmt: skip
        return True

    def _edges(self, counted: bool = True) -> set[int]:
        """Every bar at which a place of this message can begin (a place ends where the next one could begin)."""
        said = [
            int(n.value) for n in self.numbers if n.unit in ("", "bars") and n.value.is_integer() and n.value < 10_000
        ]
        edges = {n + more for n in said for more in (0, 1)} | {edge for a, b in self.sections for edge in (a, b + 1)}
        if any(
            not (m["of"] and self._of_a_section(m.end()))
            for m in re.finditer(
                r"\b(?:(?P<of>first|last|begin\w*|start\w*|end|ending|opening)|ends|ended|until|till?|from|onwards?|before|after|rest|whole|up to|entire|throughout|then on)\b",
                self.text,
                re.I,
            )
        ):
            edges |= {1, self.song.bars + 1}
        if not counted:
            return edges
        counts = self._counts()
        return edges | {edge + k * way for edge in edges for k in counts for way in (-1, 1)}

    def _of_a_section(self, at: int) -> bool:
        """ "the first 8 bars of drop 1" and "the first chorus" say nothing about where the song begins."""
        begin = next((a for a, _b in self.parts if a >= at), None)
        return begin is not None and bool(
            re.fullmatch(r"(?:\s|\d+|half|bars?|few|of|in|the)*", self.text[at:begin], re.I)
        )

    def _between(self, first: int, last: int) -> bool:
        """These bars lie between two sections that the message names, and it names nothing there."""
        after, before = {b + 1 for _a, b in self.sections}, {a for a, _b in self.sections}
        said = {
            int(n.value) + more for n in self.numbers if n.value.is_integer() and n.value < 10_000 for more in (0, 1)
        }
        joined = r"\b(?:until|till?|between|after|before|from(?!\s*-?\d)|onwards?|up to|through\w*|rest|then on|leading|into|starts?|ends?|gap|middle)\b"
        return (
            first in after
            and last + 1 in before
            and (first, last) not in self.sections
            and not {first, last + 1} & said
            and not re.search(joined, self.text, re.I)
        )

    def _counts(self) -> set[int]:
        """How many bars the message speaks of: "the last 4 bars", "half of the drop", "from its ninth bar on"."""
        count = r"(?:first|last|final|next|opening|previous|other|another)\s*$"
        counts = {
            int(n.value)
            for n in self.numbers
            if n.value.is_integer()
            and n.value <= 128
            and (n.unit == "bars" or (not n.unit and re.search(count, self.text[: n.begin], re.I)))
        } | (
            {1}
            if re.search(r"\b(?:first|last|final|single) bar\b|\b1 bar\b|\bbar (?:before|after)\b", self.text, re.I)
            else set()
        )
        parts = {"half": 2, "halves": 2, "halfway": 2, "third": 3, "quarter": 4}
        for word, share in parts.items():
            if word in self.words:
                counts |= {
                    k * (b - a + 1) // share for a, b in [*self.sections, (1, self.song.bars)] for k in range(1, share)
                }
        for m in re.finditer(
            rf"\b({'|'.join(NTH_BAR)})(?:\s+(?:and|to|through)\s+(?:{'|'.join(NTH_BAR)}))?\s+bars?\b", self.text, re.I
        ):
            for word in re.findall(r"[a-z]+", m[0].lower()):
                counts |= {NTH_BAR[word], NTH_BAR[word] - 1} if word in NTH_BAR else set()
        return counts

    def bars(self, first: int, last: int, beside: Sequence[tuple[int, int]] = ()) -> None:
        """`beside`: places of the same answer that this one can lean on: "in the new spot", "for the next 4 bars"."""
        if not 1 <= first <= last <= self.song.bars:
            raise Unclear(f"bars {first} to {last} are no stretch of this song: it has {self.song.bars} bars")
        if self._between(first, last):
            raise Unclear(f"the message doesn't say bars {first} to {last}")
        if (first, last) == (1, self.song.bars) or (first, last) in beside or {first, last + 1} <= self._edges():
            return
        edges = {edge for a, b in beside for edge in (a, b + 1)}
        near = edges | {edge + n * way for edge in edges for n in self._counts() for way in (-1, 1)}
        if not (edges and FURTHER.search(self.text) and {first, last + 1} <= self._edges() | near):
            raise Unclear(f"the message doesn't say bars {first} to {last}")

    def goal(self, bar: int) -> None:
        if bar < 1 or bar not in self._edges(bool(self.words & {"before", "after", "later", "earlier"})):
            raise Unclear(f"the message doesn't say bar {bar}")

    def clause_of(self, track: str) -> str:
        """The words that say what happens to a track: its own clause, else its sentence, else the message."""
        for rule in (CLAUSE, re.compile(r"[.!?;](?!\d)")):
            cuts = [0, *(m.end() for m in rule.finditer(self.text)), len(self.text)]
            spans = [
                (a, b) for a, b in itertools.pairwise(cuts) if any(a <= h[0] < b and track in h[2] for h in self.hits)
            ]
            found = [self.text[a:b] for a, b in spans if SILENCES.search(self.text[a:b])]
            if found:
                return " ".join(found)
        return self.text

    def opens_with_a_place(self) -> bool:
        """ "Second drop: hats down 3 and clap out": the place stands before every name, so it is said for all of it."""
        first = min((a for a, _b in self.spots), default=len(self.text))
        return first < min((a for a, _b, _n in self.hits), default=len(self.text)) and not WHOLE_SONG.search(self.text)

    def said_in_a_place(self, edit: Edit) -> bool:
        """ "hats down 3 in the drop": the place stands in the same clause as the number, or as the track."""
        size = next((abs(float(edit[k])) for k in ("by", "to", "far") if k in edit), None)
        at = [n.begin for n in self.numbers if n.value == size and not n.gone] if size is not None else []
        at = at or [a for a, _b, names in self.hits if edit.get("track") in names]
        if len(at) != 1:
            return False
        ends = [m.end() for m in CLAUSE.finditer(self.text) if not any(a < m.end() < b for a, b in self.spots)]
        cuts = [0, *ends, len(self.text) + 1]
        begin, end = next((a, b) for a, b in itertools.pairwise(cuts) if a <= at[0] < b)
        clause = self.text[begin:end]
        return not WHOLE_SONG.search(clause) and (
            any(begin <= a < end for a, _b in self.spots) or bool(self.spots and THERE.search(clause))
        )


THERE = re.compile(  # the clause points back to a place
    r"\bthere\b(?!'s| is| are|\s*$)|\bin there\b|\b(?:in|over|during|for|across|through) (?:that|those|these|the same) (?:\w+ )?(?:bars?|sections?|parts?|half|stretch|spots?|place)\b",
    re.I,
)
WHOLE_SONG = re.compile(
    r"\b(?:everywhere|overall|throughout|(?:whole|entire) (?:song|track|thing|way|tune)|across the (?:song|track)|all the way through|not just|in general)\b",
    re.I,
)
VERBS = {"drop", "build", "break", "end", "bridge", "hook", "fade", "peak", "main"}
BEFORE_A_SECTION = {"the", "this", "that", "each", "every", "both", "in", "into", "of", "before", "after", "to", "my", "until",
                    "through", "from", "during", "whole", "main"}  # fmt: skip
ORDINAL = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "last": -1, "final": -1}


SECTION_WORDS = [  # what a part of a song is called, and how it is shortened
    {"chorus", "ch", "cho", "chor", "refrain", "ref"}, {"verse", "v", "vs", "vrs", "ver"}, {"pre", "prechorus", "pc"},
    {"bridge", "br", "brdg"}, {"break", "breakdown", "brk", "brkdwn", "bkdn", "brkdown"}, {"drop", "drp"}, {"build", "buildup", "bld"},
    {"hook", "hk"}, {"intro", "opening", "beginning"}, {"outro", "ending"}, {"middle", "mid"}, {"solo", "sol"}, {"interlude", "inter"},
]  # fmt: skip
NTH_BAR = {w: n for n, w in enumerate(["second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh",
                                       "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth"], 2)}  # fmt: skip
FURTHER = re.compile(
    r"\b(?:next|then|after|following|new|cop(?:y|ies|ied)|it|its|them|those|there|that|rest|paste\w*|spot|until|ahead)\b",
    re.I,
)
FILLS = {"in", "out", "big", "real", "again", "cold", "lol", "last", "first", "the", "dj", "loop", "one", "zone"}
ROMAN = {"ii": "2", "iii": "3", "iv": "4"}


def _called(word: str) -> str:
    """One word of a section's name, or one that may stand for it, in one spelling."""
    word = word.lower()
    for some in (word, word[:-2] if word.endswith("es") else word, word[:-1] if word.endswith("s") else word):
        for family in SECTION_WORDS:
            if some in family:
                return min(
                    family,
                    key=lambda w: (
                        w not in ("chorus", "verse", "pre", "break", "build", "intro", "outro", "middle"),
                        -len(w),
                    ),
                )
    return word


def _base(section: str) -> tuple[str, ...]:
    """ "Second drop", "Drop 2" and "Drop" are all a drop; "CH1" is a chorus and "Breakdown" a break."""
    said = [w for w in re.findall(r"[^\W\d_]+", section.lower()) if w not in ORDINAL and w not in ROMAN]
    if said in (["in"], ["out"]):
        return ({"in": "intro", "out": "outro"}[said[0]],)
    kept = [_called(w) for w in said] or [section.lower()]
    known = [w for w in kept if any(w in family for family in SECTION_WORDS)]
    if known and all(w in FILLS or w in known for w in kept):  # "DROP 2 real"
        kept = known
    return tuple(kept[:1] if kept[0] == "pre" and kept[1:] == ["chorus"] else kept)


def _nth(section: str) -> int | None:
    """The number in a section's name."""
    found = re.search(r"\d+", section)
    said = [w for w in re.findall(r"[a-z0-9]+", section.lower()) if w in ORDINAL or w in ROMAN]
    return int(found[0]) if found and not said else (ORDINAL.get(said[0]) or int(ROMAN[said[0]])) if said else None


def _alike(told: list[str], name: tuple[str, ...]) -> bool:
    """The same words, or one letter off in a long one."""
    return len(told) == len(name) and all(
        a == b or (len(b) > 4 and len(a) > 3 and a[0] == b[0] and _near(a, b) >= 0.8)
        for a, b in zip(told, name, strict=True)
    )


def _short_for(piece: str, word: str) -> bool:
    """ "rhds" for "rhodes": the same first letter, and the others in their order."""
    letters = iter(word)
    return 2 <= len(piece) < len(word) and piece[0] == word[0] and all(c in letters for c in piece)


def _near(one: str, other: str) -> float:
    return difflib.SequenceMatcher(None, one, other).ratio()


# ---- an edit, held against the message -----------------------------------------------------------------------------------

LIFTS = re.compile(r"\b(?:unmute\w*|back|return\w*|again|on|bring|open)\b", re.I)
SILENCES = re.compile(
    r"\b(?:mut\w+|off|out|no|not|without|kill\w*|los\w+|drop\w*|silen\w+|gone|rid|cut\w*|remov\w+|tak\w+|pull\w*|stop\w*|strip\w*"
    r"|only|solo\w*|just|disappear\w*|nothing|empt\w+|axe|ditch\w*|dump\w*|delet\w+|nah|nope|bye|away|go|goes|drops|nix|yank\w*|leave|clear\w*)\b", re.I,
)  # fmt: skip


def _shaped(edit: Any, song: Song) -> Edit:
    """The edit with its fields as they should be, or `Unclear`."""
    if not isinstance(edit, dict) or edit.get("do") not in EDITS:
        raise Unclear("the model gave an edit that zpkt doesn't know")
    out: Edit = {"do": edit["do"]}
    fields = EDITS[edit["do"]].split()
    known = {n for one in fields for n in one.rstrip("?").split("|")}
    if extra := edit.keys() - known - {"do"}:
        raise Unclear(f"a {edit['do']} has no {min(extra)!r}")
    if "by|to" in fields and ("by" in edit) == ("to" in edit):
        raise Unclear("one of a change and a new value is needed")
    for one in fields:
        if "|" not in one and not one.endswith("?") and one not in edit:
            raise Unclear("over which bars?" if one == "bars" else f"a {edit['do']} needs {one!r}")
    for name, value in edit.items():
        if name == "do":
            continue
        if name == "bars":
            if not (isinstance(value, list) and len(value) == 2 and all(type(v) is int for v in value)):
                raise Unclear("the bars go from a first to a last one")
            if value != [1, song.bars] or edit["do"] in ("cut", "move", "copy") or edit["do"].startswith("fade"):
                out[name] = list(value)
        elif name in ("by", "to", "from", "far", "hz", "db", "goal"):
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise Unclear(f"{name!r} needs a number")
            out[name] = int(value) if float(value).is_integer() else value
        else:
            out[name] = str(value)
    if "track" in out and out["track"] not in [*song.tracks, *song.returns]:
        raise Unclear(f"this song has no track {out['track']!r}")
    if "return" in out and out["return"] not in song.returns:
        raise Unclear(f"this song has no return {out['return']!r}")
    return out


def held(message: Message, edit: Edit, together: set[str], beside: Sequence[tuple[int, int]] = ()) -> Edit:
    """The edit, complete (with its units), if the message backs it up. Else `Unclear`, with what it doesn't say."""
    do, track, out = edit["do"], str(edit.get("track", "")), dict(edit)
    if do == "tempo":
        message.number("tempo", float(edit["by"] if "by" in edit else edit["to"]), step="by" in edit)
        return out
    if do == "knob":
        _knob_named(message, edit, together)
    else:
        message.names(track, together)
    if "return" in edit:
        said = [h for h in message.hits if edit["return"] in h[2]]
        only = len(message.song.returns) == 1 and re.search(r"\b(?:sends?|wet\w*|return)\b", message.text, re.I)
        if not said and not only:
            raise Unclear(f"the message doesn't name {edit['return']}")
        if said and all(len(h[2]) > 1 for h in said):
            raise Unclear(f"which one: {', '.join(said[0][2])}?")
    if "bars" in edit:
        message.bars(edit["bars"][0], edit["bars"][1], beside)
    if "goal" in edit:
        message.goal(int(edit["goal"]))
    if do in ("level", "send", "knob"):
        n = message.number(do, float(edit["by"] if "by" in edit else edit["to"]), track, step="by" in edit)
        if do == "send":
            out["unit"] = "%" if n.unit == "%" else "db"
            if "by" in edit and n.unit == "%":
                raise say.CannotYet("a send changes by dB")
    elif do == "pan":
        far = message.number("pan", float(edit["far"]), track) if edit.get("far") and edit["side"] != "center" else None
        if edit["side"] == "center":
            out.pop("far", None)
        elif far is None and not HARD.search(message.text):
            raise Unclear("how far to the side?")
        message.side(edit["side"], far.value if far else None, track)
        if far:
            out["far"] = abs(edit["far"])
            if far.unit == "%" or far.value > 1:
                out["unit"] = "%"
            if far.value > (100 if "unit" in out else 1):
                raise Unclear("a pan goes to 100% at most")
    elif do == "eq":
        _eq(message, edit, track)
    elif do in ("fade", "fade_in", "fade_pan"):
        for name in ("from", "to"):
            if name in edit and not (do == "fade_pan" and edit[name] == 0):
                n = message.number("pan" if do == "fade_pan" else "level", float(edit[name]), track)
                if do == "fade_pan":
                    out |= {"unit": "%"} if n.unit == "%" or n.value > 1 else {}
                    continue
                adapters.right_end(message.text, name, float(edit[name]))
                if edit[name] and (edit[name] < 0) != (n.sign < 0):
                    raise Unclear(f"is that {n.value:g} or -{n.value:g}?")
    elif do == "unmute" and not LIFTS.search(message.text):
        raise Unclear(f"the message doesn't say that {track} comes back")
    elif do in ("mute", "cut") and message.plays_alone(track):
        raise Unclear(f"{track} is what stays")
    elif do in ("mute", "cut") and not SILENCES.search(message.text):
        raise Unclear(f"the message doesn't say that {track} goes")
    return out


def _eq(message: Message, edit: Edit, track: str) -> None:
    said = {band: bool(re.search(orders.SAID[band], message.text, re.I)) for band in ("hp", "lp")}
    other = {"hp": "lp", "lp": "hp"}.get(edit["band"])
    if other and said[other] and not said[edit["band"]]:
        raise Unclear("a high-pass or a low-pass?")
    hz = message.number("hz", float(edit["hz"]))
    around = CLAUSE.split(message.text[: hz.begin])[-1] + CLAUSE.split(message.text[hz.begin :], maxsplit=1)[0]
    if edit["band"] == "bell" and re.search(r"\bshel(?:f|v)", around, re.I):
        raise Unclear("a shelf, or a bell?")
    if (edit["band"] in ("hp", "lp")) == ("db" in edit):
        raise Unclear(f"by how much at {edit['hz']:g} Hz?" if "db" not in edit else "a filter has no dB")
    if "db" in edit:
        message.number("gain", float(edit["db"]), step=True)


def _knob_named(message: Message, edit: Edit, together: set[str]) -> None:
    held_by = message.song.devices.get(edit["track"], {})
    if edit["knob"] not in held_by.get(edit["device"], []):
        raise Unclear(f"{edit['track']} has no {edit['device']} with a knob {edit['knob']!r}")
    told = {_root(w) for w in re.findall(r"[a-z]+", message.text, re.I)}

    def named(name: str) -> bool:
        pieces = [p for p in words._parts(name) if len(p) > 1 or len(name) < 3]
        called = {w for p in pieces for family in KNOBS if p in family for w in family}
        return bool(called & told) or any(max((_near(p, w) for w in told), default=0.0) >= 0.8 for p in pieces)

    if not named(edit["knob"]):
        raise Unclear(f"the message doesn't name the knob {edit['knob']}")
    twice = [d for d, knobs in held_by.items() if edit["knob"] in knobs]
    if len(twice) > 1 and not named(edit["device"]):
        raise Unclear(f"the {edit['knob']} of which one: {', '.join(twice)}?")
    where = [t for t, devices in message.song.devices.items() if edit["device"] in devices]
    if where != [edit["track"]] or not named(edit["device"]):
        message.names(edit["track"], together)


def _target(edit: Edit) -> tuple[Any, ...]:
    """What an edit changes. Two edits of the same thing in the same bars can't both be meant."""
    do = {"unmute": "mute", "send_off": "send"}.get(edit["do"], edit["do"])
    return (do, *(str(edit.get(k)) for k in ("track", "return", "band", "hz", "device", "knob", "goal", "bars")))


@dataclass
class Made:
    """One edit of an answer: the edit lines it stands for, or why there are none."""

    edit: Edit
    lines: list[str] = field(default_factory=list)
    why: str = ""


@dataclass
class Reading:
    made: list[Made]
    open: list[str]  # the parts that the model left open, as questions

    @property
    def lines(self) -> list[str]:
        return [line for one in self.made for line in one.lines]

    @property
    def refused(self) -> list[Made]:
        return [one for one in self.made if one.why]


def answered(answer: str) -> list[Any]:
    try:
        given = json.loads(answer)["edits"]
        if not isinstance(given, list):
            raise TypeError
        return given
    except (ValueError, KeyError, TypeError):
        raise Unclear("the model gave no answer that can be read. Say it in other words") from None


def adapted(message: Message, given: Sequence[Any]) -> list[Any]:
    """The answer with what this model gets wrong again and again put right (zpkt.daw.adapters). Nothing is refused here."""
    song, out = message.song, list[Any]()
    master = shown(song, message.asked).tracks[-1:] if MAIN in song.tracks else []
    for one in given:
        if not isinstance(one, dict):
            out.append(one)
            continue
        edit = dict(one)
        if edit.get("track") in master and edit["track"] not in song.tracks:
            edit["track"] = MAIN
        if edit.get("do") in ("mute", "cut") and isinstance(edit.get("track"), str):
            edit["do"] = adapters.mute_or_cut_beside(message.clause_of(edit["track"]), edit["do"])
        out.append(edit)
    return out


def checked(song: Song, asked: str, answer: str) -> Reading:
    """The model's answer, held against the message. No edit lines yet: this needs no project."""
    message, made, open_ = Message(song, asked), list[Made](), list[str]()
    given = adapted(message, answered(answer))
    together = dict[str, set[str]]()
    for one in given:
        if isinstance(one, dict) and isinstance(one.get("track"), str):
            together.setdefault(json.dumps({k: v for k, v in one.items() if k != "track"}, sort_keys=True), set()).add(
                one["track"]
            )
    beside = _firm(message, given)
    for one in given:
        try:
            edit = _shaped(one, song)
            if edit["do"] in ("ask", "cannot"):
                open_.append(_question(message, edit))
                continue
            same = json.dumps({k: v for k, v in one.items() if k != "track"}, sort_keys=True)
            made.append(Made(held(message, edit, together.get(same, set()), beside)))
        except ProjectError as why:
            made.append(Made(one if isinstance(one, dict) else {"do": str(one)}, why=str(why)))
    _by_place(message, made, [str(one["part"]) for one in given if isinstance(one, dict) and "part" in one])
    targets = [_target(one.edit) for one in made]
    for one, target in zip(made, targets, strict=True):
        if not one.why and targets.count(target) > 1:
            one.why = "two edits change the same thing"
    return Reading(made, open_)


def _firm(message: Message, given: Sequence[Any]) -> list[tuple[int, int]]:
    """The places of an answer that the message says by itself, and where a copy or a move goes."""
    out = list[tuple[int, int]]()
    for one in given:
        with contextlib.suppress(ProjectError, TypeError, KeyError):
            edit = _shaped(one, message.song)
            if "bars" not in edit:
                continue
            first, last = edit["bars"]
            message.bars(first, last)
            out.append((first, last))
            if "goal" in edit:
                message.goal(int(edit["goal"]))
                out.append((edit["goal"], edit["goal"] + last - first))
    return out


def _by_place(message: Message, made: list[Made], open_parts: Sequence[str] = ()) -> None:
    """Where the message names a place and an edit has none, the edit would change the whole song. Not where the place
    is said of a part that stays open: "add a tuba in the chorus, and the kick up 1"."""
    for part in open_parts:
        at = message.text.lower().find(plainly(part).lower())
        if at >= 0:
            message.spots = [(a, b) for a, b in message.spots if not at <= a < at + len(plainly(part))]
    for first, last in {
        tuple(one.edit["bars"]) for one in made if "bars" in one.edit and not one.why
    }:  # "for 19 and 20"
        message.spots += [
            m.span() for m in re.finditer(rf"\b{first}\s*(?:-|to|and|through|thru|till|until)\s*{last}\b", message.text)
        ]
    can = [one for one in made if not one.why and "bars?" in EDITS[one.edit["do"]].split() and "bars" not in one.edit]
    some = any("bars" in one.edit for one in made)
    everywhere = message.spots and (not (some or WHOLE_SONG.search(message.text)) or message.opens_with_a_place())
    for one in can:
        if everywhere or message.said_in_a_place(one.edit):
            one.why = "the message names a place, and this edit would change the whole song"
    for k, one in enumerate(made):  # "copy it to bar 63, then pull that copy down 4 dB"
        if (
            any(one is c for c in can)
            and one.edit["do"] != "knob"
            and not one.why
            and not WHOLE_SONG.search(message.text)
        ):
            before = [m.edit for m in made[:k] if m.edit.get("track") == one.edit.get("track")]
            if any(e.get("do") in ("move", "copy") for e in before):
                one.why = f"only where the {before[-1]['do']} is, or the whole song?"


def _question(message: Message, edit: Edit) -> str:
    part = " ".join(edit["part"].split())
    quoted = f": “{part}”" if part and part.lower() in " ".join(message.asked.split()).lower() else ""
    if edit["do"] == "cannot":
        return f"zpkt daw can't do this yet{quoted}"
    return f"{'by how much?' if edit['for'] == 'amount' else 'what is meant?'}{quoted}"


# ---- the edit lines ------------------------------------------------------------------------------------------------------


Knobs = dict[str, dict[str, int]]  # "ValhallaSupermassive (vst2)" -> {"Mix": 0}: the number of each knob


def knob_line(project: Project, edit: Edit, knobs: Knobs) -> str:
    """A knob's new value as an edit line: an envelope of one point."""
    track = project.track(edit["track"])
    device = next((d for d in track["devices"] if d["name"] == edit["device"]), None)
    if device is None:
        raise ProjectError(f"{edit['track']} has no device {edit['device']!r}")
    name = f"{device['name']} ({device['kind']})"
    number = knobs.get(name, {}).get(edit["knob"])
    if number is None:
        raise say.CannotYet(f"zpkt daw doesn't know which parameter of {name} is {edit['knob']!r}")
    if number not in host.PARAMS.get(name, ()):
        raise say.CannotYet(f"zpkt daw can't move {edit['knob']!r} of {name} yet: it was never tried")
    if "to" not in edit or "bars" in edit:
        raise say.CannotYet(
            f"zpkt daw doesn't know where {edit['knob']!r} stands now. Say its new value, for the whole song"
        )
    if not 0 <= edit["to"] <= 100:
        raise Unclear("a knob goes from 0 to 100%")
    return f"{edit['track']}/{edit['device']}.param{number}@ 0:{edit['to'] / 100:g}"


def _all_of_it(edit: Edit, song: Song) -> Edit:
    """A cut with no bars is a cut of the whole song: clips are cut from a bar to a bar."""
    return edit if edit["do"] != "cut" or edit.get("bars") else {**edit, "bars": [1, song.bars]}


def reading(project: Project, song: Song, asked: str, answer: str, knobs: Knobs | None = None) -> Reading:
    """`checked`, and each edit as lines of zpkt daw, one after the other: "copy it, then mute the first one"."""
    out, now = checked(song, asked, answer), project
    for one in out.made:
        if one.why:
            continue
        try:
            if one.edit["do"] == "tempo":
                raise say.CannotYet("zpkt daw cannot change a song's tempo yet")
            made = (
                [knob_line(now, one.edit, knobs or {})]
                if one.edit["do"] == "knob"
                else say.lines(now, [orders.step_of(_all_of_it(one.edit, song))])
            )
            if any(";" in line for line in made):
                raise say.CannotYet("a track with ';' in its name cannot be edited this way")
            if one.edit["do"] != "eq":  # a new EQ changes no fader, and it needs the song's folder
                now = edits.apply(now, made)
            one.lines = made
        except (ProjectError, KeyError, ValueError, IndexError) as why:
            one.why = str(why)
    return out


def understood(
    project: Project,
    asked: str,
    model: Callable[[Any, dict[str, Any]], str],
    song: Song | None = None,
    knobs: Knobs | None = None,
) -> Reading:
    song = song or song_of(project)
    seen = shown(song, asked)
    return reading(project, song, asked, model(messages(seen, asked), schema(seen)), knobs)


def or_nothing(got: Reading) -> list[str]:
    """The lines, when all of the message was understood. For callers that can show no part of it."""
    whys = [*(f"{as_said(one.edit)}: {one.why}" for one in got.refused), *got.open]
    if whys:
        raise Unclear("; ".join(whys))
    if not got.lines:
        raise Unclear("the model found no edit in this")
    return got.lines


def as_said(edit: Edit) -> str:
    """An edit as a person would say it, also one that is broken."""
    with contextlib.suppress(KeyError, TypeError, ValueError):
        if edit["do"] == "knob":
            size = (
                f"{abs(edit['by']):g}% {'up' if edit['by'] > 0 else 'down'}" if "by" in edit else f"at {edit['to']:g}%"
            )
            return f"{edit['track']} {edit['device']} {edit['knob']} {size}"
        return orders.plain(edit)
    return str(edit.get("do", "an edit"))
