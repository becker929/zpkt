"""zpkt.daw.chat in Rust (zpkt-daw/crates/zpkt-chat) against Python's: the same sentences, edits and answers go through each
part of both, and the same conversations through both commands. The model is invented, and answers both alike."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import itertools
import json
import os
import platform
import re
import struct
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw import test_chat_beats
from tests.daw.chat_ported import newer
from tests.daw.chat_song import KEY, OpenRouter, Says, a_song
from tests.daw.test_chat import big_song, level, lines
from tests.daw.test_chat_beats import BACK, HALF, TRY, says, shift
from tests.daw.test_chat_kinds import everyday
from tests.daw.test_chat_meanings import THE_DRUM, means, mute
from tests.daw.test_chat_order import COUNTED, OTHER
from tests.daw.test_chat_play import EDITS, PLAYS
from tests.daw.test_chat_punch import HARDER, with_one
from tests.daw.test_chat_solo import NO_SOLOS, SOLOS
from tests.daw.test_drive_in_rust import with_a_saturator
from tests.daw.test_offline import SERVER
from tests.daw.words_door import sentences
from zpkt.ableton_live import config
from zpkt.app import chat_page
from zpkt.app.outline import outline
from zpkt.daw import (
    chat,
    chat_beats,
    chat_checks,
    chat_cli,
    chat_ears,
    chat_heard,
    chat_hears,
    chat_kinds,
    chat_knobs,
    chat_order,
    chat_play,
    chat_punch,
    chat_solo,
    chat_tracks,
    chat_words,
    edits,
    offline,
    openrouter,
    runs,
    say_several,
    timeline,
)
from zpkt.daw.model import Project, ProjectError

Row = dict[str, Any]
REPO = Path(__file__).parents[2]
PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
DOOR = Path(PROGRAM).parent / "examples" / "chat_door"
pytestmark = [
    pytest.mark.skipif(not PROGRAM or not DOOR.exists(), reason="ZPKT_RUST_PROGRAM names no program"),
    pytest.mark.skipif(bool(newer()), reason=f"changed in Python since the port: {', '.join(newer())}"),
]


# ---- the parts -----------------------------------------------------------------------------------------------------------


class Door:
    def __init__(self) -> None:
        self.runs = subprocess.Popen([DOOR], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(self, call: str, **more: Any) -> Any:
        assert self.runs.stdin and self.runs.stdout
        self.runs.stdin.write(json.dumps({"call": call, **more}) + "\n")
        self.runs.stdin.flush()
        return json.loads(self.runs.stdout.readline())["done"]


@pytest.fixture
def door() -> Iterator[Door]:
    one = Door()
    yield one
    assert one.runs.stdin and one.runs.stdout
    one.runs.stdin.close()
    one.runs.wait(timeout=10)
    one.runs.stdout.close()


@contextlib.contextmanager
def telling(*kinds: str) -> Iterator[None]:
    """These kinds stand in `daw_chat_tells`, on Python's side."""
    with pytest.MonkeyPatch.context() as m:
        m.setenv("ZPKT_DAW_CHAT_TELLS", ",".join(kinds))
        config.rig.cache_clear()
        yield
    config.rig.cache_clear()


def as_json(value: Any) -> Any:
    return json.loads(json.dumps(value))


SONGS: list[list[str]] = [
    [], ["Tops.on=false", "Pad.on@ 0:off 48:on"], ["Hats.volume=-70dB", "Clap.pan=-0.3"], ["Hats: cut 0 96", "Pad.send1=-3dB"],
    ["Kick: cut 48 64", "Hats: cut 48 64", "Clap: cut 48 64", "Pad: cut 48 64"],
]  # fmt: skip


@pytest.fixture
def songs(tmp_path: Path) -> list[Project]:
    """Some with a compressor and a Saturator, which new ones are made from, with a plug-in, and with many tracks."""
    song = a_song(tmp_path)
    out = [edits.apply(song, some) for some in SONGS]
    for one in (out[1], out[3]):
        add = with_devices(Project(one.dir, one.data))
        add.track("Kick")["devices"].append(plug("Velvet Toy"))
        add.track("Pad")["devices"].append(plug("Big Reverb"))
    big_song(out[4])
    song.save()
    return out


def with_devices(song: Project) -> Project:
    """A compressor and a Saturator on the pad, both switched off."""
    song.save()
    made = with_a_saturator(with_one.__wrapped__(song))  # type: ignore[attr-defined]
    song.data["tracks"] = made.data["tracks"]
    return song


def plug(name: str) -> Any:
    return {"index": 0, "on": True, "automated": False, "kind": "vst3", "name": name, "tag": "PluginDevice", "path": "/no.vst3",
            "xml": "", "print": "p", "state": ""}  # fmt: skip


def of(song: Project) -> Row:
    return {"dir": str(song.dir), "data": song.data}


def test_the_rules_are_the_same() -> None:
    assert (REPO / "zpkt-daw/crates/zpkt-chat/src/rules.txt").read_text() == chat_words.RULES


def test_the_song_is_told_alike(door: Door, songs: list[Project]) -> None:
    for song in songs:
        state = chat_words.state(song)
        assert door.ask("song", project=of(song)) == [as_json(state), chat_words.told(state)]


MESSAGES = [
    "make the drop bigger", "can you make the kick punchier?", "darker intro", "thin the pad", "kick and clap tighter", "a bit more",
    "mute the pad, the drop feels empty", "what is in bars 9 to 12?", "mute all vocals, and the kick up 1 dB",
    "Kick down 1 dB. Mute the clap in bar 9. Pad down 1 dB.", "the pad up 1 dB in the break", "all hats down 2 dB in bars 17 to 24",
    "no, only 2 dB down", "hats down 2 dB in total", "hats down 2 dB, kick down 3 dB", "pad 30% left", "tops down 2 dB",
    "make bars 9 – 12 and 13-16 warmer; then fade out from 20 to 24\nand back", "drop the hats 2 dB in the second verse",
    "hats down 2 dB in the drop", "mute the pad in the drop, and in verse 2", "the drop is bars 9 to 12", "Verse: bars 2-9. Chorus: bars 10-14",
    "intro 1-16, second drop: 17 – 24", "bars 17 to 22 are the build", "drop 2 is 9 to 12", "drop 2 to 4 dB off the hats", "drop 2-3 dB",
    "repeat the kick of bars 9 to 12 through the whole song", "loop bars 1-8 of the hats until bar 24", "copy the clap from bars 9 to 12 over bars 1 to 8",
    "let the kick play what the clap plays", "loop the pad 4 times", "the clap of bar 9 every 4 bars", "take the kick out every 8 bars",
    "copy the clap from bars 9 to 12 to bar 1", "mute the pad until bar 9", "kick up, all the way", "loop it until the end",
    "compress the kick", "make the kick punchier", "the kick should hit harder, give me seven ideas", "three ways to compress the kick",
    "drive the kick harder, four versions", "saturate the kick with 6 dB of drive", "I like C, give me four more ideas like it",
    "kick up 2 dB so that it hits harder", "the kick is too heavy", "I'm clipping, bring the master down 1.5 dB", "clip the kick, ratio 8:1",
    "compress the kick, ratio 4 to 1", "round: 8 options for a fatter kick", "Clip it! 3 dB", "glue the drums together",
    "velvet toy a bit warmer", "cutoff of the pad to 2 kHz", "less resonance", "turn the drive on the pad down a bit", "20% more drive on the pad",
    "a bit less", "Too much!", "even more", "big reverb wetter", "the attack of the clap", "mix up a bit", "the reverb of the toy",
    "unmute all tracks", "Please unmute everything", "unmute all tracks, the click too", "unmute all tracks and Spare", "unmute all tracks, also the empty ones",
    "mute every track", "unmute the click and mon A", "all of them on", "yes", "ok do it", "yes but 2 dB", "Sounds good, please",
]  # fmt: skip
BEFORE: list[list[Row]] = [
    [],
    [{"message": "hats down 2 in bars 13 to 16", "edits": [level("Hats", -2, 13, 16)], "said": "", "kept": "after"}],
    [{"message": "make the kick punchier", "edits": [{"do": "knob", "track": "Pad", "device": "Velvet Toy", "knob": "Drive", "to": "80 %", "line": "Pad/x.param1=0.8"}],
      "said": "", "kept": "after"},
     {"message": "is the pad harsh?", "edits": [{"do": "eq", "track": "Pad", "band": "bell", "hz": 55, "db": -3.5, "bars": [1, 8]}], "said": "7.1 dB", "here": True, "kept": "before"},
     {"message": "and now?", "edits": [], "said": "7.1 dB", "here": True},
     {"message": "turn it", "edits": [{"do": "knob", "track": "Kick", "device": "Velvet Toy", "knob": "Drive", "to": "80 %", "line": "Pad/x.param1=0.8"}], "said": "", "kept": "after"}],
    [{"message": "bigger", "edits": [], "said": "", "kept": "A", "versions": [{"name": "A", "edits": [level("Kick", 2)]}]},
     {"message": "how loud is it?", "edits": [], "said": "Quite."}, {"message": "pad é up", "edits": [level("Pad", 1)], "said": "", "kept": "before"}],
]  # fmt: skip


SECTIONS: list[dict[str, list[int]]] = [
    {},
    {"drop": [13, 24], "verse 2": [5, 8]},
    {"drop 2": [17, 24], "drop": [9, 12], "intro": [1, 8]},
]


def test_a_message_is_understood_alike(door: Door, songs: list[Project]) -> None:
    for n, text in enumerate([*itertools.chain(*zip(*[MESSAGES] * 7, strict=True)), *sentences()]):
        song, before, tells = songs[n % len(songs)], BEFORE[n % 4], ["knobs"] * (n % 3)
        sections = SECTIONS[n % 3]
        state = {**chat_words.state(song), "sections": {name: (a, b) for name, (a, b) in sections.items()}}
        its, roles = chat_checks.song_of(state), {t["role"] for t in state["tracks"]}
        with telling(*tells):
            (*earlier, last) = chat_words.question(text, before, state)
        want = [chat_checks.vague(its, text), chat_checks.left_out(its, text, [], roles), [earlier, last[1]],
                chat_words.parts_of(text), chat_words.sentences(text), offline.why_not(its, text), chat_words.parts_named(text, state["bars"]),
                chat_words.places_of(text, state), chat_checks.sized(its, text), [chat_checks.without_names(its, text, main) for main in (True, False)],
                bool(chat_hears.YES.fullmatch(text))]  # fmt: skip
        got = door.ask("text", project=of(song), text=text, before=before, sections=sections, tells=tells)
        assert got == as_json(want), text


