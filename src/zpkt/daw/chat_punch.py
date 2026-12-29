"""More power for a sound, with a compressor of zpkt's own: "compress the kick", "make the kick hit harder, five ways".

A kind of edit of `zpkt daw chat` (zpkt.daw.chat_kinds). It adds a device to a track, as an EQ is added. So the model needs no
name of a plug-in or of a knob, and hears nothing that a plain edit doesn't tell it.

    {"do": "compress", "track": "Kick", "amount": 6, "attack": 20, "release": 80, "up": 3}
    {"do": "compress", "track": "Kick", "threshold": -18, "ratio": 4}      where the message gives them

**The model says how much, and zpkt finds the setting.** A threshold means nothing to someone who can't hear how loud the track
is. So "amount" is what the loudest moments lose, in dB. zpkt renders the track by itself, runs the compressor over it, and
takes the threshold where that comes out (`fits`). What it measured stays on this machine: `told` leaves the threshold out.

**Power has more than one way** (`ways`). A message that wants a harder kick, and doesn't say how, gets a version for each. As
many as it asks for: "give me seven".
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from zpkt.daw import chat_checks, chat_words, native
from zpkt.daw.chat_kinds import Edit, Kind, Sound
from zpkt.daw.model import Project, ProjectError

Row = dict[str, Any]
LIMITS = {
    "amount": (0.5, 20.0), "ratio": (1.5, 20.0), "attack": (0.1, 200.0), "release": (5.0, 1000.0), "up": (0.0, 18.0),
    "mix": (5.0, 100.0), "threshold": (-60.0, 0.0),
}  # fmt: skip
USUAL = {"ratio": 4.0, "attack": 10.0, "release": 80.0, "mix": 100.0}
KNEE = 6.0
UNHEARD = -6.0  # dB: how loud the loudest moments of a track are taken to be when it can't be played by itself
QUIET = 0.01  # of the loudest: below that nobody hears what a compressor does
MOST = 8
MANY = 5  # versions, where the message names no number

NAMED = re.compile(  # the tool itself
    r"\bcompress(?:ed|es|ing|ion|or|ors)?\b|\bsquash(?:ed)?\b|\bsquish(?:ed)?\b|\bglue (?:the|my|it|them)\b", re.I
)
POWER = re.compile(  # what it is for
    r"\bpunch(?:y|ier)?\b|\bpower(?:ful)?\b|\bhits? harder\b|\bhitting harder\b|\bharder(?:[- ]hitting)?\b|\bheav(?:y|ier)\b|\bfat(?:ter)?\b"
    r"|\bbig(?:ger)?\b|\bhuge\b|\bweight(?:ier)?\b|\bimpact\b|\bslams?\b|\bsmacks?\b|\bthump(?:s|ier|y)?\b|\bknocks?\b|\bbeef(?:y|ier)?\b|\bstronger\b|\bbody\b",
    re.I,
)
DRUM = re.compile(r"\b(?:kicks?|kick ?drums?|bass ?drums?)\b", re.I)
AWAY = re.compile(r"\b(?:too|less|not (?:so|as)|softer|weaker|lighter|without|no|undo|mute|remove)\b", re.I)
OPTIONS = re.compile(r"\b(?:versions?|options?|ways|ideas|takes|alternatives|variations?|variants?|round)\b", re.I)
NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}
COUNT = re.compile(
    rf"\b(?P<n>[2-8]|{'|'.join(NUMBERS)})\s+(?:\w+\s+){{0,2}}?(?:versions|options|ways|ideas|takes|alternatives|variations|variants)\b",
    re.I,
)
WAYS = (
    'with "compress" on the kick: a slow attack (20 to 35 ms) lets the first hit through, and "up" brings the body behind it up',
    "with EQ on the kick alone: more of its lowest weight (45 to 70 Hz), and less of the box sound (200 to 400 Hz)",
    "by making room: the bass and other low tracks that are heard at the same time get quieter, or lose their lows with hp or ls. Leave the kick as it is",
    'with a hard "compress" on the kick (amount 10 to 14, attack 1 to 3 ms) mixed in under the plain sound (mix 30 to 50), for density',
    "by its click: EQ on the kick between 2 and 5 kHz, so that each hit is heard at once, and a little less around 300 Hz",
    'with "compress" on the bus or group that the kick plays into, or on the kick if there is none: a quick attack (1 to 5 ms) and a quick release, tight and even',
    'with both on the kick: first EQ for its low weight, and then "compress" with an attack of 10 to 20 ms',
    "with levels alone: the kick a little up, and what is loud beside it a little down",
)


NEAR = (  # a round after a round
    "go one small step further in the direction that the person liked",
    "the same idea as the person liked, at about half of its strength",
    "the same idea as the person liked, with other times or other frequencies",
    "what the person liked, with a little EQ on the kick on top of it",
    "what the person liked, with a little more room for it from the bass",
)


class Punch(Kind):
    name = "punch"
    does = frozenset({"compress"})

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        return (
            bool(NAMED.search(_bare(message, song)))
            or _power(message, song)
            or (_asks_for_several(message) and any(_power(row["message"], song) for row in before))
        )

    def forms(self, message: str, project: Project, song: Row) -> str:
        return """{"do":"compress","track":T,"amount":6,"attack":20,"release":80,"up":3}  a compressor at the end of T's effects. amount: how many dB its \
loudest moments lose. 2 to 4 is gentle, 6 to 8 is plain to hear, 10 and more is hard. attack and release in ms: a slow attack (20 or more) keeps the punch, \
a quick one (1 to 5) tames it. up: how many dB louder everything gets afterwards, about half of the amount. Optional: "ratio":4, and "mix":40 for 40% of it \
beside the plain sound.
Write "threshold":-18 (dB) in place of "amount" only when the message gives a threshold. It holds for the whole song, so it has no "bars". A compressor that \
is there already stays, and a new one comes behind it.
When several tracks play into one bus or group ("in Kick bus"), they are parts of one sound: work on the bus."""

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        numbers = {key: _within(key, raw[key]) for key in LIMITS if raw.get(key) is not None}
        if "threshold" not in numbers and "amount" not in numbers:
            raise ProjectError('"amount" is missing: how many dB the loudest moments lose')
        given = "threshold" in numbers
        numbers = {**USUAL, "up": 0.0 if given else round(numbers["amount"] / 2, 1), **numbers}
        numbers.pop("amount" if given else "threshold", None)
        if not any(d["tag"] == "Compressor2" for t in project.tracks for d in t["devices"]):
            raise chat_words.Never("zpkt can add a compressor only to a song that has one of Live's already")
        out, who = list[Edit](), {k: v for k, v in raw.items() if k in ("do", "track", "tracks")}
        for one in chat_words.spread_out(who, song):
            track = next(t for t in song["tracks"] if t["name"] == one["track"])
            if (bars := raw.get("bars")) and any(a < bars[0] or bars[1] < b for a, b in track["heard"]):
                raise chat_words.Never("zpkt can compress a track only for the whole song so far, not for some bars")
            out.append({"do": "compress", "track": track["name"], **numbers})
        return out

    def fits(self, edit: Edit, hear: Callable[[str], Sound | None]) -> Edit:
        """The threshold at which the loudest moments lose `amount`."""
        if "threshold" in edit:
            return edit
        sound = hear(edit["track"])
        if sound is None or not np.abs(sound[0]).max(initial=0.0):
            guess = UNHEARD - edit["amount"] / (1 - 1 / edit["ratio"])
            return {**edit, "threshold": round(max(guess, LIMITS["threshold"][0]), 1), "guess": True}
        return {**edit, "threshold": _threshold(edit, *sound)}

    def lines(self, edit: Edit, project: Project) -> list[str]:
        return [
            f"{edit['track']}/+device comp threshold={edit['threshold']:g}dB ratio={edit['ratio']:g} attack={edit['attack']:g} "
            f"release={edit['release']:g} knee={KNEE:g} gain={edit['up']:g}dB wet={edit['mix'] / 100:g} peak=on"
        ]

    def plain(self, edit: Edit) -> str:
        how = (
            f"up to {edit['amount']:g} dB"
            if "amount" in edit
            else f"from {edit['threshold']:g} dB, {edit['ratio']:g} to 1"
        )
        mix = f", {edit['mix']:g}% of it" if edit["mix"] < 100 else ""
        up = f", then {edit['up']:g} dB up" if edit["up"] else ""
        return (
            f"{edit['track']} compressed {how}, attack {edit['attack']:g} ms, release {edit['release']:g} ms{mix}{up}"
        )

    def doubt(self, message: str, raw: Edit, edit: Edit, project: Project) -> str:
        """An amount that is a guess, and a ratio of the message that the edit doesn't have."""
        if edit.get("guess"):
            return f"zpkt couldn't play {edit['track']} by itself, so the {edit['amount']:g} dB are a guess"
        said = RATIO.search(message)
        return (
            f"you said a ratio of {said[1] or said[2]}" if said and float(said[1] or said[2]) != edit["ratio"] else ""
        )

    def told(self, edit: Edit) -> Edit:
        """Without what zpkt measured."""
        hidden = {"guess"} | ({"threshold"} if "amount" in edit else set())
        return {k: v for k, v in edit.items() if k not in hidden and USUAL.get(k) != v}

    def ways(self, message: str, song: Row) -> tuple[str, ...]:
        several, count = _asks_for_several(message), _count(message)
        if NAMED.search(_bare(message, song)):  # the tool is chosen, so only that differs
            return tuple(way for way in WAYS if '"compress"' in way)[: count or 3] if several else ()
        if _power(message, song):
            return WAYS[: count or MANY] if several or _loose(message, song) else ()
        return NEAR[: count or MANY] if several else ()


