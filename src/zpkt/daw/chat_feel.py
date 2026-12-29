"""How a part is played, changed by a rule: swing, loose timing, accents, longer or shorter notes, an octave up.

A kind of edit of `zpkt daw chat` (zpkt.daw.chat_kinds). The model names the change, and this module makes it, note by note. So
it is exact, and **no note leaves this machine**: the model reads nothing of the song that it doesn't read for a plain edit.

A MIDI track's notes are written anew. On an audio track each clip is a hit, and only its place can change: the clips move, and
one gives way to the next. A long clip with many hits in it stays as it is, and that is said.

What is loose is drawn by the notes themselves, so the same edit always makes the same song.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_checks, chat_words, pitches
from zpkt.daw.chat_kinds import Edit, Kind
from zpkt.daw.model import Project, ProjectError, Track
from zpkt.daw.words import BAR

Row = dict[str, Any]
Note = list[float]  # [pitch, beat, beats, velocity]
STRAIGHT, FULL = 50.0, 75.0  # % of a pair of 16ths that the first one takes
SNAP = 0.06  # beats: a hit this near to a 16th is meant to be on it
HIT = 2.0  # beats: an audio clip longer than this may hold more than one hit
FIELDS = {  # what each may be, and how it is said
    "swing": (STRAIGHT, FULL), "loose": (0, 60), "late": (-60, 60), "accents": (0, 60), "harder": (-100, 100),
    "semitones": (-48, 48), "steps": (-21, 21), "longer": (0.05, 16),
}  # fmt: skip
OF_NOTES = ("accents", "harder", "semitones", "steps", "longer", "key")
ASKS = re.compile(
    r"\b(?:swing(?:s|ing)?|swung|shuffled?|groovier|more groove|funkier|straight(?:er|en|ened)?|humani[sz]\w*|human|quanti[sz]\w*|on the grid|"
    r"off the grid|(?:behind|ahead of) the beat|la(?:y|id)[ -]back|looser|robotic|mechanical|machine[- ]like|stiff|velocit(?:y|ies)|accents?|"
    r"transposed?|semitones?|half[- ]steps?|whole steps?|(?:an|one|two|\d) octaves?|octaves? (?:up|down|higher|lower)|staccato|legato|"
    r"(?:shorter|longer) notes|notes? (?:lengths?|shorter|longer)|(?:ms|milliseconds?) (?:late|early|later|earlier))\b", re.I,
)  # fmt: skip


def notes_of(track: Track, begin: float, end: float) -> list[Note]:
    """What a MIDI track plays from one beat to another, loops played out. Beats are counted from `begin`."""
    from zpkt.daw.render import expand_notes

    return expand_notes([clip for clip in track["clips"] if not clip.get("off")], begin, end)


def beat(value: float) -> str:
    """A beat as an edit line has it."""
    return f"{round(value, 4):.10g}"


def written(track: str, begin: float, end: float, notes: Sequence[Sequence[float]]) -> str:
    """The line that writes these notes."""
    some = " ".join(f"{int(p)}@{beat(at)}+{beat(long)}v{beat(vel)}" for p, at, long, vel in sorted(notes, key=lambda n: (n[1], n[0])))  # fmt: skip
    return f"{track}: notes {beat(begin)} {beat(end)} {some}".rstrip()


def _drawn(*of: object) -> float:
    """A number from -1 to 1 that these always give, most often near the middle."""
    raw = hashlib.sha256(repr(of).encode()).digest()
    return sum(int.from_bytes(raw[4 * k : 4 * k + 4], "big") / 2**32 for k in range(4)) / 2 - 1


def swung(at: float, swing: float) -> float:
    """Where a hit goes: every second 16th comes later, or back into line. One between the 16ths stays."""
    place = round(at * 4)
    if place % 2 == 0 or abs(at - place / 4) > SNAP + (FULL - STRAIGHT) / 200:
        return at
    return (place - 1) / 4 + swing / 200


def _moved(edit: Edit, at: float, what: float, tempo: float) -> float:
    if "swing" in edit:
        at = swung(at, edit["swing"])
    ms = float(edit.get("late", 0)) + float(edit.get("loose", 0)) * _drawn("time", what, round(at, 3))
    return at + ms / 1000 * tempo / 60


def played(edit: Edit, notes: Sequence[Note], long: float, tempo: float, drums: bool) -> list[Note]:
    """These notes as the edit wants them, within `long` beats."""
    scale = pitches.key_in(str(edit.get("key", "")))
    out = list[Note]()
    for pitch, at, length, velocity in notes:
        new, was = int(pitch), at
        if not drums:
            new += int(edit.get("semitones", 0))
            if scale:
                new = scale.moved(new, int(edit.get("steps", 0)))
        velocity += float(edit.get("harder", 0)) + float(edit.get("accents", 0)) * _drawn("hard", pitch, round(at, 3))
        at = min(max(0.0, _moved(edit, at, pitch, tempo)), long - 0.01)
        length = min(max(0.02, length * float(edit.get("longer", 1))), long - at)
        if not 0 <= new <= 127:
            raise ProjectError(f"{pitches.named(new)} is out of reach")
        out.append([new, at, length if "longer" in edit or at != was else min(length, long - at), min(max(1.0, round(velocity)), 127.0)])  # fmt: skip
    return out


def _hits(edit: Edit, track: Track, begin: float, end: float, tempo: float) -> list[str]:
    """The lines that move an audio track's clips."""
    inside = sorted((c for c in track["clips"] if begin <= c["start"] < end and not c.get("off")), key=lambda c: c["start"])  # fmt: skip
    short = [c for c in inside if c["end"] - c["start"] <= HIT]
    if not short:
        raise chat_words.Never(f"{track['name']} is audio with many hits in one clip, and those can't be moved")
    name, goes = track["name"], dict[float, float]()
    for clip in short:
        goes[clip["start"]] = max(begin, begin + _moved(edit, clip["start"] - begin, 0.0, tempo))
    every, lines = sorted(track["clips"], key=lambda c: c["start"]), list[str]()

    def room(at: float, stop: float, to: float) -> tuple[float, float]:
        """Of a clip from `at` to `stop` that goes to `to`: what still plays when its neighbours stand where they will."""
        before = max((c["start"] for c in every if c["start"] < at), default=None)
        after = min((c["start"] for c in every if c["start"] >= stop - 1e-6), default=None)
        del before
        return at, min(stop, stop if after is None else at + goes.get(after, after) - to)

    later = [c for c in short if goes[c["start"]] > c["start"] + 1e-4]
    sooner = [c for c in short if goes[c["start"]] < c["start"] - 1e-4]
    for clip in [*reversed(later), *sooner]:  # the last one first, so that each finds its new place free
        at, stop = clip["start"], clip["end"]
        to = goes[at]
        _at, keeps = room(at, stop, to)
        if keeps < stop - 1e-4:
            lines.append(f"{name}: cut {beat(keeps)} {beat(stop)}")
        lines.append(f"{name}: move {beat(at)} {beat(min(keeps, stop))} to {beat(to)}")
    return lines