def test_which_kinds_a_message_needs(door: Door, songs: list[Project]) -> None:
    in_python = {kind.name for kind in chat_kinds.every()}
    for song, before in itertools.product(songs, BEFORE):
        state = chat_words.state(song)
        for text in MESSAGES:
            want = []
            for kind in chat_kinds.every():
                forms = "" if kind.leaves else kind.forms(text, song, state)
                want.append(
                    [kind.name, kind.wanted(text, state, before), list(kind.ways(text, state)), forms, kind.leaves]
                )
            about = chat_knobs._about(text, state, ["Clap"])
            got = door.ask("kinds", project=of(song), text=text, before=before, tells=["Clap"])
            got[0] = [row for row in got[0] if row[0] in in_python]
            assert got == as_json([want, about]), text


def test_what_a_sound_goes_without_is_told_alike(door: Door) -> None:
    out, less = "left out, zpkt daw cannot play it yet", "played without what zpkt daw cannot play yet"
    rows = [f"{out}: A: Gate", f"{out}: B: x: Rack, Gate", f"{less}: Bus: Gate, Echo", f"{less}: Main: Gate", *(f"{out}: Rack {n}: Drum Rack" for n in range(4))]  # fmt: skip
    hush = [
        [name, why]
        for name, why in zip("ABCDEF", ["it is muted", "nothing plays on it", "Bus is muted"] * 2, strict=True)
    ]
    for picks in itertools.product([True, False], repeat=5):
        some = [row for row, pick in zip(rows, [*picks[:4], *[picks[4]] * 4], strict=True) if pick]
        for last, edited in itertools.product([[], some, some[1:]], [[], ["B: x"], ["Rack 3", "Main"], list("ABCDEF")]):
            gone = [[found for line in of_them if (found := chat_ears.gone(line))] for of_them in (some, last)]
            quiet = hush[: len(some)]
            want = [gone[0], chat_ears.missing(*gone, edited), chat_ears.hushed([(a, b) for a, b in quiet], len(edited))]  # fmt: skip
            got = door.ask("gone", lines=[*some, "Main: /a/b.wav"], last=last, edited=edited, hush=quiet)
            assert got == as_json(want), (some, last, edited)


def test_what_was_said_and_measured_before(door: Door) -> None:
    prompts = [f"the drop is bars {n} to {n + 8}" if n % 3 else f"hats down {n} dB" for n in range(1, 80)]
    made = [{"do": "eq", "track": "é", "hz": 55, "db": -3.5, "bars": [1, 8]}, level("Pad", 2, 1, 4)]
    for some, edits_ in ((prompts, made), (prompts[:3], []), ([], made[:1])):
        assert door.ask("said", prompts=some, edits=edits_) == [
            chat_hears.said_before(some),
            chat_hears.left_here(edits_),
        ]


