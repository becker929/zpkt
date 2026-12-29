"""A knob in the chat (zpkt.daw.chat_knobs): what the model is told of it, and what becomes of its answer. The plug-in is
`toy_vst3.c`, the program in Rust opens it, and no model is asked."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
import os
import platform
import struct
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.daw.test_chat import Ask, Row, ask, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.ableton_live import config
from zpkt.daw import chat_knobs, chat_words
from zpkt.daw.model import Project

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = [
    pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program"),
    pytest.mark.skipif(sys.platform != "linux", reason="the toy is built for Linux"),
]


@pytest.fixture
def toy(song: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Project]:
    """The song with a plug-in on its pad, "Velvet Toy", and its knobs may be told."""
    inside = tmp_path / f"private folder/toy3.vst3/Contents/{platform.machine()}-linux"
    inside.mkdir(parents=True)
    source = Path(__file__).with_name("toy_vst3.c")
    subprocess.run(["cc", "-shared", "-fPIC", "-O2", "-o", inside / "toy3.so", source, "-lm"], check=True)
    state = song.put(struct.pack("<5d", 0.5, 1.0, 0.0, 0.0, 0.0))
    plug = {"index": 0, "on": True, "automated": False, "kind": "vst3", "name": "Velvet Toy", "tag": "PluginDevice",
            "path": str(inside.parents[1]), "xml": song.put(b"<PluginDevice/>"), "print": "toy", "state": state}  # fmt: skip
    song.track("Pad")["devices"] = [plug]  # type: ignore[list-item]
    song.save()
    monkeypatch.setenv("ZPKT_PROGRAM", PROGRAM)
    monkeypatch.setenv("ZPKT_DAW_RUST", "on")
    monkeypatch.setenv("ZPKT_DAW_CHAT_TELLS", "knobs")
    config.rig.cache_clear()
    yield song
    subprocess.run([PROGRAM, "daw", "keep", "--stop"], capture_output=True)


def knob(**more: Any) -> str:
    return lines({"do": "knob", "track": "Pad", "device": "Velvet Toy", "knob": "Drive", **more})


def test_what_leaves_this_machine(ask: Ask, toy: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    """Written out, so that a change of it is seen."""
    one, server = ask(lambda _b: knob(to="80 %"))
    turn = one.say("turn the drive of the pad up")
    asked = server.asked[0]["messages"][-1]["content"]
    assert asked.split("some bars only.\n")[1] == (
        "Pad, Velvet Toy: Drive 50 % [0 % to 100 %]; Cutoff 20.0 kHz [20 Hz to 20.0 kHz]; Type Off [Off, Soft, Hard]; "
        "Tone (Late) 0 [0 to 100]; Size (Late) 0 [0 to 100]"
    )
    all_of_it = json.dumps([body["messages"] for body in server.asked])
    assert not [no for no in ("vst3", "private folder", "Secret name", "param", ".wav") if no in all_of_it]
    assert turn.changed == ["Drive of Velvet Toy on Pad at 80 % (it was 50 %)"]
    assert one.say("hats down 2 dB").message and "Cutoff" not in server.asked[-1]["messages"][-1]["content"]
    # The switch is off, as it is by default: no name of a plug-in or a knob goes out, and the person hears why.
    monkeypatch.setenv("ZPKT_DAW_CHAT_TELLS", "")
    config.rig.cache_clear()
    one, server = ask(lambda _b: "No.")
    turn = one.say("open the cutoff of the pad")
    assert "Velvet" not in (said := json.dumps(server.asked)) and "Drive" not in said and "kHz" not in said
    assert '"knobs" stands in daw_chat_tells' in turn.said and "up to 16 knobs" in turn.said


def test_a_turned_knob_is_like_any_other_edit(ask: Ask, toy: Project) -> None:
    answers = iter([knob(by="+30 %"), knob(by="-10 %"), "No."])
    one, server = ask(lambda _b: next(answers))
    turn = one.say("30% more drive on the pad")
    assert turn.ok and turn.before and turn.after and not turn.doubts, turn
    assert Project.load(toy.dir).data["edits"] == turn.lines == ["Pad/Velvet Toy.param100=0.8 (Drive: 80 %)"]
    again = one.say("a bit less")  # it is still about that knob
    assert again.changed == ["Drive of Velvet Toy on Pad at 70 % (it was 80 %)"]
    assert "Drive 80 %" in server.asked[-1]["messages"][-1]["content"]
    one.undo()
    assert Project.load(toy.dir).data["edits"] == turn.lines
    one.undo()
    assert "knobs" not in Project.load(toy.dir).track("Pad")["devices"][0]


def test_what_cannot_be_is_said(ask: Ask, toy: Project) -> None:
    answers = iter([knob(to="80 %", bars=[1, 8]), knob(to="200 %"), knob(to="60 %")])
    one, server = ask(lambda _b: next(answers))
    assert "whole song only" in one.say("drive of the pad to 80% in bars 1 to 8").failed
    assert one.say("drive of the pad to the top").changed  # it gets a second try, with why
    assert "goes from 0 % to 100 %" in server.asked[2]["messages"][-1]["content"]


def test_what_its_message_does_not_say_is_doubted(ask: Ask, toy: Project) -> None:
    one, _server = ask(lambda _b: knob(to="80 %"))
    assert one.say("drive of the pad to 60%").doubts[0]["why"] == "you didn't say 80 %"
    one.undo()
    toy.track("Pad")["devices"][0]["on"] = False
    toy.save()
    assert "Velvet Toy is switched off" in one.say("drive of the pad to 80%").doubts[0]["why"]


def test_which_messages_and_which_tracks(toy: Project) -> None:
    state = chat_words.state(toy)
    kind = chat_knobs.Knobs()
    for yes in (
        "velvet toy a bit warmer",
        "cutoff of the pad to 2 kHz",
        "what about the attack on the clap",
        "less resonance",
        "turn the drive on the pad down a bit",
        "20% more drive on the pad",
        "pan osc A a bit left",
    ):
        assert kind.wanted(yes, state, []), yes
    for no in (
        "hats down 2 dB",
        "make the pad warmer",
        "a bit less",
        "mute the toys",
        "bring the drop in at 33",
        "drive the pad a bit",
        "more drive on the pad",
        "compress the kick with a slow attack",
    ):  # these add a device
        assert not kind.wanted(no, state, []), no
    knobbed: Row = {"message": "", "edits": [{"do": "knob", "track": "Pad"}]}
    assert kind.wanted("a bit less", state, [knobbed]) and kind.wanted("Too much!", state, [knobbed])
    panned: Row = {"message": "", "edits": [{"do": "knob", "track": "Pad", "knob": "A Pan"}]}
    assert kind.wanted("pan it 20 left", state, [panned]) and not kind.wanted("pan the pad 20 left", state, [])
    assert not kind.wanted("hats down 2 dB", state, [panned])
    about = lambda words, before=(): chat_knobs._about(words, state, before)  # noqa: E731
    assert about("drive on the pad") == ["Pad"] and about("attack of the clap") == ["Clap", "Tops"]
    assert about("velvet toy a bit warmer") == ["Pad"] and about("a bit less", ["Clap"]) == ["Clap"]
    assert about("more drive") == ["Pad"]


def test_only_the_plug_ins_that_have_the_knob_are_told(ask: Ask, toy: Project) -> None:
    other = {**toy.track("Pad")["devices"][0], "index": 1, "path": "/usr/lib/vst3/none.vst3", "name": "Gone"}
    toy.track("Kick")["devices"] = [{**toy.track("Pad")["devices"][0], "name": "Second Toy"}]
    toy.track("Pad")["devices"].append(other)  # type: ignore[arg-type]
    toy.save()
    one, _server = ask(lambda _b: "")
    told = one.shown("more cutoff on the pad")[0]["messages"][-1]["content"]
    assert "Velvet Toy" in told and "Second Toy" not in told and "Gone" not in told
