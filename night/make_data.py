"""Examples to teach a model several edits from one message (zpkt.daw.say_several). Invented songs, invented words.

    python night/make_data.py --count 4000 --seed 1 --out FILE [--kinds]

The edits are drawn first and the words after them, so the answer is known. Each clause has many wordings, and clauses are
put together the way people do: a place said once for all, "it" and "there", "same for the clap", a number taken back, a
reason that names another track, a vague wish between clear orders. Each line of FILE has "system", "message", "answer"
and "kinds". An example that zpkt's own checks would refuse is left out and counted.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zpkt.daw import say_several as ss

Edit = dict[str, Any]
A, Z = "\x01", "\x02"  # around a part that the answer quotes


# ---- wordings: [a|b|] is one of them ---------------------------------------------------------------------------------------


def pick(r: random.Random, text: str) -> str:
    while "[" in text:
        text = re.sub(r"\[([^\[\]]*)\]", lambda m: r.choice(m[1].split("|")), text)
    return re.sub(r" +", " ", text).replace(" ,", ",").strip()


SMALL = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
         "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]  # fmt: skip
TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
NTH = ["", "first", "second", "third", "fourth", "fifth"]


def spelled(n: float) -> str:
    if n != int(n):
        whole, tenth = int(n), round((n - int(n)) * 10)
        return f"{spelled(whole)} point {SMALL[tenth]}"
    n = int(n)
    if n < 20:
        return SMALL[n]
    if n < 100:
        return TENS[n // 10] + (f" {SMALL[n % 10]}" if n % 10 else "")
    if n < 1000:
        return f"{SMALL[n // 100]} hundred" + (f" and {spelled(n % 100)}" if n % 100 else "")
    return f"{n:g}" if n % 1000 else f"{spelled(n // 1000)} thousand"


# ---- songs ------------------------------------------------------------------------------------------------------------------

DRUMS = ["Kick", "Snare", "Clap", "Hats", "Closed Hat", "Open Hat", "Ride", "Crash", "Shaker", "Toms", "Rim", "Perc", "Tambourine",
         "Congas", "Drum Loop", "Break Loop", "KICK_01", "SNR", "CLP 2", "HH cl", "HH op", "Kick (layer)", "Snare Top", "Cymbals",
         "Kik", "bongos", "Cowbell", "Hat Loop", "808 Kick", "Snaps", "Drums", "Ghost Snare", "Perc 2", "OH L", "Room Mic"]  # fmt: skip
LOWS = ["Bass", "Sub", "808", "Reese", "Bass DI", "Sub Bass", "BASS_02", "Upright", "Bassline", "Moog Bass", "Low Drone", "Synth Bass", "bs growl"]  # fmt: skip
TONES = ["Piano", "Pad", "Pads", "Lead", "Pluck", "Strings", "Organ", "Rhodes", "Arp", "Synth", "Chords", "Stabs", "Brass", "Flute", "Choir",
         "Guitar", "Acoustic Gtr", "E Gtr 1", "E Gtr 2", "Keys", "Bells", "Marimba", "Cello", "Violins", "Horns", "Texture", "Atmos", "Drone",
         "Wurli", "Lead Synth", "Supersaw", "Harp", "gtr dbl", "PNO", "PAD warm", "Mellotron", "Celesta", "Clav", "Riff", "Juno", "Vibes"]  # fmt: skip
VOICES = ["Vocal", "Lead Vox", "Vox", "Backing Vox", "BVs", "Harmony", "Ad Libs", "Vocal Chop", "Vox Double", "Rap", "Hook Vox", "Whisper", "LV comp"]  # fmt: skip
EXTRAS = ["Riser", "Impact", "Noise", "FX", "Sweep", "Vinyl", "Sample", "Foley", "Downlifter", "Rain", "Field Rec", "Siren", "Reverse Cym"]  # fmt: skip
RETURNS = ["Reverb", "Delay", "Plate", "Hall", "Room", "Echo", "Verb Long", "A-Reverb", "B-Delay", "Dub Delay", "Spring", "Chorus Bus", "Big Verb", "Slap", "Short Verb"]  # fmt: skip
FORMS = [
    ["Intro", "Verse 1", "Chorus 1", "Verse 2", "Chorus 2", "Bridge", "Chorus 3", "Outro"], ["Intro", "Verse", "Chorus", "Outro"],
    ["Intro", "Build", "Drop", "Break", "Build 2", "Drop 2", "Outro"], ["Intro", "Groove", "Breakdown", "Drop", "Outro"],
    ["Verse 1", "Pre-Chorus", "Chorus", "Verse 2", "Solo", "Outro"], ["Intro", "Hook 1", "Verse 1", "Hook 2", "Verse 2", "Hook 3"],
    ["Theme", "Tension", "Climax", "Resolve"], ["Intro", "First Drop", "Break", "Second Drop", "Outro"], ["Part A", "Part B", "Coda"],
    ["Intro", "Verse", "Hook", "Bridge", "Hook 2", "Ending"], ["Opening", "Build", "Peak", "Comedown"], [],
    ["Intro", "Drop 1", "Mid", "Drop 2", "Drop 3", "Outro"], ["Verse", "Chorus", "Interlude", "Ending"], ["Intro", "Verse", "Lift", "Chorus", "Breakdown", "Tag"],
]  # fmt: skip
DEVICES = {
    "Auto Filter": ["Frequency", "Resonance"], "Saturator": ["Drive", "Dry/Wet"], "Echo": ["Feedback", "Dry/Wet"], "Chorus": ["Rate", "Amount"],
    "Reverb": ["Decay", "Dry/Wet"], "Phaser": ["Rate", "Feedback"], "FlexVerb": ["Mix", "Decay"], "Decapitator": ["Drive", "Mix"],
    "Utility": ["Width"], "Drum Buss": ["Drive", "Boom", "Crunch"], "Valhalla": ["Mix", "Decay"], "Tremolo": ["Rate", "Depth"],
    "Filter": ["Cutoff", "Resonance"], "Tape": ["Drive", "Wow"], "Redux": ["Rate", "Dry/Wet"], "Serum": ["Cutoff", "Detune"],
}  # fmt: skip


def make_song(r: random.Random) -> ss.Song:
    n = r.choice([4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15])
    names = r.sample(DRUMS, min(len(DRUMS), max(1, round(n * r.uniform(0.2, 0.5))))) + r.sample(
        LOWS, r.choice([1, 1, 2])
    )
    names += r.sample(VOICES, r.choice([0, 1, 1, 2, 3])) + r.sample(EXTRAS, r.choice([0, 0, 1, 2]))
    names += r.sample(TONES, max(1, n - len(names)))
    if r.random() < 0.12:
        names = [x.upper() for x in names]
    elif r.random() < 0.1:
        names = [x.lower() for x in names]
    elif r.random() < 0.08:
        names = [f"{k:02d} {x}" for k, x in enumerate(names, 1)]
    names = list(dict.fromkeys(names))
    returns = r.sample(RETURNS, r.choice([0, 1, 1, 2, 2, 3, 4]))
    form, sections, bar = r.choice(FORMS), dict[str, tuple[int, int]](), 1
    odd = r.random() < 0.3
    for name in form:
        size = (
            r.choice([4, 8, 8, 8, 16, 16, 16, 24, 32])
            if not odd
            else r.choice([3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 18, 20])
        )
        sections[name] = (bar, bar + size - 1)
        bar += size
    bars = bar - 1 if form else r.choice([16, 32, 40, 64, 80, 96, 128])
    devices = dict[str, dict[str, list[str]]]()
    if r.random() < 0.7:
        for track in r.sample(names, min(len(names), r.choice([1, 2, 3]))):
            devices[track] = {d: DEVICES[d] for d in r.sample(sorted(DEVICES), r.choice([1, 1, 2]))}
        devices = {t: devices[t] for t in names if t in devices}
    return ss.Song([*names, "Main"], returns, bars, sections, devices)


# ---- how people name a track, a place and a number -----------------------------------------------------------------------------

PLURAL = re.compile(r"(?:s|vox|cl|op|keys|percussion)$", re.I)
CALLED = {
    "kick_01": ["kick"], "kik": ["kick"], "snr": ["snare"], "clp 2": ["clap"], "hh cl": ["closed hats", "closed hat"], "hh op": ["open hats", "open hat"],
    "closed hat": ["closed hats"], "open hat": ["open hats"], "hats": ["hihats", "hi-hats", "hat"], "bass_02": ["bass"], "bass di": ["bass", "DI bass"],
    "bassline": ["bass"], "acoustic gtr": ["acoustic guitar", "acoustic"], "pno": ["piano"], "pad warm": ["warm pad", "pad"], "vox": ["vocal", "vocals", "voice"],
    "lead vox": ["lead vocal", "lead vocals"], "backing vox": ["backing vocals", "backings"], "bvs": ["backing vocals"], "vocal": ["vocals", "vox", "voice"],
    "vocal chop": ["vocal chops", "vox chop"], "gtr dbl": ["guitar double"], "e gtr 1": ["guitar 1"], "e gtr 2": ["guitar 2"], "strings": ["string section"],
    "vox double": ["vocal double", "doubles"], "ad libs": ["adlibs"], "perc": ["percussion"], "cymbals": ["cymbal"], "rhodes": ["rhodes"], "pads": ["pad"],
    "reverb": ["verb", "reverb"], "a-reverb": ["reverb", "verb"], "b-delay": ["delay"], "verb long": ["long verb", "long reverb"], "big verb": ["big reverb"],
    "short verb": ["short reverb"], "supersaw": ["supersaws"], "drum loop": ["drum loop"], "stabs": ["stab"], "reverse cym": ["reverse cymbal"],
    "bs growl": ["growl"], "snare top": ["snare"], "tambourine": ["tamb"],
}  # fmt: skip
MASTERS = [
    "master",
    "master",
    "mix bus",
    "master bus",
    "whole mix",
    "master fader",
    "stereo out",
    "main out",
    "master channel",
]


@dataclass
class Place:
    bars: list[int]
    whole: str  # "the last 4 bars of the drop", or "" when it only stands with its preposition
    said: str  # "in the last 4 bars of the drop"
    kind: str


class Maker:
    def __init__(self, r: random.Random) -> None:
        self.r, self.song = r, make_song(r)
        self.wordy = r.random() < 0.3  # numbers in words
        self.brief = r.random() < 0.35  # leaves "dB" and "the" out
        self.tracks = [t for t in self.song.tracks if t != "Main"]
        self.kinds = set[str]()
        self.used = dict[str, str]()

    def one(self, *of: str) -> str:
        return pick(self.r, self.r.choice(of))

    def glue(self, *of: str) -> str:
        """What stands between two clauses, with its blanks."""
        return self.r.choice(of)

    # -- names

    def name(self, track: str) -> str:
        """The same track is mostly called the same in one message."""
        if track in self.used and self.r.random() < 0.8:
            return self.used[track]
        r = self.r
        if track == "Main":
            self.kinds.add("master")
            out = r.choice(MASTERS)
        else:
            bare = re.sub(r"^\d\d ", "", track)
            others = CALLED.get(bare.lower(), [])
            out = r.choice(others) if others and r.random() < 0.5 else bare if r.random() < 0.35 else bare.lower()
            if bare.isupper() and r.random() < 0.6:
                out = out.lower()
        self.used[track] = out
        return out

    def the(self, track: str) -> str:
        name = self.name(track)
        if track != "Main" and ((self.brief and self.r.random() < 0.7) or self.r.random() < 0.08):
            return name
        return f"{'my' if self.r.random() < 0.03 and track != 'Main' else 'the'} {name}"

    def section(self, name: str) -> str:
        r = self.r
        base, number = (m[1], int(m[2])) if (m := re.match(r"(.+?) (\d)$", name)) else (name, 0)
        alike = [s for s in self.song.sections if re.sub(r" \d$", "", s) == base]
        if m := re.match(r"(First|Second) (.+)", name):
            return r.choice(
                [f"the {name.lower()}", f"{m[2].lower()} {1 if m[1] == 'First' else 2}", f"the {name.lower()}"]
            )
        if name.startswith("Part"):
            return r.choice([name, name.lower(), f"the {name[-1]} part"])
        low = base.lower()
        if len(alike) > 1:
            number = number or 1
            forms = [
                f"{low} {number}",
                f"{low} {number}",
                f"the {NTH[number]} {low}",
                f"the {NTH[number]} {low}",
                f"{low} {spelled(number)}",
            ]
            if name == alike[-1]:
                forms += [f"the last {low}", f"the final {low}"]
            return r.choice(forms)
        if number:
            return r.choice([f"{low} {number}", f"{low} {spelled(number)}"])
        return low if self.brief and r.random() < 0.3 else f"the {low}"

    def count(self, n: int) -> str:
        return spelled(n) if self.wordy or self.r.random() < 0.35 else str(n)

    def place(self, not_these: list[list[int]] | None = None) -> Place:
        r, song = self.r, self.song
        for _ in range(50):
            out = self._place()
            if (
                1 <= out.bars[0] <= out.bars[1] <= song.bars
                and out.bars != [1, song.bars]
                and out.bars not in (not_these or [])
            ):
                self.kinds.add(out.kind)
                return out
        b = r.randint(1, song.bars - 1)
        return Place([b, b], f"bar {b}", f"in bar {b}", "bars")

    def _place(self) -> Place:
        r, song = self.r, self.song
        how = r.choice(["whole"] * 6 + ["last"] * 4 + ["first"] * 2 + ["half"] * 3 + ["bars"] * 4 + ["bar", "onebar", "before", "before", "on", "on", "sofar",
                        "span", "start", "end", "after"])  # fmt: skip
        if not song.sections and how not in ("bars", "bar", "start", "end"):
            how = r.choice(["bars", "bar", "start", "end", "on", "sofar"])
        names = list(song.sections)
        name = r.choice(names) if names else ""
        a, b = song.sections.get(name, (1, song.bars))
        size, sec = b - a + 1, self.section(name) if name else ""
        k = r.choice([1, 2, 2, 3, 4, 4, 4, 6, 8])

        def bars_of(n: int) -> str:
            return f"{self.count(n)} bars" if n > 1 else "bar"

        def put(first: int, last: int, whole: str, kind: str, before: str = "[in|in|for|during|over|on]") -> Place:
            return Place([first, last], whole, f"{pick(r, before)} {whole}", kind)

        if how == "whole":
            return put(a, b, sec, "section", "[in|in|in|during|for|through|throughout|all through|over]")
        if how == "last" and k < size:
            return put(b - k + 1, b, f"the {r.choice(['last', 'last', 'final'])} {bars_of(k)} of {sec}", "worked out")
        if how == "first" and k < size:
            return put(
                a, a + k - 1, f"the {r.choice(['first', 'first', 'opening'])} {bars_of(k)} of {sec}", "worked out"
            )
        if how == "half" and size % 2 == 0:
            late = r.random() < 0.55
            return put(a + size // 2 if late else a, b if late else a + size // 2 - 1,
                       f"the {r.choice(['second', 'second', 'last', 'back']) if late else 'first'} half of {sec}", "worked out")  # fmt: skip
        if how == "before" and a > k:
            text = f"the {bars_of(k)} {pick(r, '[before|before|right before|leading into|leading up to|just before]')} {sec}"
            return put(a - k, a - 1, text, "worked out")
        if how == "onebar" and name:
            late = r.random() < 0.6
            return put(
                b if late else a, b if late else a, f"the {'last' if late else 'first'} bar of {sec}", "worked out"
            )
        if how == "span" and len(names) > 1:
            i = r.randrange(len(names) - 1)
            j = r.randrange(i + 1, min(len(names), i + 3))
            one, two = self.section(names[i]), self.section(names[j])
            if j == i + 1 and r.random() < 0.5:
                return put(
                    song.sections[names[i]][0],
                    song.sections[names[j]][1],
                    f"{one} and {two}",
                    "span",
                    "[in|for|during|through|over]",
                )
            text = f"from {one} {pick(r, '[through|to the end of|right through]')} {two}"
            return Place([song.sections[names[i]][0], song.sections[names[j]][1]], "", text, "span")
        if how == "on":
            if name and r.random() < 0.65:
                return Place(
                    [a, song.bars],
                    "",
                    pick(r, f"from {sec} [on|onwards|to the end|on out|till the end of the song]"),
                    "to the end",
                )
            n = r.randint(2, song.bars)
            return Place(
                [n, song.bars], "", pick(r, f"from bar {n} [on|onwards|to the end|till the end]"), "to the end"
            )
        if how == "after" and b < song.bars:
            return Place(
                [b + 1, song.bars], "", pick(r, f"[after|once we're past|everywhere after] {sec}"), "to the end"
            )
        if how == "sofar":
            if name and a > 1 and r.random() < 0.6:
                return Place([1, a - 1], "", pick(r, f"[until|till|up to|up until|before] {sec}"), "from the start")
            n = r.choice([4, 8, 12, 16, 20, 24])
            return Place([1, n], "", pick(r, f"[until|up to|till] [the end of |]bar {n}"), "from the start")
        if how == "start" and k > 1:
            return put(1, k, pick(r, f"the first {self.count(k)} bars[| of the song| of the track]"), "from the start")
        if how == "end" and k > 1:
            return put(
                song.bars - k + 1,
                song.bars,
                pick(r, f"the [last|final] {self.count(k)} bars [of the song|of the track|of the tune]"),
                "worked out",
            )
        n = r.randint(1, song.bars)
        if how == "bar":
            return put(n, n, f"bar {self.count(n) if n < 100 else n}", "bars", "[in|on|for|just for|only in]")
        m = min(song.bars, n + r.choice([1, 2, 3, 3, 4, 7, 7, 7, 8, 15, 15, 11, 23]))
        if m == n:
            return put(n, n, f"bar {n}", "bars", "[in|on|for]")
        one, two = (self.count(n), self.count(m)) if self.wordy and m < 100 else (str(n), str(m))
        text = self.one(f"bars {one} to {two}", f"bars {one} to {two}", f"bars {n}-{m}", f"bars {one} through {two}", f"bar {one} to {two}",
                        *([f"bars {one} and {two}"] if m == n + 1 else []))  # fmt: skip
        if r.random() < 0.25:
            return Place([n, m], "", self.one(f"from bar {one} to [bar |]{two}", f"between bars {one} and {two}", f"from {one} to {two}",
                         f"from bar {one} through [bar |]{two}", f"bars {n}-{m}"), "bars")  # fmt: skip
        return put(n, m, text, "bars")

    # -- numbers

    def db(self, n: float, bare: bool = False) -> str:
        """A size without its sign. `bare`: may stand without "dB"."""
        r = self.r
        if self.wordy and n == int(n) + 0.5 and r.random() < 0.6:
            whole = int(n)
            text = (
                "half a dB"
                if not whole
                else r.choice([f"{spelled(whole)} and a half dB", f"{spelled(whole)} and a half"])
            )
            self.kinds.add("words")
            return text
        words = self.wordy and r.random() < 0.8
        size = spelled(n) if words else f"{n:g}"
        if words:
            self.kinds.add("words")
        if n == 1 and r.random() < 0.2 and not bare:
            return "a dB"
        if bare and r.random() < (0.75 if self.brief else 0.4):
            return size
        return f"{size}{r.choice([' dB', ' dB', 'dB', ' db', 'db', ' decibels' if words else ' dB']) if not words else r.choice([' dB', ' db', ' decibels'])}"

    def fixed(self, by: float, say_it: Any) -> str:
        """The number, now and then after one that is taken back."""
        text = str(say_it(abs(by)))
        if self.r.random() < 0.1 and abs(by) >= 1:
            other = self.r.choice([n for n in (1, 2, 3, 4, 5, 6) if n != abs(by)])
            self.kinds.add("correction")
            back = self.one(
                "no, [make that |make it |]",
                "sorry, ",
                "wait, [no, |]",
                "actually [make that |make it |]",
                "nah, ",
                "no wait, ",
                "hmm, [make it |actually ]",
                "I mean ",
                "scratch that, ",
            )
            return f"{say_it(other)}, {back}{text}"
        return text

    def signed(self, v: float) -> str:
        """A new value: "-12", "minus twelve dB"."""
        size = self.db(abs(v), bare=True)
        if v == 0:
            return self.one("0", "zero", "0 dB", "0 dB")
        return (
            f"{self.one('minus ', 'minus ') if self.wordy or self.r.random() < 0.15 else '-'}{size}"
            if v < 0
            else f"{self.one('+', '', 'plus ')}{size}"
        )


# ---- one edit in words. ("do" sentence, "track first" sentence, what is left of it after "the bass:") -----------------------
# {t}: the track, {T}: the bare name, {n}: the number, {r}: the return, ~ : a verb's s for one thing

DOWN = {
    "do": ["[turn|bring|pull|take|knock|drop|dial] {t} down [by |]{n}", "turn down {t} [by |]{n}", "take {n} off {t}", "lower {t} by {n}", "[shave|knock|pull|trim] {n} off {t}",
           "[duck|cut|drop|reduce|push] {t} {n+down}", "make {t} {n} quieter", "ease {t} back {n}", "back {t} off [by |]{n}", "pull {t} back [by |]{n}", "get {t} down {n}",
           "put {t} {n} lower", "tuck {t} in {n} lower"],
    "name": ["{t} down {n}", "{t} down by {n}", "{t} {n} down", "{t} {n} quieter", "{t} -{b}", "{t} minus {b}", "{t} need~ to come down [by |]{n}", "{t} should be {n} quieter",
             "{t} can come down {n}", "{t} could lose {n}", "{t} {n} lower", "{t} ~is {n} too loud", "{t} want~ to be {n} quieter", "I want {t} {n} quieter", "I'd like {t} {n} lower",
             "can {t} go down {n}"],
    "rest": ["down {n}", "{n} down", "{n} quieter", "-{b}", "{n} off", "down by {n}", "level down {n}", "volume down {n}"],
}  # fmt: skip
UP = {
    "do": ["[turn|bring|push|nudge|crank|bump|pull] {t} up [by |]{n}", "turn up {t} [by |]{n}", "[lift|raise|boost] {t} [by |]{n}", "give {t} {n} more", "make {t} {n} louder",
           "add {n} to {t}", "get {t} up {n}", "put {t} {n} higher", "push {t} {n} hotter"],
    "name": ["{t} up {n}", "{t} up by {n}", "{t} {n} up", "{t} {n} louder", "{t} +{b}", "{t} plus {b}", "{t} need~ to go up {n}", "{t} should be {n} louder", "{t} need~ {n} more",
             "{t} can go up {n}", "{t} could use another {n}", "I want {t} {n} louder", "I'd like {t} {n} hotter", "{t} ~is {n} too quiet"],
    "rest": ["up {n}", "{n} up", "{n} louder", "+{b}", "up by {n}", "level up {n}", "another {n}"],
}  # fmt: skip
TO = {
    "do": ["[set|put|bring|get] {t} [to|at] {v}", "[set|put] {t}'s [level|volume|fader] [to|at] {v}", "make {t} sit at {v}", "[turn|pull|take|bring] {t} down to {v-}", "park {t} at {v}",
           "leave {t} at {v}", "drop {t} to {v-}"],
    "name": ["{t} [to|at] {v}", "{t} should [be|sit] at {v}", "I want {t} at {v}", "{t} level at {v}", "{t} fader to {v}", "{t} go~ to {v}"],
    "rest": ["to {v}", "level at {v}", "at {v}", "fader at {v}"],
}  # fmt: skip
PAN = {
    "do": ["pan {t} {f}", "pan {t} {f}", "[move|push|shift|put|nudge|throw|slide] {t} {f}", "pan {t} over {f}", "set {t}'s pan to {f}", "[put|place] {t} at {f}", "pan {t} {f}"],
    "name": ["{t} {f}", "{t} panned {f}", "I want {t} {f}", "{t} go~ {f}", "{t} pan {f}", "{t} should be {f}"],
    "rest": ["{f}", "pan {f}", "panned {f}", "pan it {f}"],
}  # fmt: skip
SEND_UP = {
    "do": ["send [|a bit more, ]{n} more of {t} to {r}", "turn {t}'s {R} send up {n}", "[push|raise|bump] {t}'s send to {r} [up |]by {n}", "give {t} {n} more {R}", "send {t} {n} hotter to {r}",
           "add {n} of {R} on {t}", "bring up the {R} send on {t} by {n}", "send {t} to {r} {n} louder"],
    "name": ["{t} {R} send up {n}", "{t} {n} more into {r}", "{t} {R} send +{b}", "{t} need~ {n} more {R}", "{t} send to {r} up {n}", "I want {n} more {R} on {t}"],
    "rest": ["{R} send up {n}", "{n} more {R}", "{R} +{b}", "send to {r} up {n}"],
}  # fmt: skip
SEND_DOWN = {
    "do": ["turn {t}'s {R} send down {n}", "[pull|bring] {t}'s send to {r} [down|back] [by |]{n}", "send {n} less of {t} to {r}", "take {n} off {t}'s {R} send", "[lower|cut|drop] the {R} send on {t} by {n}",
           "send {t} {n} less to {r}", "give {t} {n} less {R}"],
    "name": ["{t} {R} send down {n}", "{t} {n} less {R}", "{t} send to {r} down {n}", "{t} need~ {n} less {R}", "{t} {n} less into {r}"],
    "rest": ["{R} send down {n}", "{n} less {R}", "send to {r} down {n}"],
}  # fmt: skip
SEND_TO = {
    "do": ["send {t} to {r} at {v}", "set {t}'s {R} send [to|at] {v}", "put {t} in {r} at {v}", "[set|put] the {R} send on {t} [to|at] {v}", "route {t} to {r} at {v}", "send {t} into {r} at {v}"],
    "name": ["{t} {R} send [to|at] {v}", "{t} to {r} at {v}", "{t} into {r} at {v}", "{t} send to {r} at {v}"],
    "rest": ["{R} send at {v}", "to {r} at {v}", "send to {r} at {v}", "into {r} at {v}"],
}  # fmt: skip
SEND_OFF = {
    "do": ["take {t} [off|out of] {r}", "[kill|drop|turn off|mute|cut] {t}'s {R} send", "no {R} on {t}", "[kill|turn off] the {R} send on {t}", "stop sending {t} to {r}", "keep {t} out of {r}", "remove the {R} send from {t}",
           "don't send {t} to {r} [at all|any more|anymore]"],
    "name": ["{t} [off|out of] {r}", "{t} without {r}", "{t} {R} send off", "{t} with no {R}"],
    "rest": ["no {R}", "{R} send off", "off {r}", "out of {r}", "no {R} at all"],
}  # fmt: skip
HP = {
    "do": ["high-pass {t} at {h}", "[highpass|high pass|hp|HPF] {t} [at|around] {h}", "[cut|roll off|filter out|lose|take out] everything below {h} on {t}", "cut the lows [under|below] {h} on {t}",
           "put a [high-pass|high pass|low cut|low-cut|hpf] on {t} at {h}", "roll {t} off below {h}", "clean up {t} under {h} with a high pass", "[get rid of|take out] everything under {h} [on|in] {t}"],
    "name": ["{t} [high-pass|high pass|hp|HPF|low cut] at {h}", "{t} want~ a high-pass at {h}", "{t} need~ a [low cut|high-pass] at {h}", "{t}: [hp|high-pass|low cut] {h}", "{t} high-passed at {h}"],
    "rest": ["[high-pass|high pass|hp|low cut|HPF] at {h}", "hp {h}", "[cut|roll off] everything below {h}", "low cut at {h}"],
}  # fmt: skip
LP = {
    "do": ["low-pass {t} at {h}", "[lowpass|low pass|lp|LPF] {t} [at|around] {h}", "[cut|roll off|filter out] everything above {h} on {t}", "[take|roll] the top off {t} above {h}",
           "put a [low-pass|low pass|high cut|high-cut|lpf] on {t} at {h}", "cut the highs [over|above] {h} on {t}"],
    "name": ["{t} [low-pass|low pass|lp|LPF|high cut] at {h}", "{t} need~ a [high cut|low-pass] at {h}", "{t}: [lp|low-pass|high cut] {h}", "{t} low-passed at {h}"],
    "rest": ["[low-pass|low pass|lp|high cut|LPF] at {h}", "lp {h}", "[cut|roll off] everything above {h}"],
}  # fmt: skip
BELL_UP = {
    "do": ["boost {t} [by |]{n} at {h}", "add {n} at {h} [on|to] {t}", "give {t} {n} [more |]at {h}", "bump {t} up {n} at {h}", "lift {h} on {t} by {n}", "[boost|raise] {h} by {n} on {t}", "EQ {t}, plus {b} at {h}"],
    "name": ["{t} +{b} at {h}", "{t} up {n} at {h}", "{t} need~ {n} more at {h}", "{t} want~ a {n} [bump|boost] at {h}", "{t}: {n} up at {h}"],
    "rest": ["+{b} at {h}", "a {n} boost at {h}", "{n} up at {h}", "boost {h} by {n}", "up {n} at {h}"],
}  # fmt: skip
BELL_DOWN = {
    "do": ["cut {t} [by |]{n} at {h}", "[take|scoop|pull|carve] {n} out of {t} at {h}", "[take|pull|scoop] {n} out at {h} on {t}", "dip {t} {n} at {h}", "[cut|lower|dip|notch] {h} by {n} on {t}", "take {t} down {n} at {h}", "EQ {t}, minus {b} at {h}",
           "[tame|duck] {t} at {h} by {n}"],
    "name": ["{t} -{b} at {h}", "{t} down {n} at {h}", "{t} need~ {n} less at {h}", "{t} want~ a {n} [dip|cut] at {h}", "{t}: {n} out at {h}"],
    "rest": ["-{b} at {h}", "a {n} [dip|cut] at {h}", "{n} out at {h}", "cut {h} by {n}", "{n} less at {h}"],
}  # fmt: skip
SHELF = {
    "do": ["[put|do|add] a {w} shelf at {h} on {t}, {m}", "{w} shelf on {t} at {h}, {m}", "{w} shelf on {t}, {h}, {m}"],
    "name": ["{t}: {w} shelf at {h}, {m}", "{t} {w} shelf {m} at {h}", "{t} get~ a {w} shelf at {h}, {m}"],
    "rest": ["{w} shelf at {h}, {m}", "{w} shelf {m} at {h}", "a {w} shelf {m} at {h}"],
}  # fmt: skip
MUTE = {
    "do": ["mute {t}", "mute {t}", "drop {t}", "lose {t}", "kill {t}", "take {t} out", "take out {t}", "[silence|ditch|axe] {t}", "no {T}", "cut {t}", "pull {t} [out|entirely|completely]", "get rid of {t}", "switch {t} off",
           "turn {t} off", "turn off {t}", "have {t} drop out", "leave {t} out", "drop {t} out", "let {t} drop out", "yank {t}", "make {t} go away", "stop {t}", "I don't want {t}", "lose {t} completely", "go without {t}", "have no {T}"],
    "name": ["{t} out", "{t} [muted|off|gone|silent]", "{t} drop~ out", "{t} should [drop out|go|be gone|be silent|not play]", "{t} can go", "{t} mute", "I want {t} [out|gone|muted]", "{t} shouldn't [play|be there]", "{t} need~ to go"],
    "rest": ["mute", "muted", "out", "off", "gone"],
}  # fmt: skip
UNMUTE = {
    "do": ["unmute {t}", "bring {t} back [in|]", "bring back {t}", "put {t} back in", "[turn|switch] {t} back on", "let {t} back in", "have {t} come back [in|]", "get {t} back in", "un-mute {t}", "I want {t} back"],
    "name": ["{t} back in", "{t} come~ back [in|]", "{t} unmuted", "{t} on again", "{t} back", "{t} should come back [in|]", "{t} can come back in"],
    "rest": ["unmute", "back in", "unmuted", "back on"],
}  # fmt: skip
CUT = {  # what is on the track goes
    "do": ["delete {t}'s [clips|notes]", "delete the {T} [clips|clip|notes]", "erase the {T} [clips|notes|part]", "[clear|remove] the {T} [clips|notes]", "wipe the {T} clips", "cut the {T} clips", "delete everything on {t}", "remove {t}'s clips"],
    "name": ["{t} clips deleted", "{t} clips [gone|out]", "{t} clips can go"],
    "rest": ["delete the clips", "clips deleted", "remove the clips"],
}  # fmt: skip
FADE_IN = {
    "do": ["fade {t} in", "fade in {t}", "bring {t} in [slowly|gradually] from [nothing|silence]", "have {t} fade in", "let {t} fade in"],
    "name": ["{t} fade~ in", "{t} fading in", "{t} should fade in", "{t} [slowly|gradually] fade~ in", "{t} fade in"], "rest": ["fade in", "fades in", "fade it in"],
}  # fmt: skip
FADE_OUT = {
    "do": ["fade {t} out", "fade out {t}", "fade {t} [to nothing|to silence|away]", "have {t} fade out", "let {t} fade away", "let {t} fade out"],
    "name": ["{t} fade~ out", "{t} fading out", "{t} should fade out", "{t} fade~ [away|to nothing|to silence]", "{t} fade out"], "rest": ["fade out", "fades out", "fade it out"],
}  # fmt: skip
FADE = {
    "do": ["fade {t} from {v1} to {v2}", "ramp {t} from {v1} to {v2}", "[ride|automate] {t} from {v1} to {v2}", "[slowly|gradually] bring {t} from {v1} to {v2}", "have {t} go from {v1} to {v2}"],
    "name": ["{t} from {v1} to {v2}", "{t} fade~ from {v1} to {v2}", "{t} go~ from {v1} to {v2}", "{t} fader from {v1} to {v2}"], "rest": ["from {v1} to {v2}", "fade from {v1} to {v2}"],
}  # fmt: skip
FADE_TO = {
    "do": ["fade {t} [down |]to {v2}", "[slowly|gradually] take {t} to {v2}", "ramp {t} to {v2}", "fade {t} to {v2}", "have {t} fade to {v2}"],
    "name": ["{t} fade~ to {v2}", "{t} fading to {v2}", "{t} ramp~ to {v2}"], "rest": ["fade to {v2}", "fades to {v2}"],
}  # fmt: skip
FADE_PAN = {
    "do": ["[sweep|pan|slide|move|swing|drift] {t} from {p1} to {p2}", "have {t} [move|drift|pan] from {p1} to {p2}", "automate {t}'s pan from {p1} to {p2}"],
    "name": ["{t} pan~ from {p1} to {p2}", "{t} go~ from {p1} to {p2}", "{t} drifting from {p1} to {p2}"], "rest": ["pan from {p1} to {p2}", "from {p1} to {p2}"],
}  # fmt: skip
COPY = {
    "do": ["copy {t} from {w} to {g}", "copy {t} [in|from] {w} [over |]to {g}", "duplicate {t} from {w} [at|to] {g}", "take {t} from {w} and [paste|copy|repeat] it at {g}", "repeat {t} from {w} at {g}", "paste {t} from {w} at {g} too",
           "copy what {t} play~ in {w} to {g}", "have {t} from {w} play again at {g}", "copy {w} of {t} to {g}"],
    "name": ["{t} from {w}, copy it to {g}", "{t} from {w} again at {g}", "I want {t} from {w} at {g} too"], "rest": ["copy {w} to {g}", "{w} copied to {g}"],
}  # fmt: skip
MOVE = {
    "do": ["move {t} from {w} to {g}", "move {t} in {w} so it starts at {g}", "shift {t} from {w} to {g}", "move {w} of {t} to {g}", "take {t} from {w} and move it to {g}", "push {t} from {w} to {g}"],
    "name": ["{t} from {w} should start at {g} instead", "{t} from {w} moved to {g}", "I want {t} from {w} to start at {g} instead"], "rest": ["move {w} to {g}", "{w} moved to {g}"],
}  # fmt: skip
KNOB_TO = {
    "do": ["set the {k} on {t}'s {d} to {c}", "[set|put|turn] {t}'s {d} {k} [to|at] {c}", "[set|put|turn|bring] the {d} {k} on {t} to {c}", "[turn|set] the {k} of the {d} on {t} to {c}"],
    "name": ["{t} {d} {k} [to|at] {c}", "{t}'s {d}, {k} at {c}", "{t}: {d} {k} {c}", "{d} {k} on {t} to {c}"], "rest": ["{d} {k} to {c}", "{k} on the {d} at {c}", "{d} {k} at {c}"],
}  # fmt: skip
KNOB_UP = {
    "do": ["[turn|bring|push|open] the {d} {k} on {t} up [by |]{c}", "turn up the {k} on {t}'s {d} [by |]{c}", "[raise|bump|increase] {t}'s {d} {k} by {c}", "give {t}'s {d} {c} more {k}"],
    "name": ["{t} {d} {k} up {c}", "{t}: {c} more {k} on the {d}", "{d} {k} on {t} up {c}"], "rest": ["{d} {k} up {c}", "{c} more {k} on the {d}"],
}  # fmt: skip
KNOB_DOWN = {
    "do": ["[turn|bring|pull] the {d} {k} on {t} down [by |]{c}", "turn down the {k} on {t}'s {d} [by |]{c}", "[lower|reduce|cut] {t}'s {d} {k} by {c}", "take {c} off {t}'s {d} {k}"],
    "name": ["{t} {d} {k} down {c}", "{t}: {c} less {k} on the {d}", "{d} {k} on {t} down {c}"], "rest": ["{d} {k} down {c}", "{c} less {k} on the {d}"],
}  # fmt: skip

VAGUE = {  # no number: how much? {p} is what is quoted
    "do": ["[turn|bring|push] {t} up [a bit|a touch|a little|slightly|a tad|some more|]", "[turn|pull|bring] {t} down [a bit|a touch|a little|slightly|a tad|]", "make {t} [a bit |a little |a touch |way |much |][louder|quieter]",
           "pan {t} [|a bit |slightly |a little ][left|right|to the left|to the right]", "give {t} a [little|small|slight] boost", "[tuck|pull] {t} back [a bit|a little|slightly]", "push {t} further [left|right]"],
    "name": ["{t} [a bit|a touch|slightly|a little|way|much|] [louder|quieter]", "{t} need~ to be [louder|quieter|a bit louder|a bit quieter]", "{t} should come [up|down] [a bit|a little|a touch|some]", "a bit [more|less] {T}", "less {T}", "more {T}",
             "{t} ~is too [loud|quiet]", "{t} [up|down] [a bit|a touch|a hair|slightly|a little]"],
}  # fmt: skip
VAGUE_SEND = ["more {R} on {t}", "[a bit|a little|slightly] more {R} on {t}", "less {R} on {t}", "send [more|less] of {t} to {r}", "a touch less {R} on {t}", "put some {R} on {t}", "give {t} some {R}", "drown {t} in {r}", "{t} need~ [more|some|less] {R}"]  # fmt: skip
VAGUE_EQ = ["[take|cut] some low end [out of|from] {t}", "{t} need~ some top end", "[cut|tame] the harshness [on|in] {t}", "brighten {t} up", "make {t} [warmer|brighter|darker|less boomy|less muddy|thinner|fatter]", "clean up the low mids on {t}", "add some air to {t}", "EQ {t} a little"]  # fmt: skip
GOALS = ["make {s} hit harder", "make {s} feel bigger", "give {s} more energy", "make it [groove|swing|breathe|pop] more", "make the whole thing [sound more professional|warmer|punchier|feel less static]", "glue the drums together", "make {s} more exciting", "it needs more [life|movement|tension|space|vibe|contrast]",
         "make {s} less busy", "clean up the mix", "get {t} to sit better in the mix", "make {t} [cut through|sit better|sound huge|feel more alive|less boring|more interesting]", "make room for {t}", "tighten up {s}", "make {s} flow better into {s2}", "do something about {s}, it's [boring|flat|messy]",
         "build more tension into {s}", "balance the drums", "make it sound like a [club|radio|proper] track", "sort out the low end", "give {t} its own space", "make {t} and {t2} work together", "make {s} more [emotional|intimate|aggressive|dreamy|hypnotic]", "fix the mix in {s}"]  # fmt: skip
CANNOT = ["add a [riser|crash|sweep|new pad|tambourine|counter melody|snare roll|shaker|vocal chop] [before|in|to] {s}", "write a [new |][bassline|melody|drum fill|chord progression|hook] for {s}", "[put|add|stick] a [compressor|limiter|distortion|chorus|flanger|bitcrusher|de-esser|gate|vocoder] on {t}", "sidechain {t} to {t2}",
          "duck {t} [when|whenever] {t2} hit~~", "transpose {t} [up|down] [a fifth|an octave|two semitones|a tone]", "[change|swap] the {T} sample [for something darker|]", "make {s} [eight bars|4 bars|twice as] [longer|long]", "quantize {t}", "humanize {t}", "reverse {t}", "[time-stretch|chop up|resample] {t}",
          "change the key to [D minor|F|A minor|G major]", "put autotune on {t}", "record [a new take of |]{t} again", "double {t} an octave up", "add a [fill|drum fill|little melody] at the end of {s}", "loop {s} once more", "export the [stems|mix]", "give {t} a new sound", "tune {t}", "add swing to {t}", "compress {t}",
          "group the drums", "change {t} to [a triplet feel|half time|a different preset]", "replace {t} with [an 808|a real one|something softer]", "add a new track [for|with] [backing vocals|a cello|strings]", "lay a [pad|drone] under {s}"]  # fmt: skip
UNKNOWN = {  # a track that no song here has
    "names": ["theremin", "banjo", "accordion", "saxophone", "kazoo", "sitar", "harmonica", "steel drum", "glockenspiel", "bagpipes", "trombone", "timpani", "ukulele", "didgeridoo", "oboe", "tuba"],
    "do": ["mute the {x}", "turn the {x} down 3 dB", "pan the {x} hard left", "{x} up 2", "drop the {x}", "bring the {x} back in", "high-pass the {x} at 200", "lose the {x}", "take 2 dB off the {x}", "fade out the {x}"],
}  # fmt: skip
WHY = ["{t} ~is [way |a bit |][too loud|too quiet|muddy|harsh|boomy|getting lost|all over the place|buried|poking out]", "{t} and {t2} are [fighting|clashing|stepping on each other|masking each other]", "I can't hear {t} [properly|at all]", "{s} feel~ [empty|crowded|flat|too busy|a bit thin]", "{t} [clash~~es|collide~~] with {t2}",
       "{t} sound~ off", "{s} ~is not landing", "listening back, {t} bug~ me", "{t2} ~is [great|perfect|fine] but {t} ~is not", "I love {t2}, but {t} [stick~ out|distract~ me]", "my [friend|brother|girlfriend|bandmate|label] said {t} [drown~ out|cover~ up] {t2}", "too much going on in {s}"]  # fmt: skip
BECAUSE = ["[it's|that's] [fighting|masking|stepping on|clashing with] {t2}", "[it's|that's] [too much|killing me|distracting|muddy|too busy|boring]", "so {t2} [has|gets] [some |more |]room", "so we [hear|can hear] {t2} [better|properly]", "to [make room for|leave space for|get out of the way of] {t2}", "it's getting in the way of {t2}",
           "because {t2} carr~~ies that part", "I want to hear {t2} there", "it'll hit harder that way", "she's singing there", "it was bugging me", "just to try it", "to give {s} more punch"]  # fmt: skip
KEEP = ["leave {t} [alone|as it is|where it is|untouched]", "don't touch {t}", "{t} can stay [as it is|where it is|]", "{t} ~is [fine|perfect] as [it is|is]", "keep {t} [as it is|how it is]", "nothing else changes", "keep everything else the same", "the rest stays"]  # fmt: skip
NOTHING = [
    "[ok |man |][{s} ~is|{t} ~is] [so good|killing it|perfect] [now|right now|today]", "I think {s} ~is [done|finished|there], [love it|what a relief|on to the next one]", "how loud ~is {t} [right now|at the moment|again]?", "what's the tempo of this [song|one|thing] again?", "do you think {t} work~ in {s}?",
    "remind me to redo {t} [tomorrow|next week|on monday]", "tomorrow I'll [try|record] [a new version of |]{t}", "don't change anything yet, I'm still listening", "wow, {t} sound~ [amazing|huge|lovely] in {s}", "I'm not sure about {s} yet, let me [sleep on it|listen again|think about it]", "thanks, that's [exactly|just] what I wanted",
    "is {t} [in tune|too loud|panned|muted] [in {s}|or is it me|there]?", "maybe we [should|could] try [a longer|another] {s} some day, not now", "that last change to {t} was [perfect|spot on|great], keep it", "who played {t} [on this|again]?", "I might mute {t} later, but not yet", "just listening to {s} again, [nice|it's growing on me|good stuff]",
    "ok, give me a minute, [phone|coffee|the dog]", "what do you think of {t}?", "we'll fix {t} when [Sam|the singer|the drummer] is back", "no changes [today|for now|to {s}], [it's perfect|we're good|I'm happy]", "does {t} come in before or after {t2}?",
]  # fmt: skip
SAME = [
    "same for {t}",
    "same with {t}",
    "[and |]do the same [to|with|for] {t}",
    "{t} too",
    "{t} as well",
    "same thing on {t}",
    "and also {t}",
    "same again for {t}",
    "ditto for {t}",
    "{t} the same",
]
THERE = [
    "there",
    "there",
    "in there",
    "in that [bit|part|section]",
    "in those bars",
    "in the same [bars|spot|place|section]",
    "for that [bit|part|section]",
    "over the same bars",
    "right there",
]
OPEN = [
    "[ok|okay|right|alright|so|hey|yo|hi|hmm|cool|great|nice|perfect], ",
    "[ok so|right so|alright so|so yeah] ",
    "can you [please |] ",
    "could you [please |]",
    "please ",
    "[let's|I'd like you to|I want you to|I need you to|go ahead and|would you] ",
    "[quick one|few things|couple of things|two things|some tweaks|notes from last night|from my notes]: ",
]
CLOSE = [
    "[please|thanks|thank you|cheers|ta]",
    "that's [it|all] [for now|]",
    "that should do it",
    "[tell me|let me know] when it's done",
    "and that's it",
    "thanks a lot",
    "should be better then",
    "I think that'll work",
]


class Writer(Maker):
    """Edits and their words."""

    def fill(self, text: str, t: str, **more: str) -> str:
        """`t`: how the track is said now, "the bass" or "it"."""
        many = t in ("them", "they", "those") or bool(PLURAL.search(t))
        text = pick(self.r, text)
        text = text.replace("~is", "are" if many else "is")
        text = re.sub(r"\bgo~", "go" if many else "goes", text)
        text = re.sub(r"~~(\w*)", r"\1", text)
        text = text.replace("~", "" if many else "s")
        bare = re.sub(r"^(?:the|my) ", "", t)
        if t in ("it", "them", "that"):
            text = text.replace("{t}'s", {"it": "its", "that": "its"}.get(t, "their"))
        elif t.endswith("s"):
            text = text.replace("{t}'s", "{t}'" if self.r.random() < 0.5 else "{t}")
        for key, value in more.items():
            text = text.replace("{" + key + "}", value)
        return text.replace("{t}", t).replace("{T}", bare)

    def words_for(self, form: dict[str, list[str]], t: str, how: str, **more: str) -> str:
        """`how`: "do", "name" (the track comes first) or "rest" (the track was said)."""
        fits = (
            [w for w in form[how] if "{T}" not in w and not (t in ("it", "them") and "I want {t}" in w)]
            if t in ("it", "them")
            else form[how]
        )
        return self.fill(self.r.choice(fits), t, **more)

    def level(self) -> tuple[Edit, dict[str, list[str]], dict[str, str]]:
        r = self.r
        if r.random() < 0.25:
            v = r.choice([-3, -4, -5, -6, -7, -8, -9, -10, -11, -12, -13, -14, -15, -16, -18, -20, -7.5, -2, -24])
            text = self.signed(v)
            return {"do": "level", "to": v}, TO, {"v": text, "v-": text}
        v = r.choice([1, 1, 2, 2, 3, 3, 4, 5, 6, 1.5, 2.5, 0.5, 3.5, 7, 8])
        down = r.random() < 0.55
        n = self.fixed(v, lambda x: self.db(x, True))
        return (
            {"do": "level", "by": -v if down else v},
            DOWN if down else UP,
            {"n": n, "n+down": f"by {n}", "b": self.db(v, True) if not self.wordy else f"{v:g}"},
        )

    def pan(self) -> tuple[Edit, dict[str, list[str]], dict[str, str]]:
        r, side = self.r, self.r.choice(["left", "right"])
        how = r.random()
        if how < 0.15:
            return (
                {"do": "pan", "side": "center"},
                PAN,
                {
                    "f": self.one(
                        "[to the |dead |back to the |back to |in the |]center",
                        "[to the |dead |back in the |]centre",
                        "in the middle",
                        "[back |]to the middle",
                    )
                },
            )
        if how < 0.4:
            return (
                {"do": "pan", "side": side},
                PAN,
                {
                    "f": self.one(
                        f"hard {side}",
                        f"hard {side}",
                        f"all the way {side}",
                        f"fully {side}",
                        f"all the way to the {side}",
                        f"hard to the {side}",
                    )
                },
            )
        z = r.choice([10, 15, 20, 25, 30, 35, 40, 45, 50, 60, 70, 75, 80])
        if r.random() < 0.08:
            return (
                {"do": "pan", "side": side, "far": z / 100},
                PAN,
                {"f": self.one(f"{z / 100:g} {side}", f"{side} 0{str(z / 100)[1:]}")},
            )
        size = spelled(z) if self.wordy else str(z)
        self.kinds |= {"words"} if self.wordy else set()
        f = self.one(
            f"{size}% {side}",
            f"{size} {side}",
            f"{size}% to the {side}",
            f"{size} percent {side}",
            f"{size} to the {side}",
            f"{side} {size}",
            f"{side} by {size}",
            f"{size} percent to the {side}",
        ).replace("%", " percent" if self.wordy else "%")
        return {"do": "pan", "side": side, "far": z}, PAN, {"f": f}

    def back(self, name: str) -> dict[str, str]:
        said = self.name(name)
        low = said if self.r.random() < 0.3 else said.lower()
        return {"r": f"the {low}", "R": low}

    def send(self) -> tuple[Edit, dict[str, list[str]], dict[str, str]]:
        r, ret = self.r, self.r.choice(self.song.returns)
        more, how = self.back(ret), r.random()
        if how < 0.3:
            return {"do": "send_off", "return": ret}, SEND_OFF, more
        if how < 0.6:
            v = r.choice([-6, -8, -9, -10, -12, -14, -15, -16, -18, -20, -24])
            return {"do": "send", "return": ret, "to": v}, SEND_TO, {**more, "v": self.signed(v)}
        v = r.choice([1, 2, 2, 3, 3, 4, 5, 6, 1.5])
        down = r.random() < 0.45
        return (
            {"do": "send", "return": ret, "by": -v if down else v},
            SEND_DOWN if down else SEND_UP,
            {**more, "n": self.fixed(v, self.db), "b": f"{v:g} dB"},
        )

    def hz(self) -> tuple[int, str]:
        r = self.r
        h = r.choice([30, 40, 50, 60, 80, 90, 100, 110, 120, 150, 180, 200, 220, 250, 300, 350, 400, 450, 500, 600, 700, 800, 1000, 1200, 1500, 2000, 2500, 3000, 3500, 4000, 5000, 6000, 8000, 9000, 10000, 12000, 14000])  # fmt: skip
        return h, self.hertz(h)

    def hertz(self, h: int) -> str:
        if h >= 1000:
            k = h / 1000
            if self.wordy and k == int(k):
                return self.one(f"{spelled(k)} k", f"{spelled(k)} kilohertz", f"{spelled(k)} thousand hertz")
            return self.one(f"{k:g}k", f"{k:g}k", f"{k:g} kHz", f"{k:g}kHz", f"{k:g} k", f"{h} Hz")
        return (
            self.one(f"{spelled(h)} hertz", spelled(h))
            if self.wordy
            else self.one(f"{h} Hz", f"{h}", f"{h}Hz", f"{h} hz", f"{h} hertz")
        )

    def eq(self) -> tuple[Edit, dict[str, list[str]], dict[str, str]]:
        r, how = self.r, self.r.random()
        if how < 0.28:
            h = r.choice([30, 40, 60, 80, 90, 100, 120, 150, 180, 200, 250, 300])
            return {"do": "eq", "band": "hp", "hz": h}, HP, {"h": self.hertz(h)}
        if how < 0.42:
            h = r.choice([2000, 3000, 4000, 5000, 6000, 8000, 9000, 10000, 12000, 14000, 800, 500])
            return {"do": "eq", "band": "lp", "hz": h}, LP, {"h": self.hertz(h)}
        v = r.choice([1, 2, 2, 3, 3, 4, 5, 6, 1.5, 2.5])
        down = r.random() < 0.55
        if how < 0.55:
            low = r.random() < 0.5
            h = r.choice([80, 100, 120, 150, 200, 250] if low else [4000, 6000, 8000, 10000, 12000])
            m = (
                f"{'-' if down else '+'}{v:g}{self.one(' dB', 'dB', '')}"
                if not self.wordy
                else f"{'down' if down else 'up'} {self.db(v)}"
            )
            return (
                {"do": "eq", "band": "ls" if low else "hs", "hz": h, "db": -v if down else v},
                SHELF,
                {"h": self.hertz(h), "m": m, "w": "low" if low else "high"},
            )
        h, text = self.hz()
        return (
            {"do": "eq", "band": "bell", "hz": h, "db": -v if down else v},
            BELL_DOWN if down else BELL_UP,
            {"h": text, "n": self.fixed(v, self.db), "b": f"{v:g}"},
        )

    def knob(self, track: str) -> tuple[Edit, dict[str, list[str]], dict[str, str]] | None:
        held = self.song.devices.get(track)
        if not held:
            return None
        r = self.r
        device = r.choice(list(held))
        knob = r.choice(held[device])
        v = r.choice([5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100])
        size = f"{spelled(v)} percent" if self.wordy else self.one(f"{v}%", f"{v}%", f"{v} percent", f"{v} %")
        k = {
            "Dry/Wet": self.one("dry/wet", "dry/wet", "mix", "wet amount"),
            "Frequency": self.one("frequency", "cutoff", "freq"),
            "Resonance": self.one("resonance", "reso"),
        }.get(knob, knob.lower())
        more = {"c": size, "k": k, "d": device if r.random() < 0.4 else device.lower()}
        edit: Edit = {"do": "knob", "device": device, "knob": knob}
        how = r.random()
        if how < 0.6 or v > 50:
            return {**edit, "to": v}, KNOB_TO, more
        return ({**edit, "by": v}, KNOB_UP, more) if how < 0.8 else ({**edit, "by": -v}, KNOB_DOWN, more)

    def side_of(self, v: int) -> str:
        if not v:
            return self.one("center", "the middle", "the centre", "centre")
        side = "left" if v < 0 else "right"
        return self.one(f"{abs(v)} {side}", f"{abs(v)}% {side}", f"{abs(v)} percent {side}")

    def lasting(self) -> tuple[Edit, dict[str, list[str]], dict[str, str]]:
        """A fade: it needs its bars."""
        r, how = self.r, self.r.random()
        if how < 0.3:
            return {"do": "fade_in"}, FADE_IN, {}
        if how < 0.6:
            return {"do": "fade_out"}, FADE_OUT, {}
        if how < 0.8:
            a, b = r.sample([0, -3, -5, -6, -9, -10, -12, -15, -18, -20, -24, -30], 2)
            return {"do": "fade", "from": a, "to": b}, FADE, {"v1": self.signed(a), "v2": self.signed(b)}
        if how < 0.88:
            b = r.choice([-3, -6, -9, -10, -12, -15, -20, -30])
            return {"do": "fade", "to": b}, FADE_TO, {"v2": self.signed(b)}
        a, b = r.choice(
            [(-40, 40), (30, -30), (-50, 50), (0, 60), (0, -50), (50, -50), (-30, 0), (-20, 60), (80, -80), (25, 0)]
        )
        return {"do": "fade_pan", "from": a, "to": b}, FADE_PAN, {"p1": self.side_of(a), "p2": self.side_of(b)}


@dataclass
class Clause:
    text: str
    edits: list[Edit] = field(default_factory=list)


class Talk(Writer):
    """Clauses put together to one message."""

    def someone(self, but: list[str] | None = None, master: float = 0.0) -> str:
        if self.r.random() < master:
            return "Main"
        left = [t for t in self.tracks if t not in (but or [])] or self.tracks
        turned = [t for t in left if t in self.song.devices]
        if turned and self.r.random() < 0.22:
            return self.r.choice(turned)
        return self.r.choice(left)

    def edit_of(self, track: str, places: bool = True) -> tuple[Edit, dict[str, list[str]], dict[str, str], str]:
        """An edit of this track: its fields, wordings, slots and whether bars fit it ("any", "must", "none")."""
        r = self.r
        if track == "Main":
            return (*r.choice([self.level, self.level, self.eq])(), "any")
        kinds = (
            ["level"] * 5
            + ["mute"] * 5
            + ["pan"] * 3
            + ["eq"] * 4
            + ["unmute"] * 2
            + ["cut"]
            + (["send"] * 5 if self.song.returns else [])
            + (["fade"] * 3 if places else [])
        )
        kinds += ["knob"] * (12 if track in self.song.devices else 0)
        kind = r.choice(kinds)
        if kind == "knob" and (made := self.knob(track)):
            return (*made, "any")
        if kind == "fade":
            return (*self.lasting(), "must")
        if kind == "eq":
            return (*self.eq(), "none")
        if kind in ("mute", "unmute", "cut"):
            return {"do": kind}, {"mute": MUTE, "unmute": UNMUTE, "cut": CUT}[kind], {}, "any"
        return (*{"level": self.level, "pan": self.pan, "send": self.send}[kind](), "any")

    def whole(self, edit: Edit, track: str, bars: list[int] | None) -> Edit:
        """The edit with its fields in the order of the form."""
        order = [
            "do",
            "track",
            "return",
            "device",
            "knob",
            "side",
            "far",
            "band",
            "hz",
            "db",
            "from",
            "by",
            "to",
            "goal",
            "bars",
        ]
        full = {**edit, "track": track, **({"bars": bars} if bars else {})}
        self.kinds.add(
            {"send_off": "send", "fade_in": "fade", "fade_out": "fade", "fade_pan": "fade"}.get(edit["do"], edit["do"])
        )
        return {k: full[k] for k in order if k in full}

    def with_place(self, text: str, place: str) -> str:
        return f"{place}, {text}" if self.r.random() < 0.18 else f"{text} {place}"

    def goal(self, size: int) -> tuple[int, str]:
        r, song = self.r, self.song
        starts = [(name, a) for name, (a, _b) in song.sections.items() if a + size - 1 <= song.bars and a > 1]
        if starts and r.random() < 0.45:
            name, bar = r.choice(starts)
            return bar, self.one(f"the start of {self.section(name)}", f"the beginning of {self.section(name)}")
        bar = r.randint(1, max(1, song.bars - size + 1))
        return bar, f"bar {bar}"

    def shifted(self, track: str, t: str) -> Clause | None:
        """A copy or a move, with a place it comes from."""
        self.kinds.add("move or copy")
        for _ in range(20):
            place = self.place()
            size = place.bars[1] - place.bars[0] + 1
            if not place.whole or size > self.song.bars // 2:
                continue
            bar, said = self.goal(size)
            if place.bars[0] <= bar <= place.bars[1]:
                continue
            do = self.r.choice(["copy", "copy", "move"])
            form = COPY if do == "copy" else MOVE
            text = self.words_for(
                form, t, "do" if t in ("it", "them") else self.r.choice(["do", "do", "name"]), w=place.whole, g=said
            )
            return Clause(text, [self.whole({"do": do, "goal": bar}, track, place.bars)])
        return None

    def tempo(self) -> Clause:
        r, self.kinds = self.r, self.kinds | {"tempo"}
        if r.random() < 0.6:
            v = r.randint(70, 175)
            n = spelled(v) if self.wordy and v < 100 else str(v)
            return Clause(
                self.one(
                    f"set the tempo to {n}[| BPM| bpm]",
                    f"tempo [to |at |]{n}",
                    f"[make it|take it to|run it at] {n} BPM",
                    f"[put|bring] the [song|track|whole thing] [to|at] {n} BPM",
                    f"{n} bpm instead",
                ),
                [{"do": "tempo", "to": v}],
            )
        v = r.choice([1, 2, 3, 4, 5, 6, 8, 10])
        up = r.random() < 0.5
        n = spelled(v) if self.wordy else str(v)
        way = "faster" if up else "slower"
        return Clause(
            self.one(
                f"{n} BPM {way}",
                f"tempo {'up' if up else 'down'} {n}[| BPM]",
                f"[make it|take the song|play it] {n} BPM {way}",
                f"{'speed' if up else 'slow'} it {'up' if up else 'down'} by {n} BPM",
                f"[bring|take] the tempo {'up' if up else 'down'} [by |]{n}[| bpm]",
            ),
            [{"do": "tempo", "by": v if up else -v}],
        )

    def some_section(self) -> str:
        names = list(self.song.sections)
        return (
            self.section(self.r.choice(names)) if names else self.r.choice(["the song", "the whole thing", "the track"])
        )

    def side_words(self, text: str, track: str, other: str) -> str:
        text = pick(self.r, text)
        slots = {"s": self.some_section(), "s2": self.some_section(), "t2": self.the(other)}
        plural = bool(PLURAL.search(slots["s"]))
        if re.search(r"\{s\} (?:~is|\w+~)", text):
            text = re.sub(
                r"(\{s\} )(?:~is|(\w+)~)",
                lambda m: m[1] + (("are" if plural else "is") if not m[2] else m[2] + ("" if plural else "s")),
                text,
            )
        if re.search(r"\{t2\} (?:~is|\w+~)", text):
            many = bool(PLURAL.search(slots["t2"]))
            text = re.sub(
                r"(\{t2\} )(?:~is|(\w+)~(?!~))",
                lambda m: m[1] + (("are" if many else "is") if not m[2] else m[2] + ("" if many else "s")),
                text,
            )
        return self.fill(text, self.the(track), **slots)

    def left_open(self, track: str) -> Clause:
        """A part that it can't do: no amount, no such track, a wish, or something zpkt has no edit for."""
        r, other = self.r, self.someone([track])
        how = r.choice(["amount"] * 5 + ["unknown"] * 2 + ["goal"] * 4 + ["cannot"] * 7 + ["two"] * 2)
        if how == "two" and (
            twins := [
                (a, b)
                for a in self.tracks
                for b in self.tracks
                if a < b and a.lower().split()[-1] == b.lower().split()[-1]
            ]
        ):
            word = r.choice(twins)[0].lower().split()[-1]
            text = self.one(
                f"mute the {word}",
                f"turn the {word} down 2 dB",
                f"the {word} hard left",
                f"high-pass the {word} at 150",
                f"drop the {word}",
            )
            self.kinds.add("ask")
            return Clause(f"{A}{text}{Z}", [{"do": "ask", "for": "meaning", "part": ""}])
        if how == "unknown":
            text = self.one(*UNKNOWN["do"]).replace("{x}", r.choice(UNKNOWN["names"]))
            self.kinds.add("ask")
            return Clause(f"{A}{text}{Z}", [{"do": "ask", "for": "meaning", "part": ""}])
        if how == "goal":
            self.kinds.add("vague goal")
            return Clause(
                f"{A}{self.side_words(r.choice(GOALS), track, other)}{Z}", [{"do": "ask", "for": "meaning", "part": ""}]
            )
        if how == "cannot":
            self.kinds.add("cannot")
            return Clause(f"{A}{self.side_words(r.choice(CANNOT), track, other)}{Z}", [{"do": "cannot", "part": ""}])
        self.kinds.add("ask")
        more = self.back(r.choice(self.song.returns)) if self.song.returns else {}
        form = (
            VAGUE_SEND
            if more and r.random() < 0.25
            else VAGUE_EQ
            if r.random() < 0.2
            else VAGUE[r.choice(["do", "name"])]
        )
        return Clause(
            f"{A}{self.fill(r.choice(form), self.the(track), **more)}{Z}", [{"do": "ask", "for": "amount", "part": ""}]
        )

    # -- several edits

    def heads(self, place: Place) -> str:
        if place.whole:
            text = self.one(
                "{w}:",
                "{w}:",
                "in {w},",
                "in {w}:",
                "for {w},",
                "{w},",
                "[ok|right], {w}:",
                "about {w}:",
                "{w} [needs work|is too busy|isn't there yet]:",
                "{w}...",
                "during {w}",
                "in {w}",
            )
            return text.replace("{w}", place.whole)
        return place.said + self.one(",", ":", ",")

    def head_place(self, n: int) -> list[Clause]:
        """ "Second drop: kick up 1, hats out, and pan the pad 30 left" """
        self.kinds.add("place said once")
        place, out, seen, style = self.place(), list[Clause](), list[str](), self.r.choice(["do", "name", "name"])
        for _ in range(n):
            track = self.someone(seen, 0.04)
            seen.append(track)
            edit, form, more, _fits = self.edit_of(track)
            bars = None if edit["do"] == "eq" else place.bars
            out.append(
                Clause(
                    self.words_for(form, self.the(track), style if self.r.random() < 0.8 else "do", **more),
                    [self.whole(edit, track, bars)],
                )
            )
        out[0].text = f"{self.heads(place)} {out[0].text}"
        return out

    def one_track(self, n: int) -> list[Clause]:
        """ "Pull the bass down 2, pan it 30 left and mute it in the outro" """
        self.kinds.add("pointing back")
        r, track = self.r, self.someone(master=0.05)
        t, out, done = self.the(track), list[Clause](), set[str]()
        it = "them" if PLURAL.search(t) and r.random() < 0.8 else "it"
        listed = r.random() < 0.35
        place: Place | None = None
        for k in range(n):
            for _ in range(20):
                edit, form, more, fits = self.edit_of(track)
                kind = {"unmute": "mute", "cut": "mute"}.get(edit["do"], edit["do"])
                if kind not in done and not (kind == "mute" and k and not place):
                    break
            else:
                break
            done.add(kind)
            how = "rest" if listed else r.choice(["do", "do", "name"]) if not k else "do"
            text = self.words_for(form, it if k and not listed else t, how, **more)
            bars = None
            if fits == "must" or (fits == "any" and (place or r.random() < 0.45)):
                if place and r.random() < 0.55:
                    text, bars = f"{text} {self.one(*THERE)}", place.bars
                else:
                    place = self.place()
                    text, bars = self.with_place(text, place.said) if not listed else f"{text} {place.said}", place.bars
            out.append(Clause(text, [self.whole(edit, track, bars)]))
        if listed:
            out[0].text = (
                self.one("{t}: ", "{t}: ", "for {t}: ", "on {t}, ", "{t} please: ", "ok, {t}: ", "so {t}: ").replace(
                    "{t}", t
                )
                + out[0].text
            )
        return out

    def several_tracks(self) -> list[Clause]:
        """ "Hats, clap and ride down 2 in the break" """
        self.kinds.add("one for several")
        r = self.r
        tracks = r.sample(self.tracks, min(len(self.tracks), r.choice([2, 2, 2, 3, 3, 4])))
        names = [self.the(t) for t in tracks]
        if r.random() < 0.6:
            names = [names[0], *(re.sub(r"^(?:the|my) ", "", x) for x in names[1:])]
        said = (
            f"{', '.join(names[:-1])}{self.glue(' and ', ' and ', ', and ', ' & ')}{names[-1]}"
            if len(names) > 1
            else names[0]
        )
        edit, form, more, fits = self.edit_of("\0")
        how = r.choice(["do", "name"])
        wordings = [w for w in form[how] if "{T}" not in w and "'s" not in w] or form["do"]
        text = self.fill(r.choice(wordings).replace("~is", "are").replace("go~", "go").replace("~", ""), "them", **more)
        text = pick(r, r.choice(wordings)).replace("~is", "are").replace("~", "")
        for key, value in more.items():
            text = text.replace("{" + key + "}", value)
        text = text.replace("{t}", said)
        bars = None
        if fits == "must" or (fits == "any" and r.random() < 0.6):
            place = self.place()
            text, bars = self.with_place(text, place.said), place.bars
        return [Clause(text, [self.whole(edit, t, bars) for t in tracks])]

    def and_the_same(self) -> list[Clause]:
        """ "Take 2 off the kick in the break. Same for the sub" """
        self.kinds.add("pointing back")
        r, track = self.r, self.someone()
        edit, form, more, fits = self.edit_of(track)
        text, bars = self.words_for(form, self.the(track), r.choice(["do", "name"]), **more), None
        place = self.place() if fits == "must" or (fits == "any" and r.random() < 0.65) else None
        if place:
            text, bars = self.with_place(text, place.said), place.bars
        out, seen = [Clause(text, [self.whole(edit, track, bars)])], [track]
        for _ in range(r.choice([1, 1, 1, 2])):
            other = self.someone(seen)
            if other in seen:
                break
            seen.append(other)
            text = self.fill(r.choice(SAME), self.the(other))
            if place and fits != "none" and r.random() < 0.3 and "too" not in text and "as well" not in text:
                second = self.place([bars or []])
                text, now = f"{text} {second.said}" if r.random() < 0.7 else f"{text}, but {second.said}", second.bars
            else:
                now = bars
            out.append(Clause(text, [self.whole(edit, other, now)]))
        return out

    def two_places(self) -> list[Clause]:
        """One track in several places: "hats out in the build and back in from the drop on"."""
        r, track, self.kinds = self.r, self.someone(), self.kinds | {"two places", "pointing back"}
        t = self.the(track)
        it = "them" if PLURAL.search(t) and r.random() < 0.8 else "it"
        one = self.place()
        two = self.place([one.bars])
        if one.bars[1] >= two.bars[0] and two.bars[1] >= one.bars[0]:
            return self.each()
        if one.bars[0] > two.bars[0]:
            one, two = two, one
        how = r.random()
        if how < 0.45:
            first = self.words_for(MUTE, t, r.choice(["do", "name"]))
            second = self.one(
                f"[then |and |]bring {it} back",
                f"[then |and |]bring {it} back in",
                f"[and |]unmute {it}",
                "back in",
                f"[then |]{it if it == 'it' else 'they'} {'comes' if it == 'it' else 'come'} back",
                f"put {it} back in",
                f"let {it} back in",
            )
            return [
                Clause(f"{first} {one.said}", [self.whole({"do": "mute"}, track, one.bars)]),
                Clause(f"{second} {two.said}", [self.whole({"do": "unmute"}, track, two.bars)]),
            ]
        make = r.choice([self.level, self.level, self.pan])
        (e1, f1, m1), (e2, f2, m2) = make(), make()
        first = self.words_for(f1, t, r.choice(["do", "name"]), **m1)
        second = self.words_for(f2, it, r.choice(["do", "rest"]), **m2)
        return [
            Clause(f"{first} {one.said}", [self.whole(e1, track, one.bars)]),
            Clause(f"{second} {two.said}", [self.whole(e2, track, two.bars)]),
        ]

    def both(self) -> list[Clause]:
        """ "Mute the pad in both drops": one edit for each of them."""
        alike = dict[str, list[str]]()
        for name in self.song.sections:
            alike.setdefault(re.sub(r" \d$", "", name), []).append(name)
        found = [(b, n) for b, n in alike.items() if len(n) > 1]
        if not found:
            return self.each()
        base, names = self.r.choice(found)
        self.kinds |= {"two places", "section"}
        track = self.someone()
        edit, form, more, fits = self.edit_of(track)
        if fits != "any":
            return self.each()
        many = f"{base.lower()}{'es' if base.lower().endswith('s') else 's'}"
        said = (
            self.one(f"in both {many}", f"in both {many}", f"in each {base.lower()}")
            if len(names) == 2
            else self.one(
                f"in all the {many}", f"in every {base.lower()}", f"in all three {many}", f"in each {base.lower()}"
            )
        )
        text = self.words_for(form, self.the(track), self.r.choice(["do", "name"]), **more)
        return [
            Clause(self.with_place(text, said), [self.whole(edit, track, list(self.song.sections[n])) for n in names])
        ]

    def but(self) -> list[Clause]:
        """ "Everything out except the kick" """
        self.kinds.add("everything except")
        r = self.r
        kept = r.sample(self.tracks, min(len(self.tracks) - 1, r.choice([1, 1, 2, 3])))
        rest = [t for t in self.tracks if t not in kept]
        names = [self.the(t) for t in kept]
        said = f"{', '.join(names[:-1])} and {names[-1]}" if len(names) > 1 else names[0]
        place = self.place() if r.random() < 0.8 else None
        end = f" {place.said}" if place else ""
        if r.random() < 0.75:
            text = self.one(
                f"mute everything [except|but|except for|apart from|other than] {said}{end}",
                f"everything out [except|but|apart from] {said}{end}",
                f"only {said}{end}, [everything else|the rest|all the rest] [out|muted|off]",
                f"kill everything{end} [except|but|apart from] {said}",
                f"just {said}{end}, mute the [rest|others]",
                f"drop everything [except|but] {said}{end}",
                f"I only want {said}{end}, mute the rest",
                f"solo {said}{end}, everything else [muted|out]",
                f"take everything out{end} [except|but|other than] {said}",
            )
            edit: Edit = {"do": "mute"}
        else:
            n = r.choice([1, 2, 3, 4])
            down = r.random() < 0.7
            text = self.one(
                f"[turn|bring|take] everything [except|but|apart from] {said} {'down' if down else 'up'} [by |]{self.db(n)}{end}",
                f"everything {'down' if down else 'up'} {self.db(n)} [except|but not|apart from|except for] {said}{end}",
                f"all tracks {'down' if down else 'up'} {self.db(n)} [except|apart from] {said}{end}",
            )
            edit = {"do": "level", "by": -n if down else n}
        return [Clause(text, [self.whole(edit, t, place.bars if place else None) for t in rest])]

    def each(self) -> list[Clause]:
        """One edit with a place of its own, or none."""
        r, track = self.r, self.someone(master=0.05)
        t = self.the(track)
        if track != "Main" and r.random() < 0.25 and (made := self.shifted(track, t)):
            return [made]
        edit, form, more, fits = self.edit_of(track)
        text, bars = self.words_for(form, t, r.choice(["do", "do", "name"]), **more), None
        if fits == "must" or (fits == "any" and r.random() < 0.6):
            place = self.place()
            bars = place.bars
            if edit["do"] == "cut" and place.whole and r.random() < 0.6:
                text = self.fill(
                    self.one(
                        "cut {t} out of {w}",
                        "[remove|delete|erase] {t} from {w}",
                        "delete the {T} clips in {w}",
                        "cut {t} out of {w}",
                    ),
                    t,
                    w=place.whole,
                )
            else:
                text = self.with_place(text, place.said)
        if track != "Main" and r.random() < 0.12:
            wrong = self.someone([track])
            if wrong != track and text.count(t) == 1:
                self.kinds.add("correction")
                text = text.replace(
                    t,
                    f"{self.the(wrong)}, {self.one('no', 'sorry', 'wait', 'no wait', 'I mean', 'sorry, I mean', 'er')}, {t},",
                )
        return [Clause(text, [self.whole(edit, track, bars)])]

    # -- the message

    def drawn(self) -> list[Clause]:
        r = self.r
        how = r.random()
        if how < 0.04:
            self.kinds.add("nothing")
            track = self.someone()
            return [
                Clause(self.side_words(r.choice(NOTHING), track, self.someone([track])).replace("{r}", "the reverb"))
            ]
        if how < 0.09:
            return [self.left_open(self.someone())]
        parts = list[list[Clause]]()
        size = 0
        want = r.choice([1, 1, 2, 2, 2, 3, 3, 3, 4, 4, 5, 6])
        while size < want:
            kind = r.random()
            if kind < 0.17 and want - size >= 2 and not parts:
                more = self.head_place(min(want, r.choice([2, 3, 3, 4, 5])))
            elif kind < 0.40 and want - size >= 2:
                more = self.one_track(r.choice([2, 2, 3]))
            elif kind < 0.52 and want - size >= 2:
                more = self.several_tracks()
            elif kind < 0.64 and want - size >= 2:
                more = self.and_the_same()
            elif kind < 0.74 and want - size >= 2:
                more = self.two_places()
            elif kind < 0.78:
                more = self.both()
            elif kind < 0.81 and len(self.tracks) <= 11:
                more = self.but()
            elif kind < 0.835 and not any(e["do"] == "tempo" for p in parts for c in p for e in c.edits):
                more = [self.tempo()]
            elif kind < 0.915:
                more = [self.left_open(self.someone())]
            else:
                more = self.each()
            parts.append(more)
            size += len(more)
        return self.joined(parts)

    def joined(self, parts: list[list[Clause]]) -> list[Clause]:
        """Groups follow each other as sentences or with a comma; what points back stays with what it points at."""
        r, out = self.r, list[Clause]()
        loose = r.random() < 0.3  # one long sentence
        for k, part in enumerate(parts):
            for i, clause in enumerate(part):
                if out:
                    if i:
                        last = i == len(part) - 1
                        glue = (
                            self.glue(", ", ", ", ", and ", " and ", ", then ", "; ", ". ")
                            if not last
                            else self.glue(" and ", ", and ", ", ", " and then ", ". ", ", ")
                        )
                    else:
                        glue = (
                            self.glue(
                                ". ",
                                ". ",
                                ". ",
                                ", ",
                                ", and ",
                                ". Then ",
                                ". Also, ",
                                ". And ",
                                "; ",
                                ". Oh and ",
                                ", also ",
                            )
                            if not loose
                            else self.glue(", ", " and ", " and then ", ", oh and ", ", also ", " then ")
                        )
                    out[-1].text += glue
                elif r.random() < 0.0:
                    pass
                out.append(clause)
            first = next((c for c in part if c.edits and c.edits[0].get("track") in self.tracks), None)
            if first and r.random() < 0.13 and not part[-1].text.endswith(Z):
                self.kinds.add("reason")
                track = first.edits[0]["track"]
                part[-1].text += self.glue(", ", ", ", " - ", ". ") + self.side_words(
                    r.choice(BECAUSE), track, self.someone([track])
                )
            elif first and k == 0 and r.random() < 0.12:
                self.kinds.add("reason")
                track = first.edits[0]["track"]
                first_clause = part[0]
                first_clause.text = (
                    self.side_words(r.choice(WHY), track, self.someone([track]))
                    + self.glue(". ", ", ", ", so ", ". So ", "... ")
                    + first_clause.text
                )
        if r.random() < 0.06:
            free = [t for t in self.tracks if not any(e.get("track") == t for c in out for e in c.edits)]
            if free:
                self.kinds.add("kept")
                out.append(
                    Clause(self.glue(". ", ", ", ", but ") + self.side_words(r.choice(KEEP), r.choice(free), free[0]))
                )
        return out

    def example(self) -> dict[str, Any] | None:
        clauses = self.drawn()
        r = self.r
        text, edits = "".join(c.text for c in clauses), [e for c in clauses for e in c.edits]
        if len(edits) > 14:
            return None
        if edits and r.random() < 0.22:
            lead = pick(r, r.choice(OPEN)) + " "
            if not re.match(r"(?:can|could|please|let|I|go|would)", lead) or re.match(
                rf"{A}?(?:mute|turn|bring|pull|take|drop|cut|set|put|pan|make|lose|kill|send|fade|copy|move|high|low|add|give|unmute|lower|raise|lift|boost|push)\b",
                text,
            ):
                text = lead + text
        if edits and r.random() < 0.12:
            text += self.glue(". ", ", ", " ") + self.one(*CLOSE)
        text = re.sub(r"\s+([,.;:])", r"\1", re.sub(r" {2,}", " ", text))
        text = re.sub(r"[:,]\s*([.;])", r"\1", text).replace("....", "...")
        text = self.styled(text)
        parts = [m[1].strip(" ,.;") for m in re.finditer(f"{A}([^{Z}]*){Z}", text)]
        text = re.sub(r"\s+", " ", text.replace(A, "").replace(Z, "")).strip()
        waiting = iter(parts)
        for e in edits:
            if "part" in e:
                e["part"] = next(waiting)
        return {"message": text, "edits": edits}

    def styled(self, text: str) -> str:
        """Capital letters, a last stop, slips of the finger."""
        r = self.r
        if r.random() < 0.5:
            text = re.sub(rf"(^|[.?!] )({A}?)([a-z])", lambda m: m[1] + m[2] + m[3].upper(), text)
            text += "." if r.random() < 0.6 and text[-1] not in ".?!" else ""
        elif r.random() < 0.5:
            text = re.sub(r"\bI\b", "i", text)
            if r.random() < 0.35:  # dictated, or typed in a hurry
                text = re.sub(r"[,;:] ", " ", text)
        if r.random() < 0.13:
            self.kinds.add("typos")
            names = {
                w
                for t in [*self.song.tracks, *self.song.returns, *self.song.sections]
                for w in re.findall(r"[a-z]+", t.lower())
            }
            keep = (
                names
                | {
                    "left",
                    "right",
                    "center",
                    "centre",
                    "except",
                    "down",
                    "up",
                    "to",
                    "minus",
                    "from",
                    "not",
                    "no",
                    "but",
                }
                | set(SMALL)
                | set(TENS)
            )
            tokens = list(re.finditer(r"[a-z]{4,}", text))
            for m in r.sample(tokens, min(len(tokens), r.choice([1, 1, 2]))):
                w = m[0]
                if w in keep:
                    continue
                i = r.randrange(1, len(w) - 1)
                bad = r.choice([w[:i] + w[i + 1] + w[i] + w[i + 2 :], w[:i] + w[i + 1 :], w[:i] + w[i] + w[i:]])
                text = (
                    text[: m.start()] + bad + text[m.end() :]
                    if len(tokens) == 1 or r.random() < 0.0
                    else text.replace(w, bad, 1)
                )
        return text