RATIO = re.compile(r"\bratio (?:of |to )?(\d+(?:\.\d+)?)|\b(\d+(?:\.\d+)?)\s*(?::|to)\s*1\b")


def _bare(message: str, song: Row) -> str:
    return chat_checks.without_names(chat_checks.song_of(song), message, main=False)


def _power(message: str, song: Row) -> bool:
    """Is a kick to get more power? "Too heavy" and "less punch" are the other way."""
    return bool(DRUM.search(message) and POWER.search(_bare(message, song)) and not AWAY.search(message))


def _loose(message: str, song: Row) -> bool:
    """Does it leave open how? "Make the kick punchier" does, and "kick up 2 dB for more punch" doesn't."""
    return not chat_checks.sized(chat_checks.song_of(song), message)


def _asks_for_several(message: str) -> bool:
    return bool(OPTIONS.search(message))


def _count(message: str) -> int:
    found = COUNT.search(message)
    return 0 if found is None else int(NUMBERS.get(found["n"].lower(), 0) or found["n"])


def _within(key: str, value: Any) -> float:
    low, high = LIMITS[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        raise ProjectError(f'"{key}" is a number from {low:g} to {high:g}')
    return float(value)


def _threshold(edit: Edit, audio: np.ndarray, rate: float) -> float:
    """In dB, by trying. The lower the threshold, the more is taken off, so each try halves what is left."""
    loud = np.abs(audio).max(axis=0)
    heard = loud > QUIET * loud.max()
    settings = {
        "device": "Compressor2", "ratio": edit["ratio"], "attack": edit["attack"], "release": edit["release"], "knee": KNEE,
        "peak": True, "look": 0, "gain": 0.0, "makeup": False, "wet": 1.0, "key_cut": None,
    }  # fmt: skip
    low, high = LIMITS["threshold"]
    while high - low > 0.1:
        tried = (low + high) / 2
        out = np.abs(native.run({**settings, "threshold": 10 ** (tried / 20)}, audio, rate)).max(axis=0)
        off = -20 * np.log10(np.min(out[heard] / loud[heard]))
        low, high = (tried, high) if off > edit["amount"] else (low, tried)
    return round(low, 1)


KIND = Punch()
