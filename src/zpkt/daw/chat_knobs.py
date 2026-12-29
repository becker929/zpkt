"""A knob of a plug-in that is in the song already: "Decapitator's drive to 40%", "open the filter of the bass synth".

A kind of edit of `zpkt daw chat` (zpkt.daw.chat_kinds). The plug-in itself says what its knobs are called and show; the program
in Rust reads them and turns them (`zpkt-project/src/knobs.rs` and `turns.rs`). A knob is turned for the whole song.

**What newly leaves this machine**, once "knobs" stands in `daw_chat_tells`: for the tracks that the message is about, the names
of their plug-ins and of at most 16 knobs each, with where each knob stands and what it goes from and to. No path, no preset,
no sample's or wavetable's name, no saved state and no sound: such a knob is left out (`Knobs::about`).

    {"do": "knob", "track": "Bass", "device": "Decapitator", "knob": "Drive", "to": "40 %"}      or "by": "+10 %"
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from zpkt.daw import chat_checks, chat_punch, chat_words, in_rust
from zpkt.daw.chat_kinds import Edit, Kind
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.say_several import Message

Row = dict[str, Any]
MOST_PLUGS = 8  # plug-ins whose knobs are told for one message
NAMES = (  # what a knob is called, and hardly anything else in a song
    r"knobs?|drive|cut-?off|resonance|threshold|ratio|attack|release time|decay|sustain|detune|unison|saturation|feedback"
    r"|depth|lfo|dry/?wet|portamento|glide|ceiling|knee|osc(?:illator)?s?"
)
KNOB = re.compile(rf"\b(?:{NAMES})\b|\bmix\b(?= (?:to|at|up|down)\b)", re.I)
THERE = re.compile(  # it is there already. "Drive the kick" and "more drive" add a device (zpkt.daw.chat_punch), by dB
    r"\bknobs?\b|\d\s*(?:%|percent)|(?:\bthe|\bits|\bless|'s) (?:drive|saturation)\b|\b(?:drive|saturation) (?:of|up|down|at|to \d)",
    re.I,
)
PANS = 'The edit "pan" moves a whole track. A pan in this list moves only its part of the sound, such as one oscillator: that is a "knob".'
ON = re.compile(r"^\W*(?:and |a |an |now |even |still |just |make (?:it|that) )*(?:bit |little |lot |touch |much |way |too )*"
                r"(?:more|less|again|further|higher|lower|up|down|back|half|twice|too much|not enough)\b", re.I)  # fmt: skip
SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|db|k?hz|m?s\b)", re.I)
LOOSE = frozenset(
    ["a", "at", "bit", "by", "in", "it", "little", "more", "less", "of", "off", "on", "out", "the", "to", "turn", "up"]
)
GENERIC = frozenset(  # words in the names of plug-ins that people use for other things
    [
        "audio",
        "band",
        "bass",
        "bit",
        "bus",
        "chorus",
        "clip",
        "clipper",
        "compressor",
        "crush",
        "delay",
        "desk",
        "dist",
        "distortion",
        "drum",
        "drums",
        "dynamics",
        "effect",
        "eq",
        "filter",
        "flanger",
        "free",
        "gain",
        "gate",
        "glue",
        "kick",
        "lead",
        "limiter",
        "master",
        "mix",
        "multi",
        "multiband",
        "native",
        "pad",
        "phaser",
        "plate",
        "pro",
        "reverb",
        "room",
        "sat",
        "saturator",
        "shaper",
        "sound",
        "stereo",
        "synth",
        "tape",
        "the",
        "transient",
        "tremolo",
        "tube",
        "utility",
        "verb",
        "vintage",
        "vocal",
        "wide",
    ]
)


def _long_words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z]+", text.lower()) if len(word) > 2}


def _named(message: str, name: str) -> bool:
    """Does the message name this plug-in: all of its name, or a word that is no other thing's?"""
    said, its = re.findall(r"\w+", message.lower()), re.findall(r"\w+", name.lower())
    if not its:
        return False
    whole = any(said[at : at + len(its)] == its for at in range(len(said)))
    return (whole and set(its) - GENERIC != set()) or any(
        len(word) > 3 and word not in GENERIC and word in said for word in its
    )