# ---- held against zpkt's own checks ----------------------------------------------------------------------------------------------


def told(song: ss.Song, message: str, edits: list[Edit], r: random.Random) -> tuple[str, list[Edit]]:
    """The system line and the answer. Mostly as zpkt shows a song now: the master is there when it is spoken of. In a
    quarter of the examples "Main" is always the last track, so that the model can be used that way too."""
    seen = song if r.random() < 0.25 else ss.shown(song, message)
    master = seen.tracks[-1] if len(seen.tracks) > len([t for t in song.tracks if t != "Main"]) else None
    return f"{ss.FIRST}\n{ss.told(seen)}", [
        {**e, "track": master} if e.get("track") == "Main" and master else e for e in edits
    ]


def dumps(edits: list[Edit]) -> str:
    return json.dumps({"edits": edits}, separators=(",", ":"), ensure_ascii=False)


def refusal(song: ss.Song, message: str, edits: list[Edit]) -> str:
    """Why zpkt would not make exactly these edits, or nothing."""
    got = ss.checked(song, message, dumps(edits))
    whys = [m.why for m in got.made if m.why]
    if whys:
        return re.sub(r"[-\d.]+|'.*?'|“.*?”", "#", whys[0])
    asked = [e for e in edits if e["do"] not in ("ask", "cannot")]
    for made, want in zip(got.made, asked, strict=True):
        plain = {k: v for k, v in made.edit.items() if k != "unit"}
        if plain != {k: v for k, v in want.items() if k != "bars" or v != [1, song.bars]} and want.get("bars") != [
            1,
            song.bars,
        ]:
            return "it would make another edit"
    return ""


