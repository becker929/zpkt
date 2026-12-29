"""zpkt.daw.chat in Rust (zpkt-daw/crates/zpkt-chat) against Python's: the same sentences, edits and answers go through each
part of both, and the same conversations through both commands. The model is invented, and answers both alike."""

from __future__ import annotations

import argparse
import contextlib
import io
import itertools
import json
import os
import platform
import re
import struct
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_ported import newer
from tests.daw.chat_song import KEY, OpenRouter, Says, a_song
from tests.daw.test_chat import big_song, level, lines
from tests.daw.test_chat_punch import HARDER, with_one
from tests.daw.test_drive_in_rust import with_a_saturator
from tests.daw.test_offline import SERVER
from tests.daw.words_door import sentences
from zpkt.ableton_live import config
from zpkt.app import chat_page
from zpkt.daw import (
    chat,
    chat_checks,
    chat_cli,
    chat_ears,
    chat_hears,
    chat_kinds,
    chat_knobs,
    chat_punch,
    chat_words,
    edits,
    offline,
    openrouter,
    runs,
    say_several,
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
    song: Project, text: str, raws: list[Row], before: list[Row], last: list[int] | None, one_of: bool
) -> list[Row]:
    state, out = chat_words.state(song), list[Row]()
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


Steps = list[list[str] | str]  # a command line, or the lines of a typed conversation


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
                code, out = side.run([], step) if isinstance(step, str) else side.run([*step, "--quiet"] if "--show" not in step and "--undo" not in step else step)  # fmt: skip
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
    row["seconds"] = sorted(row["seconds"])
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
}  # fmt: skip


@pytest.mark.parametrize("name", TALKS)
def test_a_conversation_goes_the_same_way(tmp_path: Path, name: str) -> None:
    says, steps, prepared = TALKS[name]
    both(tmp_path, says, steps, prepared)