class Knobs(Kind):
    name = "knobs"
    does = frozenset({"knob"})
    leaves = (
        "the names of the plug-ins on the tracks you talk about, and the names and values of up to 16 knobs of each"
    )

    def __init__(self) -> None:
        self._before: list[str] = []  # tracks whose knobs the last message turned
        self._turned: set[str] = set()  # and the words that name those knobs

    def wanted(self, message: str, song: Row, before: Sequence[Row]) -> bool:
        last = before[-1].get("edits", []) if before else []
        self._before = [edit["track"] for edit in last if edit.get("do") == "knob"]
        self._turned = {word for edit in last if edit.get("do") == "knob" for word in _long_words(edit.get("knob", ""))}
        if self._before and (ON.match(message) or self._turned & _long_words(message)):
            return True
        if not any(track.get("plugs") for track in song["tracks"]):
            return False
        known = {name for track in song["tracks"] for name in track.get("plugs", [])}
        names = {track["name"].lower() for track in song["tracks"]}
        if any(_named(message, name) and name.lower() not in names for name in known):
            return True
        bare = chat_checks.without_names(chat_checks.song_of(song), message)
        if chat_punch.COMPRESS.search(bare) or chat_punch.DRIVE.search(bare):
            return bool(THERE.search(bare))
        return bool(KNOB.search(bare))

    def forms(self, message: str, project: Project, song: Row) -> str:
        rows, more = self._rows(message, project, song)
        told = [_said(row) for row in rows]
        if any("pan" in re.findall(r"[a-z]+", knob["name"].lower()) for row in rows for knob in row["knobs"]):
            told.append(PANS)
        if more:
            told.append(f"(and {more} more plug-ins: say which one is meant, if it is none of these)")
        return f"""{{"do":"knob","track":T,"device":D,"knob":K,"to":"40 %"}}  a knob of a plug-in, for the whole song. "to" is a value as the \
knob shows it, or in percent of its way
{{"do":"knob","track":T,"device":D,"knob":K,"by":"+10 %"}}  from where it is now
Only these knobs are there, each with its value now and what it goes from and to. Use their names to the letter. A knob can't change for \
some bars only.
{chr(10).join(told) or "No plug-in on these tracks has a knob."}"""

    def _rows(self, message: str, project: Project, song: Row) -> tuple[list[Row], int]:
        """The plug-ins that the message is about with their knobs, and how many more there would be."""
        out = list[Row]()
        tracks = _about(message, song, self._before)
        for track in tracks:
            out += [row for row in in_rust.knobs(project.dir, track, message) if row.get("knobs")]
        named = [row for row in out if _named(message, row["key"]) or _named(message, row["device"].split("/")[-1])]
        said = {word.lower() for word in re.findall(r"\w+", message)}
        with_it = [r for r in out if any(said & set(re.findall(r"\w+", k["name"].lower())) - LOOSE for k in r["knobs"])]
        out = (
            named or with_it or out
        )  # a plug-in without the knob that the message names is none of the model's business
        return out[:MOST_PLUGS], len(out[MOST_PLUGS:])

    def edits(self, raw: Edit, project: Project, song: Row) -> list[Edit]:
        track, device, knob = (str(raw[key]).strip() for key in ("track", "device", "knob"))
        if raw.get("bars"):
            raise chat_words.Never("a plug-in's knob can be turned for the whole song only, not for some bars")
        if ("to" in raw) == ("by" in raw):
            raise ProjectError('a knob has either "to" or "by"')
        by = str(raw.get("by", "")).strip().replace("\u2212", "-")
        value = str(raw["to"]).strip() if "to" in raw else by.lstrip("+-").strip()
        line = f"{track}/{device}.{knob}{'=' if 'to' in raw else '-=' if by.startswith('-') else '+='}{value}"
        if ";" in line:
            raise ProjectError("a knob's name and value have no ';' in them")
        now = _place(project, track, device, knob)
        _data, (kept,) = in_rust.edited(project.dir, project.data, [line])
        hit = re.search(r"\((.*): ([^:]*)\)$", kept)
        called, shows = (hit[1], hit[2]) if hit else (knob, value)
        if now == shows:
            raise ProjectError(f"{called} is at {shows} already")
        return [{"do": "knob", "track": track, "device": device, "knob": called, **({"from": now} if now else {}), "to": shows,
                 "line": kept if ";" not in kept else kept.split(" (")[0]}]  # fmt: skip

    def lines(self, edit: Edit, project: Project) -> list[str]:
        return [edit["line"]]

    def plain(self, edit: Edit) -> str:
        was = f" (it was {edit['from']})" if edit.get("from") else ""
        return f"{edit['knob']} of {edit['device']} on {edit['track']} at {edit['to']}{was}"

    def doubt(self, message: str, raw: Edit, edit: Edit, project: Project) -> str:
        """A plug-in that is switched off, or a value that the message has otherwise."""
        its = [d for d in project.track(edit["track"])["devices"] if d["name"] == edit["device"]]
        if its and not any(d["on"] for d in its):
            return f"{edit['device']} is switched off, so nobody hears it"
        said = {float(n) for n in SIZE.findall(message)}
        wrote = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", str(raw.get("to", raw.get("by"))))}
        return f"you didn't say {raw.get('to', raw.get('by'))}" if said and wrote and not said & wrote else ""

    def told(self, edit: Edit) -> Edit:
        return {key: value for key, value in edit.items() if key != "line"}


def _about(message: str, song: Row, before: Sequence[str]) -> list[str]:
    """The tracks that a message is about: those with a plug-in that it names, those that it names and what they play into,
    those of the message before, or else all that are heard."""
    tracks = {track["name"]: track for track in song["tracks"]}
    with_named = [name for name, t in tracks.items() if any(_named(message, plug) for plug in t.get("plugs", []))]
    said = Message(chat_checks.song_of(song), message)
    out = list(dict.fromkeys(name for _a, _b, found in said.hits for name in found if name in tracks))
    if out:
        for name in out:  # it grows: the kick, its bus, and what that plays into
            into = tracks[name].get("into")
            if into in tracks and tracks[into]["kind"] != "main" and into not in out:
                out.append(into)
        both = [name for name in out if name in with_named]
        return both or out
    return with_named or list(before) or [name for name, t in tracks.items() if t.get("plugs") and t.get("heard")]


def _place(project: Project, track: str, device: str, knob: str) -> str:
    """What a knob shows now, "" where that cannot be said."""
    for row in in_rust.knobs(project.dir, f"{track}/{device}", knob):
        for one in row.get("knobs", []):
            if knob.lower() in (one["name"].lower(), f"{one['name']} ({one['group']})".lower()):
                return str(one["shows"])
    return ""


def _said(row: Row) -> str:
    knobs = (
        f"{k['name']}{' (' + k['group'] + ')' if k['group'] else ''} {k['shows']} [{k['goes']}]" for k in row["knobs"]
    )
    return f"{row['track']}, {row['key']}: {'; '.join(knobs)}"


KIND = Knobs()