def shape(message: str, song: ss.Song | None = None) -> str:
    """The message without its names and numbers, to see which are alike."""
    text = ss.plainly(message).lower()
    for name in sorted([*(song.tracks + song.returns if song else [])], key=len, reverse=True):
        text = text.replace(name.lower(), "_")
    return " ".join(re.sub(r"[-+]?\d[\d.]*(?:k|db|hz|%)?", "#", re.sub(r"[^\w#%+\- ]", " ", text)).split())


def made(count: int, seed: int, most: int, known: set[str] | None = None) -> tuple[list[dict[str, Any]], Counter[str]]:
    r, out, left = random.Random(seed), list[dict[str, Any]](), Counter[str]()
    seen = set(known or ())
    while len(out) < count:
        talk = Talk(random.Random(r.getrandbits(48)))
        got = talk.example()
        if got is None:
            left["too long"] += 1
            continue
        message, edits = got["message"], got["edits"]
        if "{" in message or "[" in message or "~" in message:
            left["a slot is left"] += 1
            left[f"  {re.sub(chr(92) + 'w+', '_', message)[:0]}"] += 0
            continue
        if any("part" in e and (not e["part"] or e["part"] not in message) for e in edits):
            left["the part is not in it"] += 1
            continue
        if why := refusal(talk.song, message, edits):
            left[why] += 1
            continue
        key = shape(message, talk.song)
        if key in seen:
            left["was there already"] += 1
            continue
        system, answer = told(talk.song, message, edits, r)
        if len(system) + len(message) + len(dumps(answer)) > most:
            left["too long"] += 1
            continue
        seen.add(key)
        out.append({"system": system, "message": message, "answer": dumps(answer), "kinds": sorted(talk.kinds)})
    return out, left


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--count", type=int, default=4000)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--most", type=int, default=1900, help="letters in one example, all told")
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    rows, left = made(args.count, args.seed, args.most)
    if args.out:
        args.out.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    print(f"{len(rows)} examples, {sum(left.values())} left out")
    for why, n in left.most_common(14):
        print(f"  {n} x {why}", file=sys.stderr)
    print("kinds:", ", ".join(f"{k} {n}" for k, n in Counter(k for row in rows for k in row["kinds"]).most_common()))
    print(
        "edits:",
        ", ".join(
            f"{k} {n}"
            for k, n in Counter(e["do"] for row in rows for e in json.loads(row["answer"])["edits"]).most_common()
        ),
    )
    print("a message:", dict(sorted(Counter(min(len(json.loads(row["answer"])["edits"]), 8) for row in rows).items())))


if __name__ == "__main__":
    main()
