"""Notes, keys and scales, for the edits that write and change notes (zpkt.daw.chat_notes, zpkt.daw.chat_feel).

A pitch is Live's number: 60 is C3. A key is its root, 0 (C) to 11 (B), and the steps of its scale.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

LETTERS = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11, "h": 11}
SHARPS = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
FLATS = ("C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B")
SCALES = {
    "major": (0, 2, 4, 5, 7, 9, 11), "minor": (0, 2, 3, 5, 7, 8, 10), "harmonic minor": (0, 2, 3, 5, 7, 8, 11),
    "melodic minor": (0, 2, 3, 5, 7, 9, 11), "dorian": (0, 2, 3, 5, 7, 9, 10), "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11), "mixolydian": (0, 2, 4, 5, 7, 9, 10), "locrian": (0, 1, 3, 5, 6, 8, 10),
    "major pentatonic": (0, 2, 4, 7, 9), "minor pentatonic": (0, 3, 5, 7, 10), "blues": (0, 3, 5, 6, 7, 10),
}  # fmt: skip
SAID = {"maj": "major", "min": "minor", "aeolian": "minor", "ionian": "major", "phrygian dominant": ""}
_NAMES = "|".join(sorted([*SCALES, *SAID], key=len, reverse=True))
KEY = re.compile(
    rf"\b(?P<letter>[A-H])(?P<sign>#|b|♯|♭|\s?-?sharp|\s?-?flat)?[\s-]*(?P<scale>{_NAMES})\b|\b(?P<short>[A-H])(?P<mark>#|b|♯|♭)?m\b", re.I,
)  # fmt: skip
SOUNDS_LIKE = {  # how much of a song each step of its key has (Krumhansl and Kessler, 1982)
    "major": (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88),
    "minor": (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17),
}


@dataclass(frozen=True)
class Scale:
    root: int
    name: str

    @property
    def steps(self) -> tuple[int, ...]:
        return SCALES[self.name]

    def has(self, pitch: float) -> bool:
        return (int(pitch) - self.root) % 12 in self.steps

    def nearest(self, pitch: int) -> int:
        """The nearest pitch of the scale, the lower one of two."""
        return next(p for far in range(7) for p in (pitch - far, pitch + far) if self.has(p))

    def moved(self, pitch: int, steps: int) -> int:
        """Up or down by steps of the scale."""
        at, way = self.nearest(pitch), 1 if steps > 0 else -1
        for _ in range(abs(steps)):
            at += way
            while not self.has(at):
                at += way
        return at

    @property
    def flat(self) -> bool:
        """Is it written with flats? As its major key is."""
        major = (self.root + (3 if 3 in self.steps else 0)) % 12
        return major in (5, 10, 3, 8, 1)

    def __str__(self) -> str:
        return f"{(FLATS if self.flat else SHARPS)[self.root]} {self.name}"

    def notes(self) -> str:
        names = FLATS if self.flat else SHARPS
        return " ".join(names[(self.root + step) % 12] for step in self.steps)


def key_in(text: str) -> Scale | None:
    """The key that a text names with its scale: "F minor", "in f# dorian", "Am". Of "in F" nobody knows the scale."""
    for m in KEY.finditer(text):
        if m["scale"]:
            if m[0].startswith("a ") and not re.search(r"\b(?:in|to|into|an?)\s+$", text[: m.start()], re.I):
                continue  # "a major change"
            letter, sign, name = m["letter"], m["sign"], m["scale"].lower()
        else:
            if not m["short"].isupper() or not m[0].endswith("m"):
                continue  # "am" is a word, and "BM" is none
            letter, sign, name = m["short"], m["mark"], "minor"
        name = SAID.get(name, name)
        if name:
            word = (sign or "").strip(" -").lower()
            off = 1 if word in ("#", "♯", "sharp") else -1 if word in ("b", "♭", "flat") else 0
            return Scale((LETTERS[letter.lower()] + off) % 12, name)
    return None


def key_of(notes: Iterable[Sequence[float]]) -> Scale | None:
    """The key that fits these notes best, each [pitch, beat, length, velocity]. None for too few to tell."""
    weight = [0.0] * 12
    for pitch, _at, length, *_ in notes:
        weight[int(pitch) % 12] += min(float(length), 4.0)
    if sum(w > 0 for w in weight) < 4:
        return None

    def fits(root: int, name: str) -> float:
        want = SOUNDS_LIKE[name]
        a, b = sum(weight) / 12, sum(want) / 12
        return sum((weight[(root + k) % 12] - a) * (want[k] - b) for k in range(12)) / _size(want, b)

    return Scale(*max(((root, name) for root in range(12) for name in SOUNDS_LIKE), key=lambda one: fits(*one)))


def _size(values: Sequence[float], mean: float) -> float:
    return float(sum((v - mean) ** 2 for v in values) ** 0.5)


def named(pitch: float, scale: Scale | None = None) -> str:
    """60 as "C3", as Live has it."""
    names = FLATS if scale and scale.flat else SHARPS
    return f"{names[int(pitch) % 12]}{int(pitch) // 12 - 2}"