def test_the_bars_that_have_sound_are_measured_alike(door: Door, tmp_path: Path) -> None:
    beat = np.arange(round(20.3 * 44100)) / 44100
    for n, tempo in enumerate((240.0, 128.0, 97.3)):
        loud = np.where((beat // 3) % 2 == n % 2, 0.5, 0.0009) * np.sin(2 * np.pi * 200 * beat)
        sf.write(tmp_path / "song.wav", np.stack([loud * (n > 0), loud], axis=1), 44100, subtype="FLOAT")
        want = chat_page.loud_bars(tmp_path / "song.wav", tempo)
        assert door.ask("loud", text=str(tmp_path / "song.wav"), tempo=tempo) == want and want
    assert door.ask("loud", text=str(tmp_path / "none.wav"), tempo=120) is chat_page.loud_bars(tmp_path / "none.wav", 120.0) is None  # fmt: skip


RAWS: list[Row] = [
    level("Hats", -2, 13, 16), level("kick", 1), level("Snare", -3), level("Tops", -2), level("Main", -1), level("Pad", 40),
    {"do": "level", "track": "Pad", "to": -6}, {"do": "level", "track": "Pad", "to": {"halfway": ["Kick", "Clap"]}},
    {"do": "level", "tracks": {"role": ["hats", "clap"]}, "by": -2}, {"do": "mute", "tracks": {"role": "vocal"}, "bars": [13, 16]},
    {"do": "mute", "tracks": {"silent_in": [9, 12]}}, {"do": "mute", "tracks": {"colour": "red"}},
    {"do": "level", "tracks": {"quieter_than": "Clap", "leave_out": "loudest"}, "by": 1}, {"do": "level", "tracks": {"only": "2 quietest", "but_not": ["Pad"]}, "by": 1},
    {"do": "level", "tracks": {"sends_to": "Reverb"}, "by": 1.5}, {"do": "level", "tracks": {"plays_in": [9, 12]}, "by": -1, "bars": [9, 12]},
    {"do": "mute", "track": "Kick", "bars": [13, 16]}, {"do": "unmute", "track": "Kick"}, {"do": "unmute", "track": "Pad", "bars": [1, 24]},
    {"do": "eq", "track": "Pad", "band": "hp", "hz": 200}, {"do": "eq", "track": "Pad", "band": "hp", "hz": 200, "bars": [1, 24]},
    {"do": "eq", "track": "Pad", "band": "bell", "hz": 330, "db": -12, "bars": [13, 16]}, {"do": "eq", "track": "Main", "band": "highshelf", "hz": 8000, "db": 2},
    {"do": "pan", "track": "Pad", "side": "right", "far": 30, "unit": "%"}, {"do": "pan", "track": "Hats", "side": "left", "far": 100, "bars": [9, 16]},
    {"do": "send", "track": "Hats", "return": "Reverb", "to": -10}, {"do": "send", "track": "Pad", "return": "Reverb", "by": 3, "bars": [9, 12]},
    {"do": "send_off", "track": "Pad", "return": "Reverb"}, {"do": "send", "track": "Pad", "return": "Echo", "to": -3},
    {"do": "cut", "track": "Clap", "bars": [9, 10]}, {"do": "copy", "track": "Clap", "bars": [9, 10], "goal": 1}, {"do": "move", "track": "Clap", "bars": [9, 10], "goal": 3},
    {"do": "fade_out", "track": "Pad", "bars": [21, 24]}, {"do": "fade_in", "track": "Hats", "bars": [1, 4]}, {"do": "fade", "track": "Kick", "from": -10, "to": 0, "bars": [1, 8]},
    {"do": "tempo", "to": 130}, {"do": "level", "track": "Pad"}, {"do": "level", "track": "Pad", "by": "2"}, {"do": "mute", "track": "Kick", "bars": [30, 40]}, {"track": "A"},
    {"do": "level", "track": "Hats", "by": -2, "bars": "13-16"}, {"do": "level", "track": ["Hats", "Kick"], "by": -2}, {"do": "mute", "track": "Kick", "bars": 9},
    {"do": "unmute", "tracks": {"not_role": []}}, {"do": "mute", "tracks": {"not_role": []}}, level("Click", 1), {"do": "unmute", "track": "Spare"},
    {"do": "repeat", "track": "Hats", "bars": [1, 4], "into": [1, 30]}, {"do": "repeat", "track": "Kick", "onto": "Clap", "bars": [1, 24], "into": [1, 24]},
    {"do": "repeat", "track": "Hats", "onto": "Clap", "bars": [1, 1], "into": [8, 24], "every": 8}, {"do": "repeat", "tracks": {}, "bars": [9, 16], "into": [25, 40]},
    {"do": "repeat", "track": "Hats", "bars": [8, 8], "into": [8, 24], "every": 8}, {"do": "repeat", "tracks": {"role": "hats"}, "bars": [1, 8], "into": [17, 24]},
    *({"do": "repeat", **edit} for edit in (
        {"track": "Clap", "bars": [1, 8], "into": [9, 24]}, {"track": "Flute", "bars": [1, 8], "into": [9, 24]}, {"track": "Kick", "onto": "Tops", "bars": [1, 8], "into": [9, 24]},
        {"track": "Kick", "bars": [1, 80], "into": [9, 24]}, {"track": "Kick", "bars": [1, 8]}, {"track": "Kick", "bars": [1, 8], "into": [9, 24], "every": 4},
        {"track": "Kick", "bars": [1, 8], "into": [1, 8]}, {"track": "Kick", "bars": [1, 8], "into": [1.0, 8]}, {"track": "Pad", "bars": [9, 12], "into": [13, 700]},
        {"track": "Reverb", "bars": [1, 8], "into": [9, 24]}, {"track": "Pad", "onto": "Nobody", "bars": [1, 8], "into": [9, 24]}, {"track": "Pad", "bars": [11, 14], "into": [15, 20]},
    )),
    HARDER, {**HARDER, "amount": 12, "mix": 40, "attack": 1}, {"do": "compress", "track": "Kick", "threshold": -20, "ratio": 4, "amount": 3}, {**HARDER, "bars": [9, 12]},
    {"do": "compress", "track": "Pad"}, {**HARDER, "attack": 900}, {**HARDER, "ratio": "4"}, {**HARDER, "tracks": {"role": ["hats", "clap"]}, "track": None}, {**HARDER, "mix": True},
    *({"do": do, "track": "Kick", **more} for do in ("drive", "clip") for more in ({"amount": 6}, {"amount": 20, "mix": 40}, {}, {"amount": 4, "bars": [1, 24]}, {"amount": 60})),
]  # fmt: skip


def of_edits(
    song: Project, text: str, raws: list[Row], before: list[Row], last: list[int] | None, one_of: bool, **more: Any
) -> list[Row]:
    state, out = {**chat_words.state(song), **more}, list[Row]()
    its, into = chat_checks.song_of(state), {t["name"]: t.get("into") for t in state["tracks"]}
    sound, _rate = sf.read(_alone(song), dtype="float32")
    for raw in raws:
        kind = chat_kinds.of(raw)
        try:
            made = kind.edits(raw, song, state) if kind else chat_words.edits_of(raw, state)
            made = (
                [kind.fits(edit, lambda _track: (np.ascontiguousarray(sound.T), 44100)) for edit in made]
                if kind
                else made
            )
            done, written = chat_words.tried(song, made)
        except (ProjectError, KeyError) as why:
            out.append({"no": str(why), "never": isinstance(why, chat_words.Never)})
            continue
        after = chat_words.state(done)
        both = [(raw, edit) for edit in made]
        found = chat_checks.doubts(its, text, both, before, into, one_of=one_of)
        at = [next(n for n, edit in enumerate(made) if edit is one) for one, _why in found]
        out.append(as_json({
            "made": made, "lines": written, "words": chat_words.in_words(made, state, after),
            "short": chat_words.in_words(made, state, after, short=True), "told": [_told(made), _told(made, "knobs")],
            "doubt": [kind.doubt(text, raw, edit, song) if kind else "" for edit in made],
            "round": chat_words.for_a_round(made, after, chat_words.place_of(made, after, last), 8), "alone": chat_checks.left_alone(state, text, made),
            "plain": [chat_words.in_plain(edit) for edit in made], "place": chat_words.place_of(made, after, last),
            "hush": chat_ears.unheard(made, state, after), "said": chat_checks.as_said(its, text, made),
            "doubts": [[n, why] for n, (_edit, why) in zip(at, found, strict=True)],
        }))  # fmt: skip
    return out


def _alone(song: Project) -> str:
    """A track by itself, as a render of it is: two sides, and one of them is quieter here."""
    file = song.dir / "alone.wav"
    if not file.is_file():
        kick, rate = sf.read(song.dir.parent / "private folder/Kick.wav")
        sf.write(file, np.stack([kick, 0.6 * kick], axis=1), rate, subtype="FLOAT")
    return str(file)


def _told(made: list[Row], *tells: str) -> list[Row]:
    with telling(*tells):
        return [chat_kinds.told(edit) for edit in made]


def test_an_edit_becomes_the_same_and_is_doubted_alike(door: Door, songs: list[Project]) -> None:
    more = ["hats down 2 dB in bars 13 to 16", "hats down 2 dB", "a bit less than that", "loop bars 1 to 4 of the kick until bar 20", "compress the kick, ratio 8:1"]  # fmt: skip
    for n, text in enumerate([*MESSAGES, *more]):
        for song, before in [(songs[n % len(songs)], BEFORE[n % 4])]:
            last = [[15, 18], None, [9, 12]][n % 3]
            want = of_edits(song, text, RAWS, before, last, one_of := n % 5 == 1)
            got = door.ask("edits", project=of(song), text=text, edits=RAWS, before=before, last=last, one_of=one_of, sound=_alone(song))  # fmt: skip
            for raw, own, other in zip(RAWS, want, got, strict=True):
                assert other == own, (text, raw)


SHIFTS: list[Row] = [
    *({"do": "shift", "track": "Pad", **more} for more in (
        {"by": 1}, {"by": -1}, {"by": 0.5}, {"by": 0}, {"by": 1 / 3, "clip": [11, 2.5]}, {"clip": [1, 1], "to": [1, 2]}, {"clip": [1, 1], "to": [1, 4.75]}, {"clip": 21, "to": 5},
        {"bars": [21, 22], "by": -80}, {"bars": [21, 22], "by": -1}, {"bars": [21, 22], "to": [5, 3], "copy": True}, {"bars": [21, 21], "by": 1}, {"clip": [2, 1], "by": 1}, {"bars": [5, 6], "by": 1},
        {"by": "1"}, {"by": True}, {"to": [1, 5.5]}, {"to": [0, 1]}, {"to": [1.0, 1]}, {"by": -400}, {"by": 1e6}, {"to": 9999}, {"bars": [1, 90], "by": 1}, {"bars": [4, 1], "by": 1}, {},
        {"clip": [1, 1], "by": -2}, {"by": 8, "copy": False}, {"by": 4, "copy": True, "to": None}, {"clip": [1, 1.03], "by": 6})),
    {"do": "shift", "by": 1}, {"do": "shift", "track": "Reverb", "by": 1}, {"do": "shift", "track": "Nobody", "by": 1}, {"do": "shift", "track": "Tops", "by": 2, "bars": [9, 12]},
    {"do": "shift", "tracks": ["Tops", "Kick"], "bars": [9, 12], "to": [9, 2]}, {"do": "shift", "tracks": {"role": ["hats", "kick"]}, "by": 1.25}, {"do": "shift", "tracks": ["Hats", "Clap"], "bars": [5, 6], "by": 1},
    {"do": "shift", "track": "Kick", "bars": [3, 3], "by": 1}, {"do": "shift", "tracks": ["kick", "Hats", "Kick"], "clip": [2, 1], "by": -1}, {"do": "shift_back"}, {"do": "shift_back", "track": "Pad"},
    {"do": "move", "track": "Pad", "bars": [21, 22], "goal": 5}, level("Audio 7", -1), level("audio 7 ", -1),
]  # fmt: skip
ON_CLIPS = [
    TRY, BACK, HALF, *(message for message, _needs in test_chat_beats.test_when_it_is_needed.pytestmark[0].args[1]), "vocals a beat earlier", "the pad clip in bar 1 on beat 3", "the pad in bars 21 to 22 a beat later",
    "start all clips on different beats: 2.5 or 3", "move the clips of the tops", "move all clips in bar 21", "where are the clips in bars 9 to 12?", "undo that shift", "Unmute the pad. Also copy the clap to bar 1, then fade out the hats",
    "kick down 2 dB and mute the pad", "mute the pad, don't move the kick", "mute the pad and move the fader of the kick down 2 dB", "can you mute the pad", "does the kick start on the downbeat? mute it",
    "pan the hats left and un-mute Clap; but loop the pad", "starting now, move the kick clips 1/8 later and also nudge the pad by two beats", "Audio 7 one beat later",
]  # fmt: skip


def with_clips(song: Project) -> Project:
    """The pad has a clip at bar 1, one a bit off the beat, and two side by side at the end. One clip is off, and it was renamed."""
    pad = song.track("Pad")
    file = pad["clips"][0]["file"]
    edits.change(song, "Pad: cut 0 96")
    for line in ("0", "41.5 length=0.5", "80", "84"):
        beat, _, more = line.partition(" ")
        edits.change(song, f"Pad: audio {beat} {file} {more}".strip())
    pad["was"], song.track("Kick")["clips"][3]["off"] = "Audio 7", True
    pad["moves"] = {"pan": [[1, 0.5], [82.0, 0.0]], "on": [[0.0, 1], [2.5, 0]]}
    return song


def test_clips_go_to_a_beat_alike(door: Door, songs: list[Project]) -> None:
    song = with_clips(songs[0])
    state, moves = chat_words.state(song), list[Row | None]([None])
    after = Project(song.dir, json.loads(json.dumps(song.data)))
    for n, raw in enumerate(({"do": "shift", "track": "Pad", "clip": [1, 1], "by": -2}, {"do": "shift", "track": "Pad", "bars": [21, 21], "by": 1}, SHIFTS[-3], {"do": "shift", "track": "Hats", "bars": [5, 8], "by": 2})):  # fmt: skip
        kind = chat_kinds.of(raw)
        made = as_json(kind.edits(raw, after, chat_words.state(after)) if kind else chat_words.edits_of(raw, state))
        after, _lines = chat_words.tried(after, made)
        moves += [{"id": n, "edits": made}, {"id": n, "edits": [{**made[0], "track": "Gone"}]}]
    before: list[Row]
    for n, text in enumerate(ON_CLIPS * 2):
        moved, own, lately = moves[n % len(moves)], [song, after][n % 2], [[], ["Pad", "Tops"], ["Nobody"]][n % 3]
        before = [
            {"id": 1, "message": "Audio 7 up 1", "said": "", "edits": [level("Audio 7", 1), level("Bass", -1), {"do": "send", "track": "Kick", "return": "Audio 7", "by": 1}], "versions": [{"name": "A", "edits": [level("Audio 7", 2)]}]},
            {"id": 2, "message": "names", "said": "", "edits": [{"do": "rename", "track": "Bass", "names": {"Bass": "Low", "Low": "Clap"}}]},
            {"id": 3, "message": "x", "said": "", "edits": [{"do": "rename", "track": "Low", "names": {"Low": "Hats", "Audio 7": "Voice"}}, *((moved or {"edits": []})["edits"])]},
            *([{"id": 4, "message": "y", "said": "", "edits": [{"do": "shift", "track": "Pad", "back": 3}]}] if n % 4 == 1 else []),
        ][: 1 + n % 5]  # fmt: skip
        texts = [lines(*some) for some in (
            [shift(clip=[1, 1], to=[1, beat]) for beat in (2, 3, 4)], [says("é"), shift(by=1), shift(by=2)], [shift(by=1), shift(by=1)], [shift(by=1)], [shift(to="x"), shift(to=[1, 2])],
            [{**shift(by=n), "track": name} for n in (0.5, -1, 8) for name in ("Pad", "Kíck")], [shift(by=n) for n in range(9)], [shift(by=1), level("Pad", 1)],
            [shift(clip=[bar, 1], to=[1, n]) for n in (2, 3) for bar in (21, 22, 5)], [says("é"), shift(clip=9, to=5), shift(bars=[2, 3], to=5), shift(clip=[1, 2.5], to=5, copy=True), shift(to=5)],
            [shift(to=[1, 2]), shift(clip=[3, 1], to=[1, 2]), shift(bars=[7, 8], to=[1, 2]), shift(clip=[4, 9], to=[1, 2]), shift(clip=[30, 1], to=[1, 2])], [shift(by=1), shift(by=2, copy=True)],
            [{**shift(to=[5, beat], bars=[5, 8]), "track": "Hats"} for beat in (2, 3, 2.5)], [says("é"), {**shift(by=1.5, clip=[5, 1]), "track": "Kick"}, {**shift(by=1), "tracks": ["Kick", "Pad"]}], [{**shift(to=[1, beat]), "track": "Kick"} for beat in (2, 3, 4)])]  # fmt: skip
        put = [
            {},
            {"Pad": [9, 21], "Tops": [2, 3]},
            {"Kick": [3, 8], "Hats": [5, 6], "Pad": [2, 12]},
            chat_beats.put_there(before, lately),
        ][n % 4]
        state = {**chat_words.state(own), "lately": lately, "put": put, "moved": moved}
        some = [SHIFTS[n % len(SHIFTS)], {"do": ("mute", "unmute", "copy", "level")[n % 4], "track": "Pad"}]
        needs = chat_kinds.needed(text, state, before, ())
        want = [
            needs.forms(text, own, state), chat_words.clips_of(text, own, state), [chat_words.clips_told(own, t["name"]) for t in state["tracks"]], chat_checks.undone(chat_checks.song_of(state), text, some),
            chat_beats.last_moved(before), chat_tracks.with_names_of_now(before, state), [chat_beats.KIND.readings(text, chat_words.readings([one]), own, state) for one in texts], chat_beats.put_there(before, lately), [chat_beats.KIND.checked(edit, edit) for edit in some],
        ]  # fmt: skip
        got = door.ask("clips", project=of(own), text=text, before=before, lately=lately, put=put, moved=moved, edits=some, texts=texts)  # fmt: skip
        for one, other in zip(got, as_json(want), strict=True):
            assert one == other, (n, text)
        made = of_edits(own, text, SHIFTS, before, None, False, lately=lately, put=put, moved=moved)
        told = door.ask("edits", project=of(own), text=text, edits=SHIFTS, before=before, last=None, one_of=False, sound=_alone(own), lately=lately, put=put, moved=moved)  # fmt: skip
        for raw, one, other in zip(SHIFTS, told, made, strict=True):
            assert one == other, (n, text, raw)


def test_the_messages_with_known_edits_are_doubted_alike(door: Door) -> None:
    held = json.loads((REPO / "scripts/data/several_asks.json").read_text())
    for ask in held["asks"]:
        song = held["songs"][ask["song"]]
        names = [t["name"] for t in song["tracks"] if t["kind"] != "return"]
        returns = [t["name"] for t in song["tracks"] if t["kind"] == "return"]
        sections = {name: (first, last) for name, (first, last) in song["sections"].items()}
        its = say_several.Song([*names, "Main"], returns, song["bars"], sections)
        row = {"tracks": its.tracks, "returns": returns, "bars": song["bars"], "sections": song["sections"]}
        want = [edit for edit in ask["want"] if edit["do"] not in ("knob", "ask", "cannot", "tempo")]
        changed = [[{k: v for k, v in edit.items() if k != "bars"} for edit in want],
                   [{**edit, "by": -9} if "by" in edit else edit for edit in want], [{**edit, "track": "Nobody"} for edit in want]]  # fmt: skip
        for made in [want, *changed]:
            found = chat_checks.doubts(its, ask["say"], [(edit, edit) for edit in made])
            told = [[next(n for n, edit in enumerate(made) if edit is one), why] for one, why in found]
            assert door.ask("doubts", song=row, text=ask["say"], edits=made) == told, ask["say"]


def test_an_answer_is_read_alike(door: Door) -> None:
    whole = lines(level("A {x}", -2, 1, 2), {"do": "mute", "track": "B"})
    fenced = f"Here it is:\n```json\n[{whole.replace(chr(10), ',')}]\n```\nDone."
    given = ["", "There is no cowbell [yet], so no.", '{"track":"A"}', '{"edits":[{"do":"mute","track":"A {x}"}]}', fenced,
             '{"do":"mute","track":"A"}\n{"do":"mute","tra\n{"do":"mute","track":"C"}', "é [1, 2] {} NaN",
             '{"do":"level","track":"A","by":-2,"by":3}', '{"do":"level","track":"A","by":"-2 dB","bars":[1,2,3]}']  # fmt: skip
    for text in [*given, *(whole[:n] for n in range(len(whole))), *(fenced[n:] for n in range(len(fenced)))]:
        try:
            want = as_json([list(part) if isinstance(part, tuple) else part for part in chat_words.read(text)])
        except (ValueError, OverflowError):
            continue
        assert door.ask("read", text=text) == want, text


# ---- what needs no model -------------------------------------------------------------------------------------------------

HEARD = """which tracks are audible?
how many are heard now?
what's playing in bars 9 to 12?
list muted tracks
Which ones?
and what are they
name them
which tracks are not muted
who is on here
what is on the pad
which tracks play in bar 9 - 16 of the song?
how loud is the kick?
show me what's silent
the pad is heard in bars 9 to 12, and the Clap plays in bars 1 to 4. Hats aren't heard.
Kick plays. Nothing else is audible; Tops sounds good in bars 1 - 3""".splitlines()
MORE = """solo it
hear the clap and the reverb on their own
play the hats and the clap one after another
solo the hats in bars 9 to 12
solo everything but the kick, in order
solo the drop
play the first bar
play the first 3 bars please
listen from the beginning
loop only bar 5
play bars 0 to 9999999999999999999999
play verse 2 from bar 5
hear bars 5 and 8
the first, the third and the last one up
mute the last two
option 2, but louder
mute #9
this needs more bass
bring that back up
mute everything but the clap and the pad
mute all but the two hats
Mute all of them, please!
unmute all tracks except the kick
turn on everything
three options for the pad
give me 5 different ideas for the clap
which version is better
each track as its own option
two or three quick takes on the drop
now the old kick should be louder, and Pad 2 too
call the perc loop Shaker
perc loop up 2 dB
What is currently audible? How many tracks contain a kick
hats down 2 dB. mute the pad
Which ones are playing? And which are muted?
who is heard! solo it\n""".splitlines()
KINDS = """Mute vocals and kick
Mute fills.
okay, now mute the fills please
mute all vocals
mute vocals
mute Vocals
mute bass
mute the kick
mute the old kick
mute the fills except the Fill loop
mute vocals and lower the kick
mute it
mute hats, claps, and pads
can you mute vocals + kick & fills in bars 3 – 4 too?
mute the bass
mute my kicks from bar 2
please mute all the vocals now
mute hats and
MUTE vocals,kick""".splitlines()
LISTS: list[list[Row]] = [
    [],
    [{"message": "how many are audible?", "edits": [], "said": "x", "here": True, "listed": ["Pad", "Hats", "Clap"], "versions": []}],
    [{"message": "what?", "edits": [], "said": "I'd take the clap, Pad and the kick.", "versions": []}],
    [{"message": "who is muted?", "edits": [], "said": "x", "here": True, "versions": [], "listed": []},
     {"message": "a", "edits": [level("Hats", 1), level("Clap", 1), level("Hats", 2)], "said": "", "versions": []}],
    [{"message": "a", "edits": [], "said": "", "listed": ["Pad"], "versions": [{"name": "A", "edits": []}]}],
]  # fmt: skip


def alone(text: str, project: Project, state: Row, before: list[Row], bars: tuple[int, int], now: str, made: list[Row], shut: list[str]) -> Any:  # fmt: skip
    names = [t["name"] for t in state["tracks"]]
    given, what = chat_order.given(before, names), chat_heard.wanted(text, state, before)
    try:
        meant = chat_order.in_names(text, given, now, names)
    except chat_order.NotThere as why:
        meant = f"NO {why}"
    place = chat_play.wanted(text, state)
    return as_json([
        place and [min(n, 2**63 - 1) if n else n for n in place], what, chat_heard.answer(what, state, bars, shut) if what else None, chat_heard.put_right(text, state),
        [chat_solo.wanted(text, state), bool(chat_solo.IN_ORDER.search(text))], chat_solo.bars_of(text, state, 8),
        chat_solo.tracks_of(text, state, bars, given), given, meant, chat_tracks.now_called(text, state), chat_checks.options(text),
        chat_checks.of_all(text), chat_checks.all_on(text, project, made), chat_checks.all_off(text, state, state, made), chat_words.busiest(state),
        chat_heard.also_asked(text, state, bars), chat_checks.kinds_muted(text, state), chat_checks.all_of_them(text, state, state, made),
    ])  # fmt: skip


def test_what_needs_no_model_is_the_same(door: Door, songs: list[Project]) -> None:
    said = [*PLAYS, *EDITS, *SOLOS, *NO_SOLOS, *COUNTED, *OTHER, *HEARD, *MORE, *KINDS]
    songs[1].track("Hats")["was"], songs[1].track("Pad")["was"], songs[1].track("Kick")["was"] = "Perc loop", "Pad 2", "Kick"  # fmt: skip
    for n, text in enumerate([*itertools.chain(*zip(*[said] * 20, strict=True)), *(words for words, _ in everyday()), *MESSAGES]):  # fmt: skip
        song, before, sections = songs[n % 5], LISTS[n // 5 % 5], SECTIONS[n % 3]
        state = {**chat_words.state(song), "sections": {name: (a, b) for name, (a, b) in sections.items()}}
        bars, now = ((1, 4), (9, 16), (1, 24), (13, 13))[n % 4], ("", "Clap", "Pad")[n % 3]
        made: list[Row] = [[], [{"do": "mute", "track": "Kick"}], [{"do": "unmute", "track": "Hats"}]][n // 2 % 3]
        shut = ["Pad", "Clap"][: n % 3]
        got = door.ask("alone", shut=shut, project=of(song), text=text, before=before, sections=sections, bars=bars, alone=now, edits=made)  # fmt: skip
        assert got == alone(text, song, state, before, bars, now, made, shut), (n, text)


def test_a_bare_word_means_all_of_its_kind(door: Door, songs: list[Project]) -> None:
    song, sound = songs[0], songs[0].track("Kick")
    for n, name in enumerate(("Old kick", "Kick mid", "Vocals", "Vocals leftover", "Reference vocals", "Eggman and Subaru fills", "Fill loop", "Bass", "Sub bass")):  # fmt: skip
        song.data["tracks"].insert(0, {**sound, "id": 900 + n, "name": name, "on": name != "Kick mid"})
    state = chat_words.state(song)
    for text in KINDS:
        for made in ([], [mute("Vocals")], [mute("Vocals", 1, 4), mute("Old kick", 1, 4)], [mute("Vocals", 1, 4), mute("Pad")], [level("Pad", -1)]):  # fmt: skip
            got = door.ask("alone", project=of(song), text=text, before=[], bars=(1, 24), alone="", edits=made, shut=[])
            assert got == alone(text, song, state, [], (1, 24), "", made, []), (text, made)
    assert chat_checks.kinds_muted("mute vocals and fills", state) == [
        ["Vocals leftover", "Vocals"],
        ["Fill loop", "Eggman and Subaru fills"],
    ]


def test_what_a_message_can_mean_is_read_alike(door: Door) -> None:
    drum = THE_DRUM.splitlines()
    inside = json.dumps({**means("é one. "), "edits": [mute("Kíck")]}) + json.dumps({**means("x" * 99), "edits": mute("Clap")})  # fmt: skip
    for texts in ([THE_DRUM], ["What do you mean?"], [], [lines(mute("Pad")), THE_DRUM, THE_DRUM], [inside], ["a " + THE_DRUM + " b"],
                  ['{"do":"reading","says":'], [lines(*(means(str(n)) for n in range(9)))], ["\n".join(drum[1:])], ['{ "do" : "reading"}' + drum[1]]):  # fmt: skip
        assert door.ask("readings", texts=texts) == as_json(chat_words.readings(texts)), texts


def test_the_bars_that_the_person_hears(door: Door, songs: list[Project]) -> None:
    some = [[level("Hats", -2)], [level("Clap", -2, 9, 12)], [level("Kick", 1), level("Pad", 1, 20, 24)], [level("Nobody", 1)],
            [{"do": "copy", "track": "Hats", "bars": [1, 2], "goal": 11}], [level("Tops", 1, 1, 2)]]  # fmt: skip
    heres: list[Any] = [None, {}, {"bars": [13, 16], "at": 13}, {"bars": [1, 24], "at": 10}, {"bars": [1, 24]}, {"bars": [23, 30]}, {"bars": ["5", 6.9]},
                        {"bars": [1, 9], "at": 0}, {"bars": [0, 3]}, {"bars": [1]}, {"bars": "x"}, {"bars": [40, 44]}, []]  # fmt: skip
    for song, here in itertools.product(songs, heres):
        state = chat_words.state(song)
        bars = chat_words.listened(here, 24) if here else None
        for made in ([some[0]], some[:2], some[1:3], some[2:4], [some[4], some[5]], some[4:5]):
            heard = [chat_words.heard_in(edits_, [state], bars) for edits_ in made] if bars else None
            want = as_json([bars, heard, chat_words.for_all(made, [state], bars)])
            assert door.ask("bars", project=of(song), here=here, made=made) == want, (here, made)


@pytest.fixture
def by_rust(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lines that change the tracks themselves are the program's in Rust, for Python too."""
    for name, value in (("ZPKT_PROGRAM", PROGRAM), ("ZPKT_DAW_RUST", "on"), ("ZPKT_PYTHON", "off")):
        monkeypatch.setenv(name, value)


THE_TRACKS: list[Row] = [
    {"do": "rename", "names": {"kick": "Hats", "Hats": "Kick", "Pad": " Warm   pad "}}, {"do": "rename", "names": {"Pad": "Clap"}}, {"do": "rename", "names": {"Pad": "Pad"}},
    {"do": "rename", "names": {"Nobody": "Pad"}}, {"do": "rename", "names": {"Pad": "a;b"}}, {"do": "rename", "names": {"Tops": "Drums"}, "bars": [1, 2]},
    {"do": "delete", "empty": True}, {"do": "delete", "track": "Clap"}, {"do": "delete", "tracks": ["Pad", "Tops"]}, {"do": "delete", "tracks": {"role": "hats"}},
    {"do": "delete", "track": "Main"}, {"do": "delete", "tracks": []}, {"do": "delete"}, {"do": "delete", "track": "Reverb"},
    {"do": "group", "tracks": ["Kick", "Pad"], "into": "Low end"}, {"do": "group", "tracks": ["Pad"], "into": None}, {"do": "group", "tracks": ["Hats"], "into": None},
    {"do": "group", "tracks": ["Pad", "tops"], "into": "tops"}, {"do": "group", "track": "Pad", "into": "Kick"}, {"do": "group", "tracks": {"role": ["hats", "clap"]}, "into": " a  b"},
    {"do": "ungroup", "track": "Tops"}, {"do": "ungroup", "track": "Pad"},
]  # fmt: skip


def test_the_tracks_themselves_are_edited_alike(door: Door, songs: list[Project], by_rust: None) -> None:
    edits.keep(songs[0], ["+track Noise audio", "+track Drum bus audio", "+track Loose midi out=Drum bus"])
    texts = ["delete the empty tracks", "rename them", "put the hats into tops", "take it out of the tops", "clean up"]
    for n, song in enumerate(songs):
        want = of_edits(song, texts[n], THE_TRACKS, [], None, False)
        got = door.ask("edits", project=of(song), text=texts[n], edits=THE_TRACKS, before=[], sound=_alone(song))
        for raw, own, other in zip(THE_TRACKS, want, got, strict=True):
            assert other == own, raw
            for edit in own.get("made", []):
                assert door.ask("asks", project=of(song), edits=[edit]) == chat_kinds.asks(song, [edit]), raw


def test_the_song_is_drawn_alike(door: Door, songs: list[Project], tmp_path: Path) -> None:
    pad, xml = songs[2].track("Pad"), songs[2].put(b'<MidiTrack><Color Value="x" /><Color Value="13" /></MidiTrack>')
    pad["xml"], pad["clips"][0] = xml, {**pad["clips"][0], "start": 2.0, "end": 30.0, "pitch": 3}
    pad["moves"] = {"on": [[0.0, True], [8.0, False], [16.0, True]]}
    kick = songs[2].track("Kick")["clips"]
    kick[0] |= {"warped": True, "bpm": 100, "at_s": 0.2, "loop": True, "rel": 0.3, "to_s": 2.5}
    kick[1] |= {"warped": True, "to_s": 2, "off": True}
    songs[3].track("Clap")["clips"][0] = {
        "kind": "midi", "start": 0.0, "end": 9.5, "name": "é", "loop_on": True, "loop_start": 1.0, "start_rel": 0.5, "loop_end": 4.0,
        "notes": [[60, n / 4, 0.25, 100] for n in range(2100)]}  # fmt: skip
    for song in songs:
        want = as_json(timeline.view(song))
        assert door.ask("timeline", project=of(song)) == want
    time = np.arange(100001) / 44100
    for n, kind in enumerate(("FLOAT", "PCM_16", "PCM_24")):
        sound = np.stack([np.sin(300 * time) * time / 3, 1.4 * np.cos(9 * time) ** 3], axis=1)[: 100001 - 7 * n]
        sf.write(tmp_path / "a.wav", sound if n else sound[:, 0], (44100, 48000, 22050)[n], subtype=kind)
        assert door.ask("outline", text=str(tmp_path / "a.wav")) == as_json(outline(tmp_path / "a.wav", 50))


def test_why_a_song_cannot_be_played_is_told_alike(door: Door) -> None:
    for why in ("the edited place does not come before the song: Fill has a stage that only Live can make\n"
                "zpkt daw cannot play 1 track of this song yet, so nothing was rendered.\n  Fill: a stretched audio clip, Auto Filter\n"
                "Give each device a stand-in in the project's substitutes.json, or switch it off with `zpkt daw set`.",
                "one\n  the disk is full  \n", ""):  # fmt: skip
        assert door.ask("short", text=why) == chat_ears.short(why)


# ---- whole conversations -------------------------------------------------------------------------------------------------


class Side:
    """A song of its own, a made-up model of its own, and `zpkt daw chat` on them. `folder` is all that differs."""

    def __init__(self, folder: Path, says: Says) -> None:
        self.folder, self.model = folder, OpenRouter(says)
        self.model.server.handle_error = lambda *_: None  # type: ignore[method-assign]  # who asked may hang up
        folder.mkdir()
        (folder / "key.txt").write_text(KEY)
        self.env = {"ZPKT_DATA_DIR": str(folder / "rig-data"), "ZPKT_RIG_CONFIG": str(folder / "rig.toml"),
                    "ZPKT_CONFIG_DIR": str(folder / "config"), "ZPKT_DAW_KEEP": "off", "ZPKT_DAW_CHAT": "true",
                    "ZPKT_DAW_CHAT_KEY": str(folder / "key.txt")}  # fmt: skip
        with self.here():
            self.song = a_song(folder)

    @contextlib.contextmanager
    def here(self) -> Iterator[None]:
        was = {name: os.environ.get(name) for name in self.env}
        os.environ.update(self.env)
        config.rig.cache_clear()
        try:
            yield
        finally:
            for name, value in was.items():
                os.environ.pop(name) if value is None else os.environ.update({name: value})
            config.rig.cache_clear()

    def run(self, argv: list[str], typed: str = "") -> tuple[int, str]:
        raise NotImplementedError

    def say(self, asked: Row) -> tuple[int, str]:
        """A message as the page sends it: {"text", "here"}, or {"keep", "id"}. Its turn, and what was told on the way."""
        raise NotImplementedError

    def plain(self, text: str) -> str:
        """Without what differs from run to run: where it is, when it was, and how long it took."""
        text = text.replace(str(self.folder.resolve()), "HERE").replace(str(self.folder), "HERE")
        text = re.sub(r"\b[0-9a-f]{8}\b", "PLACE", text)
        text = re.sub(r"HERE/\S*/(?:runs|trips|renders|cache)/\S+?\.(wav|flac)", r"A RENDER.\1", text)
        text = re.sub(r"\w+Error: [^\"\n]*nowhere\.wav[^\"\n]*", "no file /nowhere.wav", text)  # each in its own words
        text = re.sub(r"\[Errno \d+\] Connection refused|Connection refused \(os error \d+\)", "nobody is there", text)
        return re.sub(r"\d+\.\d\d s\b", "N s", text)

    def held(self) -> Row:
        """What is on the disk: the song, what the chat wrote down, and its sounds."""
        home = self.folder / "rig-data" / "daw" / "chat"
        rows = [json.loads(line) for file in sorted(home.glob("*.jsonl")) for line in file.read_text().splitlines()]
        # Python's render of the song as it is goes on in this process after a command that ended without it
        rows = [row for row in rows if row["type"] != "sound"]
        for row in rows:
            row.pop("t")
            row["seconds"] = sorted(row.get("seconds") or {})
            for name in ("song", "song_before", "file"):
                row[name] = bool(row.get(name))
        data = Project.load(self.song.dir).data
        state = re.sub(r"\b[0-9a-f]{16}\b", "MARK", self.plain(json.dumps(rows, sort_keys=True)))
        kept = sorted(self.plain(str(file)) for file in home.rglob("*") if file.is_file())
        modes = {oct(file.stat().st_mode & 0o777) for file in home.glob("*.jsonl")}
        return {"edits": data.get("edits"), "tracks": self.plain(json.dumps(data["tracks"], sort_keys=True)),
                "rows": json.loads(state), "files": kept, "modes": modes, "spent": json.loads((home / "spent.json").read_text())
                if (home / "spent.json").exists() else None}  # fmt: skip


class Python(Side):
    def run(self, argv: list[str], typed: str = "") -> tuple[int, str]:
        out = io.StringIO()
        port, real = self.model.server.server_address[1], openrouter.Door
        given = iter(typed.splitlines())

        def line(_prompt: str) -> str:
            try:
                return next(given)
            except StopIteration:
                raise EOFError from None

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), self.here(), pytest.MonkeyPatch.context() as m:  # fmt: skip
            m.setattr("builtins.input", line)
            m.setattr(openrouter, "Door", lambda key: real(key, "127.0.0.1", port, plain=True))
            m.delenv(chat.SESSION, raising=False)
            try:
                code = chat_cli.run(_parsed(["chat", "Secret name", *argv]), lambda: runs.find("Secret name"))
            except ProjectError as why:
                print(why)
                code = 1
        said = re.sub(
            r"(?m)^(?:.* s: \d+ jobs, .*|Main: .*\.wav|first, beats .*)\n", "", out.getvalue()
        )  # a render in this process, beside the chat
        return code, self.plain(said)

    def say(self, asked: Row) -> tuple[int, str]:
        port, real, news = self.model.server.server_address[1], openrouter.Door, list[str]()

        def tell(what: str, _row: Row) -> None:
            news.append(what)

        with self.here(), pytest.MonkeyPatch.context() as m, contextlib.redirect_stdout(io.StringIO()):
            m.setattr(openrouter, "Door", lambda key: real(key, "127.0.0.1", port, plain=True))
            one = chat.Chat(lambda: runs.find("Secret name"))
            if name := asked.get("keep"):
                turn = one.keep(asked["id"], name, tell)
            else:
                turn = one.say(asked["text"], tell, asked.get("versions"), asked.get("here"))
        return 0, self.plain(json.dumps([dataclasses.asdict(turn), news]))


def _parsed(argv: list[str]) -> argparse.Namespace:
    given = argparse.ArgumentParser()
    given.add_argument("command")
    given.add_argument("project")
    given.add_argument("words", nargs="*")
    for name in ("undo", "new", "show", "quiet"):
        given.add_argument(f"--{name}", action="store_true")
    given.add_argument("--keep")
    given.add_argument("--json", action="store_true", dest="as_json")
    return given.parse_args(argv)


class Rust(Side):
    def run(self, argv: list[str], typed: str = "") -> tuple[int, str]:
        env = {**os.environ, **self.env, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off",
               "ZPKT_CHAT_STAND_IN": str(self.model.server.server_address[1])}  # fmt: skip
        done = subprocess.run([PROGRAM, "daw", "chat", "Secret name", *argv], env=env, input=typed, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=90)  # fmt: skip
        return done.returncode, self.plain(done.stdout.replace("> ", ""))

    def say(self, asked: Row) -> tuple[int, str]:
        env = {**os.environ, **self.env, "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_CHAT_PROGRAM": PROGRAM,
               "ZPKT_CHAT_STAND_IN": str(self.model.server.server_address[1])}  # fmt: skip
        done = subprocess.run([DOOR], env=env, input=json.dumps({"call": "say", **asked}) + "\n", text=True, capture_output=True, timeout=90)  # fmt: skip
        got = json.loads(done.stdout)["done"]
        assert isinstance(got, list), (got, done.stderr)
        return 0, self.plain(json.dumps(got))


Steps = Sequence[list[str] | str | Row]  # a command line, the lines of a typed conversation, or what the page sends


def both(folder: Path, says: Callable[[], Says], steps: Steps, prepared: Callable[[Side], None] | None = None) -> Row:
    """The same steps on both sides. After each of them all has to be the same."""
    sides = [Python(folder / "python", says()), Rust(folder / "rust", says())]
    told = list[str]()
    try:
        for side in sides:
            if prepared:
                prepared(side)
        for step in steps:
            outs = []
            for side in sides:
                code, out = side.say(step) if isinstance(step, dict) else side.run([], step) if isinstance(step, str) else side.run([*step, "--quiet"] if "--show" not in step and "--undo" not in step else step)  # fmt: skip
                bodies = sorted(json.dumps(body, sort_keys=True) for body in side.model.asked)
                outs.append(
                    {"code": code, "out": _still(out), "asked": bodies, "keys": set(side.model.keys), **side.held()}
                )
            for name in outs[0]:
                if name == "rows":
                    for one, other in zip(outs[1][name], outs[0][name], strict=True):
                        assert {k: v for k, v in one.items() if other.get(k) != v} == {
                            k: v for k, v in other.items() if one.get(k) != v
                        }, step
                assert outs[1][name] == outs[0][name], (step, name)
            told.append(outs[0]["out"])
        return {"told": told, **sides[0].held(), "asked": sides[0].model.asked}
    finally:
        for side in sides:
            side.model.close()


def _still(out: str) -> str:
    """JSON that the command printed, without its times. And no empty line at the end."""
    try:
        row = json.loads(out)
    except ValueError:
        return out.rstrip()
    turn = row[0] if isinstance(row, list) else row
    turn["seconds"] = sorted(turn["seconds"])
    return json.dumps(row, sort_keys=True)


def always(text: str) -> Callable[[], Says]:
    return lambda: lambda _body: text


def in_turn(*answers: str) -> Callable[[], Says]:
    def fresh() -> Says:
        given = iter(answers)
        return lambda _body: next(given)

    return fresh


def by_part(body: Row) -> str:
    part = body["messages"][-1]["content"]
    part = part if isinstance(part, str) else part[-1]["text"]
    part = part.partition("YOUR PART: ")[2]
    return "!400" if part.startswith("Mute") else lines(level(part.split()[0], -1))


def by_way(body: Row) -> str:
    way = body["messages"][-1]["content"]
    way = way if isinstance(way, str) else way[-1]["text"]
    way = way.partition("YOUR WAY: ")[2]
    by, track = (2, "Kick") if "plainest" in way else (3, "Pad") if "what plays when" in way else (1.5, "Clap")
    return lines(level(track, by, 13, 16))


def quick_fails(body: Row) -> str:
    return lines(level("Hats", -2)) if "claude" in body["model"] else "!429"


def put_right(body: Row) -> str:
    return (
        lines(level("Clap", -3))
        if "claude" in body["model"]
        else lines(level("Hats", -2)) + '\n{"do":"level","track":"Clap","by"'
    )


def muted(side: Side) -> None:
    edits.change(side.song, "Hats.on=false")
    side.song.save()


def without_a_file(side: Side) -> None:
    side.song.data["tracks"][3]["clips"][0]["file"] = "/nowhere.wav"
    side.song.save()


def changed_by_hand(side: Side) -> None:
    side.song.data["tracks"][0]["name"] = "--clear"
    side.song.save()


def without_internet(side: Side) -> None:
    """Nobody answers at OpenRouter's address, and there is a small model on this machine."""
    side.model.close()
    bin_ = side.folder / "bin"
    bin_.mkdir()
    (side.folder / "small.gguf").write_text("a model")
    (side.folder / "answer").write_text(json.dumps({"edits": [level("Hats", -2)]}))
    (bin_ / "llama-server").write_text(SERVER.format(python=sys.executable, home=str(side.folder)))
    (bin_ / "llama-server").chmod(0o755)
    side.env |= {"ZPKT_DAW_CHAT_OFFLINE": str(side.folder / "small.gguf"), "PATH": f"{bin_}:{os.environ['PATH']}"}


HATS = lines(level("Hats", -6, 13, 16), {"do": "mute", "track": "Kick", "bars": [13, 16]})


def with_a_compressor(side: Side) -> None:
    """And the program in Rust makes the edits and the sound for both, since only it plays a drive."""
    side.env |= {"ZPKT_DAW_CHAT_PROGRAM": PROGRAM, "ZPKT_DAW_RUST": "on", "ZPKT_PROGRAM": PROGRAM}
    with side.here():
        with_devices(side.song)
        side.song.save()


def with_a_low_pad(side: Side) -> None:
    """It covers the kick, so there is something to offer."""
    with_a_compressor(side)
    kick = side.song.track("Kick")
    file, low = kick["clips"][0]["file"], side.song.dir / "low.wav"
    sound, rate = sf.read(file)
    sf.write(low, 0.4 * np.sin(2 * np.pi * 52 * np.arange(len(sound)) / rate), rate, subtype="FLOAT")
    side.song.track("Pad")["clips"], side.song.track("Pad")["volume"] = [], 1.0
    for bar in range(24):
        edits.change(side.song, f"Pad: audio {4 * bar} {low}")
    side.song.save()


def with_many(side: Side) -> None:
    big_song(side.song)


def with_a_plug_in(side: Side, *tells: str) -> None:
    with_a_compressor(side)
    inside = side.folder / f"private folder/toy3.vst3/Contents/{platform.machine()}-linux"
    inside.mkdir(parents=True)
    source = Path(__file__).with_name("toy_vst3.c")
    subprocess.run(["cc", "-shared", "-fPIC", "-O2", "-o", inside / "toy3.so", source, "-lm"], check=True)
    state, xml = side.song.put(struct.pack("<5d", 0.5, 1.0, 0.0, 0.0, 0.0)), side.song.put(b"<PluginDevice/>")
    pad, kick = side.song.track("Pad"), side.song.track("Kick")
    pad["devices"].append({**plug("Velvet Toy"), "path": str(inside.parents[1]), "xml": xml, "state": state})
    kick["devices"].append({**plug("Gone Toy"), "path": "/usr/lib/vst3/none.vst3", "xml": xml, "on": False})
    side.song.save()
    side.env["ZPKT_DAW_CHAT_TELLS"] = ",".join(tells)


def drums_off(side: Side) -> None:
    for line in ("Kick.on=false", "Hats.on=false", "Clap.on=false"):
        edits.change(side.song, line)
    side.song.save()


def pad_late(side: Side) -> None:
    for line in ("Pad.on@ 0:off 32:on", "Clap.pan=-0.3"):
        edits.change(side.song, line)
    side.song.save()


def with_gates(side: Side) -> None:
    """One on the pad, that lets nothing through, and one on the clap, that does. The pad's sound is silence, so no real gate is needed."""
    with_a_compressor(side)
    pad, still = side.song.track("Pad"), side.song.dir / "still.wav"
    sf.write(still, np.zeros((44100, 2)), 44100, subtype="FLOAT")
    pad["devices"][0] |= {"name": "Noise Gate", "on": True}
    side.song.track("Clap")["devices"].append({**pad["devices"][0], "name": "expander"})
    pad["clips"] = []
    for bar in range(24):
        edits.change(side.song, f"Pad: audio {4 * bar} {still}")
    side.song.save()


def with_some_clips(side: Side) -> None:
    with_clips(side.song)
    side.song.track("Pad")["moves"], side.song.track("Pad")["on"] = {}, False
    side.song.save()


def with_some_clips_on(side: Side) -> None:
    with_some_clips(side)
    side.song.track("Pad")["on"] = True
    side.song.save()


def renamed_later(side: Side) -> None:
    side.song.track("Pad")["was"], side.song.track("Pad")["name"] = "Pad", "Lead voice"
    side.song.save()


def by_half(body: Row) -> str:
    """The quick model unmutes, and drops the other half. The stronger one has something for some of them."""
    now, unmute = body["messages"][-1]["content"], {"do": "unmute", "track": "Pad"}
    if body["model"] != openrouter.CAREFUL.model:
        return lines(unmute)
    return lines(unmute, {**shift(bars=[21, 22], to=[1, 1]), "track": "Pad"}) if "downbeat" in now else "It is muted." if "clap" in now else ""  # fmt: skip


def with_empty_ones(side: Side) -> None:
    """And the program in Rust changes the tracks for both."""
    side.env |= {"ZPKT_DAW_CHAT_PROGRAM": PROGRAM, "ZPKT_DAW_RUST": "on", "ZPKT_PROGRAM": PROGRAM, "ZPKT_PYTHON": "off"}
    with side.here():
        edits.keep(side.song, ["+track Noise audio", "+track Drum bus audio", "+track Loose midi out=Drum bus", "Clap.on=false"])  # fmt: skip


def and_the_pad_named_anew(side: Side) -> None:
    with_empty_ones(side)
    with side.here():
        edits.keep(side.song, ["Pad.name=Fills 4"])
        made = Project.load(side.song.dir)
        made.track("Fills 4")["was"] = "Pad 2"
        made.save()


def and_its_knobs_told(side: Side) -> None:
    with_a_plug_in(side, "knobs")


def by_punch(body: Row) -> str:
    """An answer for each way to a harder kick."""
    text = body["messages"][-1]["content"]
    text = text if isinstance(text, str) else text[-1]["text"]
    eq = {"do": "eq", "track": "Kick", "band": "bell", "hz": 60, "db": 3}
    answers = [
        lines({"do": "drive", "track": "Kick", "amount": 9}), lines({"do": "clip", "track": "Kick", "amount": 6}, level("Kick", 1)),
        lines({**HARDER, "attack": 25}), lines(eq), lines(level("Pad", -3)), lines({**HARDER, "amount": 12, "mix": 40}),
        lines({**eq, "hz": 3000}), lines(eq, {**HARDER, "attack": 15}),
    ]  # fmt: skip
    found = [answer for way, answer in zip(chat_punch.WAYS, answers, strict=True) if text.endswith(way)]
    return found[0] if found else lines({**HARDER, "bars": [9, 12]} if "bars 9" in text else HARDER)


def knob(**more: Any) -> str:
    return lines({"do": "knob", "track": "Pad", "device": "Velvet Toy", "knob": "Drive", **more})


def by_option(body: Row) -> str:
    way = body["messages"][-1]["content"]
    way = way if isinstance(way, str) else way[-1]["text"]
    found = re.search(r"make only option (\d+) of the (\d+)", way)
    return lines(level("Pad", -int(found[1]))) if found else "None of them."


START: Row = {"bars": [1, 4], "at": 2, "id": 0, "key": "now"}
MIDDLE: Row = {"bars": [13, 16], "at": 13, "id": 0, "key": "now"}
ALL_ON = '{"do":"unmute","tracks":{"not_role":[]}}'
TALKS: dict[str, tuple[Callable[[], Says], Steps, Callable[[Side], None] | None]] = {
    "an edit, its undo and its show": (in_turn(HATS, lines(level("Kick", -2)), "Fine."), [
        ["hats down 6 dB and no kick in bars 13 to 16"], ["kick", "down", "2"], ["is it good?"], ["--undo"], ["--undo"], ["--undo"],
        ["--show", "hats down 2 dB in bars 9 to 12"]], None),
    "as JSON": (always(HATS), [["--json", "hats down 6 dB and no kick in bars 13 to 16"]], None),
    "versions": (lambda: by_way, [["make bars 13 to 16 bigger"], ["--keep", "b"], ["--keep", "now"], ["--keep", "A"], ["--keep", "x"], ["and less?"]], None),
    "versions that were asked for": (lambda: by_way, [["versions: kick up in bars 13 to 16"], ["--show", "versions: kick up"]], None),
    "before and after": (always(HATS), [["hats down 6 dB in bars 13 to 16"], ["--keep", "before"], ["--keep", "after"], ["--keep", "A"], ["--new"], ["--keep", "before"]], None),
    "in parts": (lambda: by_part, [["Kick down 1 dB. Clap down 1 dB. Pad down 1 dB."], ["Kick down 1 dB. Mute the clap in bar 9. Pad down 1 dB."]], None),
    "the stronger model answers": (lambda: quick_fails, [["hats down 2 dB"]], None),
    "nobody answers": (always("!cut"), [["hats down 2 dB"]], None),
    "the key is no good": (always("!401"), [["hats down 2 dB"]], None),
    "no money": (always("!402"), [["hats down 2 dB"]], None),
    "an error that repeats the key": (always("!500"), [["hats down 2 dB"]], None),
    "too long": (always("!length"), [["hats down 2 dB"]], None),
    "an error in the middle": (always("!error"), [["hats down 2 dB"]], None),
    "put right": (lambda: put_right, [["hats down 2, clap down 3"]], None),
    "not put right": (always(lines(level("Hats", -2), {"do": "tempo", "to": 130}) + '\n{"do":"level","tra'), [["hats down 2, and faster"]], None),
    "careful": (always("Yes."), [["careful: Is it good? Say so. Or not."]], None),
    "like that already": (always(lines({"do": "unmute", "track": "Kick"})), [["bring the kick back"]], None),
    "nothing to say": (always(""), [["hats down 2 dB"]], None),
    "no such track": (always(lines({"do": "mute", "tracks": {"role": "vocal"}, "bars": [13, 16]}, level("Snare", -3), level("kick", 1, 13, 16))),
                      [["mute all vocals in bars 13 to 16, snare down 3, and the kick up 1 dB there"]], None),
    "doubted": (always(lines({"do": "level", "tracks": {"role": ["hats", "clap"]}, "by": -2})), [["hats and claps down 2 dB in bars 13 to 16"]], None),
    "nobody hears it": (always(lines(level("Hats", -2, 13, 16))), [["hats down 2 dB in bars 13 to 16"]], muted),
    "no version is heard": (always(lines(level("Hats", 2, 13, 16))), [["make bars 13 to 16 bigger"]], muted),
    "no sound": (always(lines(level("Hats", -2))), [["hats down 2"]], without_a_file),
    "a name like an option": (always(lines(level("--clear", -1))), [["turn that track down"]], changed_by_hand),
    "an EQ of some bars": (always(lines({"do": "eq", "track": "Pad", "band": "bell", "hz": 330, "db": -12, "bars": [13, 16]})),
                           [["cut the mud on the pad in bars 13 to 16"], ["--undo"]], None),
    "without internet": (always("Yes."), [["hats down 2 dB"], ["everything but the kick 2 dB down"], ["make the drop bigger"], ["hats down 3 dB"],
        ["careful: hats down 2 dB"], ["--json", "hats down 2 dB"], "hats down 2 dB"], without_internet),
    "typed": (always(lines(level("Kick", -2))), [
        "help\nsaved\nsave as one\nsave\nkick down 2\na\nb\nc\nopen 1\nsaved\nopen 7\nopen the hats\nundo\nundo\nshow hats up\nnew\nnow\nquit",
        "undo\nkeep before"], None),
    "repeated": (in_turn(lines({"do": "repeat", "track": "Hats", "bars": [1, 4], "into": [1, 30]}), lines({"do": "repeat", "tracks": {}, "bars": [9, 16], "into": [31, 40]}, {"do": "mute", "track": "Pad", "bars": [33, 40]}),
                         lines({"do": "repeat", "track": "Kick", "onto": "Clap", "bars": [1, 4], "into": [5, 12]}), lines(level("Hats", -2, 13, 24)), lines({"do": "repeat", "track": "Clap", "bars": [1, 8], "into": [9, 24]}), "No."), [
        ["loop bars 1 to 4 of the hats until bar 30"], ["repeat bars 9 to 16 of everything over bars 31 to 40, and mute the pad in bars 33 to 40"],
        ["let the clap play what the kick plays in bars 1 to 4 until bar 20"], ["the drop is bars 13 to 24, hats down 2 dB in the drop"],
        ["loop the clap through the whole song"], ["--show", "and mute the pad in the drop"], ["--undo"], ["--undo"]], None),
    "all tracks": (in_turn(ALL_ON, lines(level("Kick", -6)), lines(level("Rack 5", -2)), '{"do":"mute","tracks":{"not_role":[]}}', lines({"do": "unmute", "track": "Click"})), [
        ["Please unmute all tracks"], ["kick down 6 dB"], ["rack 5 down 2 dB"], ["mute every track"], ["--json", "unmute all of them"]], with_many),
    "versions of what cannot be played": (in_turn(*[lines({"do": "unmute", "track": "Rack 1"})] * 3), [["make it bigger"]], with_many),
    "compressed": (lambda: by_punch, [["compress the kick by 6 dB"], ["and more of it, compress the kick"], ["--undo"], ["compress the kick in bars 9 to 12"], ["compress the kick, ratio 8:1"]], with_a_compressor),
    "no compressor to copy": (lambda: by_punch, [["compress the kick by 6 dB"]], None),
    "a round of eight": (lambda: by_punch, [["new round: eight ways to give the kick more power"], ["--keep", "h"], ["--keep", "a"], ["--show", "I like A, give me four more ideas like it"]], with_a_compressor),
    "a round of five": (lambda: by_punch, ["make the kick hit harder\nd\nkeep e\nkeep now\nquit"], with_a_compressor),
    "driven": (always(lines({"do": "drive", "track": "Kick", "amount": 6}, {"do": "clip", "track": "Tops", "amount": 3, "mix": 50})), [["drive the kick a bit, and clip the tops"], ["--undo"]], with_a_compressor),
    "a question about the sound": (always(lines(level("Hats", -1))), [
        ["does the pad mask the kick in bars 9 to 16?"], ["yes"], ["how loud is the pad in bars 3 to 6?"], ["hats down 1 dB"], ["bring bars 9 to 16 to -14 LUFS"], ["--undo"],
        ["is the drop louder than bars 1 to 8?"], ["9 to 16"], ["how loud is the kick in bars 40 to 48?"], ["is it good?"], ["--json", "is the pad harsh?"]], with_a_compressor),
    "a yes to an offer": (always(lines(level("Hats", -1))), [["does the pad mask the kick in bars 9 to 16?"], ["Yes, please"], ["and the hats down 1 dB"], ["--undo"], ["--undo"], ["yes"]], with_a_low_pad),
    "knobs": (in_turn(knob(by="+30 %"), knob(by="-10 %"), knob(to="80 %"), knob(to="80 %", bars=[1, 8]), knob(to="200 %"), knob(to="60 %"), "No.", knob(to="Hard"), "No.", "No.", lines(level("Hats", -2))), [
        ["30% more drive on the pad"], ["a bit less"], ["drive of the pad to 60%"], ["drive of the pad to 80% in bars 1 to 8"], ["drive of the pad to the top"], ["--undo"],
        ["--show", "velvet toy a bit warmer"], ["what does the cutoff of the pad say"], ["gone toy a bit warmer"], ["hats down 2 dB"]], and_its_knobs_told),
    "knobs that nobody allowed": (in_turn("No.", "", lines(level("Pad", -1)), "Fine."), [
        ["open the cutoff of the pad"], ["cutoff of the pad to 2 kHz"], ["less resonance on the pad"], ["--show", "drive of the velvet toy to 40%"], ["hats down 2 dB"]], with_a_plug_in),
    "bars to hear": (always(lines(level("Hats", -2))), [
        ["play bars 5 to 8"], ["loop 1 to 24"], ["play from bar 9"], ["let me hear bar 30"], ["loop bars 8 to 5"], ["--json", "play the first two bars"],
        "hats down 2 dB\nplay from the start\nthe drop is bars 13 to 24, hats down 2 dB\nplay the drop\nplay from the drop", {"text": "loop 3 to 4", "here": MIDDLE}], None),
    "nothing to play": (always(""), [["play bar 1"], ["solo each track"]], without_a_file),
    "tracks alone": (always(lines(level("Clap", -1))), [
        ["solo each track"], ["solo the pad and the kick in bars 5 to 6"], ["play the clap and the pad one at a time in order"], ["the first of your list down 1 dB"], ["solo it"],
        ["--json", "hear the reverb alone"], {"text": "solo each track", "here": MIDDLE}, {"text": "bring this one up", "here": {**MIDDLE, "id": 7, "key": "solo3"}},
        {"text": "mute the fifth", "here": MIDDLE}, ["mute the 9th one"], {"text": "and this", "here": {**MIDDLE, "id": 99, "key": "solo1"}}], pad_late),
    "who is heard": (always(lines(level("Pad", -1))), [
        ["which tracks are audible?"], ["which ones?"], ["what is muted?"], ["pad down 1 dB"], ["which ones?"], ["which tracks play in bars 3 to 12?"],
        {"text": "how many are audible?", "here": MIDDLE}, {"text": "which ones are muted here?", "here": MIDDLE}, {"text": "bring up the second", "here": MIDDLE}], pad_late),
    "a shut gate": (always("Kick and Hats. One has a kick."), [
        {"text": "How many tracks are audible now", "here": MIDDLE}, ["which tracks are audible?"], ["which tracks play in bars 3 to 4?"], ["What is currently audible? How many tracks contain a kick"]], with_gates),
    "all of a kind": (always(lines(means("one"), mute("Hats"), means("the other"), mute("Clap"))), [["mute hats and claps"], ["--undo"], ["mute hats & claps in bars 3 to 4"], ["mute hats"]], None),
    "clips by the beat": (in_turn(
        lines(*[{**shift(clip=[1, 1], to=[1, beat]), "track": "Pad"} for beat in (2, 3, 4)]), lines({**shift(by=1, bars=[21, 22]), "track": "Pad"}), lines(level("Pad", -2)), *[lines({"do": "shift_back"})] * 2,
        lines({**shift(clip=[21, 1], by=1), "track": "Pad"}), lines({"do": "shift_back"}), lines({"do": "move", "track": "Pad", "bars": [21, 22], "goal": 5}), lines({"do": "shift_back"}), "No.",
        lines(says("a"), {**shift(clip=[1, 1], by=1), "track": "Pad"}, says("b"), {**shift(clip=[1, 1], by=2), "track": "Pad"}), lines({**shift(by=1), "track": "Pad"})), [
        {"text": "Try starting the pad on different beats in the first measure: 2, 3, 4", "here": START}, {"keep": "B", "id": 1}, ["the pad clips in bars 21 to 22 a beat later"], ["pad down 2 dB"], ["shift them back"], ["--show", "shift them back"], ["shift them back"],
        ["the pad clip at bar 21 a beat later"], ["shift it back"], ["move the pad from bars 21 to 22 to bar 5"], ["move that back"], ["shift them back"], ["pad on beat 2 or 3?"], ["--keep", "b"], ["--json", "a beat later"]], with_some_clips_on),
    "clips that go to one place": (in_turn(
        lines(*[one for n in (2, 3) for one in (says(f"beat {n}"), *({**shift(clip=[bar, 1], to=[1, n]), "track": "Pad"} for bar in (21, 22)))]),
        lines(*[{**shift(clip=[bar, 1], to=[1, 2]), "track": "Pad"} for bar in (21, 22)]) + "\nBoth."), [
        ["try the last two pad clips on beats 2 and 3 of bar 1"], ["--keep", "b"], ["--undo"], ["start the last two pad clips on beat 2"], ["--undo"]], with_some_clips_on),
    "the clips that were just put there": (in_turn(
        *[text for bar in (3, 1) for text in (
            lines(*({"do": "copy", "track": "Pad", "bars": [a, a], "goal": goal} for a, goal in ((21, 3), (22, 6)))),
            lines(*[one for n in (2, 3, 4) for one in (says(f"start on beat {n}"), {**shift(to=[bar, n]), "track": "Pad"})]))],
        lines({**shift(by=1), "track": "Pad"}), lines({**shift(bars=[21, 22], to=[21, 2]), "track": "Pad"}), lines({**shift(by=1), "track": "Pad"})), [
        ["copy the last two pad clips to bars 3 and 6"], {"text": TRY, "here": START}, ["--undo"], ["copy the last two pad clips to bars 3 and 6 again"], [TRY], ["--keep", "c"], ["shift them a beat later"],
        ["--undo"], ["start the last two pad clips on beat 2 of the first measure"], ["move the clips a beat later"]], with_some_clips_on),
    "half a message": (lambda: by_half, [["Unmute the pad. Also shift the two clips so that they both start on the downbeat"], ["--undo"], ["unmute the pad, and mute the clap"], ["--undo"], ["Unmute the pad. Also fade out the hats"], ["unmute all vocals and mute the pad"]], with_some_clips),
    "a name that went": (always(lines(level("Pad", -1))), [["pad down 1 dB"], ["rename pad to Lead voice"], ["a bit less"]], renamed_later),
    "several meanings": (always(THE_DRUM), [
        ["unmute the drum"], ["--keep", "b"], ["and less of that"], ["--show", "a bit less of that"], ["--keep", "now"], ["unmute all tracks"], ["--undo"], ["--json", "unmute the drum"],
        {"text": "unmute the drum", "versions": 1}, ["--undo"]], drums_off),
    "several meanings on the page": (always(THE_DRUM), [
        {"text": "unmute the drum", "here": MIDDLE}, {"keep": "A", "id": 1}, {"keep": "now", "id": 1}, {"keep": "B", "id": 1}, {"text": "unmute the drum", "here": START}], drums_off),
    "a meaning that is never heard near": (always(lines(means("pad down at the start"), level("Pad", -3, 1, 2), means("pad down at the end"), level("Pad", -3, 21, 24))), [["pad down"]], None),
    "one meaning is left": (in_turn(
        lines(means("unmute the kick"), mute("Kick", do="unmute"), means("the kick again"), mute("Kick", do="unmute")), lines(means("mute it"), mute("Kick"), means(""), mute("Kick", do="unmute")),
        lines(means("x"), mute("Drum", do="unmute"), means("unmute the kick"), mute("Kick", do="unmute")), lines(means("x"), mute("Drum", do="unmute")), "No."), [
        ["unmute the kick"], ["--undo"], ["the kick back"], ["--undo"], ["kick please"], ["--undo"], ["the drum"]], drums_off),
    "a meaning far away": (in_turn(
        lines(means("pad down at the start"), level("Pad", -3, 1, 2), means("pad down at the end"), level("Pad", -3, 21, 24)),
        lines(means("the kick"), level("Kick", -3), means("the clap"), level("Clap", -3), means("the pad at the end"), level("Pad", 2, 23, 24)) + "\nWhich one?",
        "What do you mean?", *[lines(means("the clap"), level("Clap", -3), means("pad late"), level("Pad", -3, 17, 18))] * 2), [
        ["pad down"], {"text": "drums down 3 dB", "here": START}, ["hm"], {"text": "less of that", "here": START}, {"text": "less of the pad, and mute all vocals", "here": MIDDLE}], pad_late),
    "meanings that sound the same": (in_turn(
        lines(means("the bus down"), level("Tops", -3), means("both down"), level("Hats", -3), level("Clap", -3), means("the kick down"), level("Kick", -3)),
        lines(means("the bus down"), level("Tops", -3), means("both down"), level("Hats", -3), level("Clap", -3))), [["drums down 3 dB"], ["--keep", "b"], ["--undo"], ["drums down 3 dB"]], None),
    "options": (lambda: by_option, [["three options for the pad"], ["--keep", "c"], ["give me 9 versions of it"], ["--show", "five quick ideas for the clap"], ["which version is better?"]], None),
    "all and all but": (in_turn("I can't do that.", '{"do":"unmute","tracks":["Clap"]}\nThe rest is on.', lines(mute("Clap")), lines(mute("Clap")), ALL_ON), [
        ["Mute everything"], ["unmute all tracks"], ["mute all but the kick and the pad"], ["--undo"], ["mute all but Kick"], ["turn on all tracks"]], pad_late),
    "what the person hears": (in_turn(
        lines(level("Hats", -2)), lines(level("Hats", -2)), lines(level("Clap", -2)), lines(level("Clap", -2, 9, 10)), lines(level("Pad", 0)), lines(level("Kick", 0), level("Pad", 1)),
        lines({"do": "level", "tracks": ["Hats", "Clap", "Hats"], "by": 1}), lines({"do": "copy", "track": "Tops", "bars": [13, 16], "goal": 1}), "Hats plays now. Clap is heard in bars 1 to 4."), [
        {"text": "hats down 2 dB", "here": MIDDLE}, {"text": "and again", "here": {"bars": [1, 24], "at": 18}}, {"text": "clap down 2 dB", "here": START}, {"text": "clap down 2 dB in bars 9 to 10", "here": START},
        {"text": "pad as it is", "here": START}, {"text": "pad up", "here": START}, ["hats and clap up 1"], {"text": "tops at the start", "here": START}, ["what plays?"], {"keep": "before", "id": 8}, {"keep": "after", "id": 8}], None),
    "names, groups and what goes": (in_turn(
        lines({"do": "rename", "names": {"kick": "Hats", "Hats": "Kick", "Pad": "Warm pad"}}), lines({"do": "delete", "empty": True}), lines({"do": "delete", "empty": True}),
        lines({"do": "delete", "track": "Clap"}), lines({"do": "delete", "tracks": ["Warm pad", "Tops"]}), lines(level("Warm pad", -1)),
        lines({"do": "group", "tracks": ["Kick", "Warm pad"], "into": "Low end"}, level("Low end", -3)), lines({"do": "group", "tracks": ["Warm pad"], "into": None}), lines({"do": "ungroup", "track": "Low end"}),
        lines({"do": "delete", "track": "Warm pad", "bars": [1, 4]}), "", lines({"do": "delete", "tracks": ["Warm pad", "Tops"]})), [
        ["swap the names of the kick and the hats, and call the pad Warm pad"], ["delete all empty tracks"], ["delete the empty tracks"], ["delete the clap track"], ["--undo"],
        ["delete the warm pad and the tops"], ["and turn the warm pad down 1 dB"], ["put the kick and the warm pad in a group called Low end, and turn that down 3 dB"],
        ["take the warm pad out of its group"], ["ungroup low end"], ["delete the warm pad track"], ["delete the warm pad and the tops"], ["yes"], ["--undo"], ["--show", "clean up the empty tracks"]], with_empty_ones),
    "an old name": (always(lines(level("Fills 4", -2))), [["pad 2 down 2 dB"], ["rename pad 2 to Fills 5"]], and_the_pad_named_anew),
}  # fmt: skip


@pytest.mark.parametrize("name", TALKS)
def test_a_conversation_goes_the_same_way(tmp_path: Path, name: str) -> None:
    says, steps, prepared = TALKS[name]
    both(tmp_path, says, steps, prepared)