class Feel(Kind):
    name = "feel"
    does = frozenset({"play"})

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        bare = chat_checks.without_names(chat_checks.song_of(song), message)
        return bool(ASKS.search(bare))

    def forms(self, message: str, project: Project, song: Row) -> str:
        notes = [t["name"] for t in project.tracks if t["kind"] == "midi" and t["clips"]]
        return f"""{{"do":"play","track":T,"bars":[17,32],"swing":58,"loose":6}}  how the notes that are there are played. One or more of:
"swing": 50 straight, 54 a little, 58 clear, 66 triplets  "loose": timing at random, in ms. 4 a little, 10 like a person, 20 sloppy
"late": ms behind the beat, or minus for ahead of it  "accents": how much the velocities vary, 8 a little, 20 a lot  "harder": velocity up, or minus
"longer": 0.5 is half as long, 2 is twice  "semitones": 12 is an octave up  "steps": steps of the scale up, with "key":"F minor"
"track" may be "tracks" here too. Tracks with notes: {", ".join(notes) or "none"}. On the others only swing, loose and late can be changed."""

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        numbers = {k: raw[k] for k in FIELDS if raw.get(k) is not None}
        for key, value in numbers.items():
            low, high = FIELDS[key]
            if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
                raise ProjectError(f'"{key}" goes from {low:g} to {high:g}')
        if raw.get("key") and pitches.key_in(str(raw["key"])) is None:
            raise ProjectError(f"{raw['key']!r} is no key such as F minor")
        if "steps" in numbers and not raw.get("key"):
            raise ProjectError('"steps" needs a "key"')
        if not numbers and not raw.get("key"):
            raise ProjectError("it still needs what to change, such as swing")
        what = {"do": "play", **numbers, **({"key": raw["key"]} if raw.get("key") else {})}
        out, why = list[Edit](), ""
        for one in chat_words.spread_out({k: v for k, v in raw.items() if k not in FIELDS and k != "key"}, song):
            edit = {**what, "track": one["track"], **_bars(one, song)}
            try:
                self.lines(edit, project)
                out.append(edit)
            except chat_words.Never as no:  # of "all hats" the others can
                why = str(no)
        if not out:
            raise chat_words.Never(why)
        return out

    def lines(self, edit: Edit, project: Project) -> list[str]:
        track = next(t for t in project.tracks if t["name"] == edit["track"])
        first, last = edit.get("bars") or (1, -int(-project.end_beat() // BAR))
        begin, end = (first - 1) * BAR, last * BAR
        if track["kind"] == "audio":
            if asked := [k for k in OF_NOTES if k in edit]:
                raise chat_words.Never(f"{track['name']} is an audio track, so it has no notes for {asked[0]!r}")
            return _hits(edit, track, begin, end, project.tempo)
        if track["kind"] != "midi" or not (notes := notes_of(track, begin, end)):
            raise chat_words.Never(f"{track['name']} has no notes there")
        drums = any("rack" in d or d["tag"] == "DrumGroupDevice" for d in track["devices"])
        if drums and ("semitones" in edit or "steps" in edit):
            raise chat_words.Never(f"the notes of {track['name']} are drums, and another note is another drum")
        out = list[str]()  # clip by clip, so that what is empty stays empty
        for clip in track["clips"]:
            a, b = max(begin, clip["start"]), min(end, clip["end"])
            if a < b and not clip.get("off") and (its := notes_of(track, a, b)):
                out.append(written(track["name"], a, b, played(edit, its, b - a, project.tempo, drums)))
        return out

    def plain(self, edit: Edit) -> str:
        said = list[str]()
        if "swing" in edit:
            said.append("straight" if edit["swing"] <= STRAIGHT + 1 else f"{edit['swing']:g}% swing")
        if "loose" in edit:
            said.append(f"timing loose by up to {edit['loose']:g} ms")
        if edit.get("late"):
            said.append(f"{abs(edit['late']):g} ms {'behind' if edit['late'] > 0 else 'ahead of'} the beat")
        if "accents" in edit:
            said.append(f"velocities vary by up to {edit['accents']:g}")
        if edit.get("harder"):
            said.append(f"velocity {abs(edit['harder']):g} {'up' if edit['harder'] > 0 else 'down'}")
        if "longer" in edit:
            said.append(f"notes {edit['longer']:g} times as long")
        if edit.get("semitones"):
            n = edit["semitones"]
            far = f"{abs(n) // 12:g} octave{'s' * (abs(n) > 12)}" if n % 12 == 0 else f"{abs(n):g} semitone{'s' * (abs(n) != 1)}"  # fmt: skip
            said.append(f"{far} {'up' if n > 0 else 'down'}")
        if edit.get("steps"):
            said.append(f"{abs(edit['steps']):g} steps {'up' if edit['steps'] > 0 else 'down'}")
        if edit.get("key"):
            said.append(f"in {pitches.key_in(edit['key'])}")
        return f"{edit['track']}: {', '.join(said)}{_place(edit)}"

    def ways(self, message: str, song: Row) -> tuple[str, ...]:
        """Without a size there is more than one good answer."""
        bare = chat_checks.without_names(chat_checks.song_of(song), message)
        if re.search(r"\d|octave|semitone|step|transpose|on the grid|quanti|\bmore straight|straighten", chat_checks.SPAN.sub("", re.sub(r"\bbars?\s+\d+", "", bare))):  # fmt: skip
            return ()
        return ("mostly with swing", "mostly with loose timing and accents, like a person", "clearly more than one would dare at first")  # fmt: skip


def _bars(raw: Edit, song: Row) -> Edit:
    if not raw.get("bars"):
        return {}
    first, last = raw["bars"]
    if type(first) is not int or type(last) is not int or not 1 <= first <= last <= song["bars"]:
        raise ProjectError(f"the bars go from a first to a last one, up to {song['bars']}")
    return {"bars": [first, last]}


def _place(edit: Edit) -> str:
    if not edit.get("bars"):
        return ""
    first, last = edit["bars"]
    return f", bar {first}" if first == last else f", bars {first} to {last}"


KIND = Feel()
