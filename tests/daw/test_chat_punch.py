"""zpkt.daw.chat_punch: more power for a kick, with a compressor and with several versions. No model is asked here."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from tests.daw.test_chat import Ask, Row, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat_punch, chat_words, native
from zpkt.daw.chat_punch import KIND
from zpkt.daw.model import Project

HARDER = {"do": "compress", "track": "Kick", "amount": 6, "attack": 5, "release": 80, "up": 3}


@pytest.fixture
def with_one(song: Project) -> Project:
    """The song with one of Live's compressors in it, which the new ones are made from. It is switched off."""
    knobs = {"Threshold": 1, "Ratio": 4, "Attack": 1, "Release": 30, "AutoReleaseControlOnOff": "false", "Gain": 0,
             "GainCompensation": "false", "DryWet": 1, "Model": 1, "Knee": 6, "LookAhead": 0, "LogEnvelope": "true"}  # fmt: skip
    xml = "".join(f'<{k}><Manual Value="{v}"/></{k}>' for k, v in knobs.items())
    held = f'<Compressor2 Id="1"><On><Manual Value="false"/></On>{xml}</Compressor2>'.encode()
    project = Project.load(song.dir)
    pad = next(t for t in project.tracks if t["name"] == "Pad")
    pad["devices"].append({
        "index": 0, "kind": "live", "tag": "Compressor2", "name": "Compressor", "on": False, "latency": None, "print": "c",
        "xml": project.put(held), "automated": False, "native": native.read(ET.fromstring(held)),
    })  # fmt: skip
    project.save()
    return project


@pytest.mark.parametrize(
    ("message", "needs", "many"),
    [
        ("compress the kick", True, 0), ("put a compressor on the pad", True, 0), ("squash the hats a bit", True, 0),
        ("glue the drums together", True, 0), ("make the kick punchier", True, 5), ("I want more power from the kick", True, 5),
        ("the kick should hit harder, give me seven ideas", True, 7), ("new round: 4 options for a more powerful kick", True, 4),
        ("three ways to compress the kick", True, 3), ("compress the kick by 6 dB, a few versions", True, 3),
        ("kick up 2 dB so that it hits harder", True, 0),
        ("saturate the kick with 6 dB of drive", True, 0), ("clip the kick", True, 0), ("drive the kick harder, four versions", True, 4),
        ("I'm clipping, bring the master down 1.5 dB", False, 0), ("cut the clips of the pad", False, 0), ("I hear the pad distort", False, 0),
        ("the kick is too heavy", False, 0), ("less punch in the kick", False, 0), ("make the drop bigger", False, 0),
        ("kick down 2 dB", False, 0), ("make the pad bigger", False, 0), ("give me three options for the pad", False, 0),
    ],
)  # fmt: skip
def test_when_it_is_needed_and_in_how_many_versions(song: Project, message: str, needs: bool, many: int) -> None:
    state = chat_words.state(song)
    assert KIND.wanted(message, state, []) is needs
    assert not needs or len(KIND.ways(message, state)) == many


def test_a_round_after_a_round(song: Project) -> None:
    state, before = chat_words.state(song), [{"message": "make the kick punchier", "edits": [], "said": ""}]
    assert KIND.wanted("I like C, give me four more ideas like it", state, before)
    assert KIND.ways("I like C, give me four more ideas like it", state) == chat_punch.NEAR[:4]
    assert not KIND.wanted("hats down 2 dB", state, before)


def test_zpkt_finds_the_threshold_and_keeps_it_to_itself(ask: Ask, with_one: Project) -> None:
    one, server = ask(lambda _b: lines(HARDER))
    turn = one.say("compress the kick by 6 dB")
    assert turn.changed == ["Kick compressed up to 6 dB, attack 5 ms, release 80 ms, then 3 dB up"] and not turn.doubts
    (edit,), (line,) = turn.edits, turn.lines
    assert line.startswith(f"Kick/+device comp threshold={edit['threshold']:g}dB ratio=4 attack=5 release=80")
    assert turn.before and turn.after
    assert not list((with_one.dir / "renders").glob("Kick_*"))  # what it listened to is no render of the song's
    one.say("and now the hats down 2 dB")
    sent = json.dumps(server.asked[-1])
    assert "compress" in sent and "threshold" not in sent and "Kick.wav" not in sent


@pytest.mark.parametrize(("amount", "attack"), [(3, 1), (6, 5), (12, 20)])
def test_the_loudest_moments_lose_what_was_asked(amount: float, attack: float) -> None:
    rate, t = 44100, np.arange(2 * 44100) / 44100
    kick = np.tile(0.3 * np.sin(2 * np.pi * 55 * t) * np.exp(-6 * (t % 0.5)), (2, 1))
    edit = {**HARDER, **chat_punch.USUAL, "amount": amount, "attack": attack}
    held = KIND.fits(edit, lambda _track: (kick, rate))
    out = native.run({"device": "Compressor2", "threshold": 10 ** (held["threshold"] / 20), "ratio": 4.0, "attack": attack,
                      "release": 80.0, "knee": 6.0, "peak": True, "look": 0, "gain": 0.0, "makeup": False, "wet": 1.0,
                      "key_cut": None}, kick, rate)  # fmt: skip
    loud = np.abs(kick).max(axis=0) > 0.01
    lost = -20 * np.log10(np.min(np.abs(out).max(axis=0)[loud] / np.abs(kick).max(axis=0)[loud]))
    assert lost == pytest.approx(amount, abs=0.3)


@pytest.mark.parametrize(("do", "kind", "word"), [("drive", "soft", "driven softly"), ("clip", "hard", "clipped")])
def test_drive_goes_by_how_loud_the_track_is_and_keeps_its_peaks(do: str, kind: str, word: str, song: Project) -> None:
    quiet = np.full((2, 100), 0.25, np.float32)  # -12 dB
    held = KIND.fits({"do": do, "track": "Kick", "amount": 6.0, "mix": 40.0}, lambda _track: (quiet, 44100))
    assert KIND.lines(held, song) == [f"Kick/+device drive drive=18dB type={kind} out=-12dB wet=0.4"]
    assert KIND.plain(held) == f"Kick {word} by 6 dB, 40% of it"
    assert KIND.told(held) == {"do": do, "track": "Kick", "amount": 6.0, "mix": 40.0}
    held = KIND.fits({"do": do, "track": "Kick", "amount": 6.0, "mix": 100.0}, lambda _track: None)
    assert held["push"] == 12 and held["out"] == -6 and "are a guess" in KIND.doubt("clip the kick", {}, held, song)


def test_a_track_that_cannot_be_heard_alone_gets_a_guess_and_a_doubt(song: Project) -> None:
    held = KIND.fits({**HARDER, **chat_punch.USUAL}, lambda _track: None)
    assert held["threshold"] == -14.0 and "are a guess" in KIND.doubt("compress the kick", {}, held, song)
    assert "threshold" not in KIND.told(held) and "guess" not in KIND.told(held)


def test_what_the_message_gives_is_taken(ask: Ask, with_one: Project) -> None:
    one, _server = ask(lambda _b: lines({"do": "compress", "track": "Kick", "threshold": -20, "ratio": 4}))
    turn = one.say("add a compressor on the kick, threshold -20 dB, ratio 4:1")
    assert turn.changed == ["Kick compressed from -20 dB, 4 to 1, attack 10 ms, release 80 ms"] and not turn.doubts
    one.undo()
    assert "ratio of 8" in one.say("compressor on the kick, threshold -20 dB, ratio 8:1").doubts[0]["why"]


def test_what_cannot_be_done_is_said(ask: Ask, song: Project, with_one: Project) -> None:
    one, server = ask(lambda _b: lines({**HARDER, "bars": [9, 12]}))
    assert "not for some bars" in one.say("compress the kick in bars 9 to 12").failed and len(server.asked) == 1
    pad = next(t for t in with_one.tracks if t["name"] == "Pad")
    pad["devices"].clear()
    with_one.save()
    one, _server = ask(lambda _b: lines(HARDER))
    assert "only to a song that has one of Live's" in one.say("compress the kick").failed


def test_a_round_of_five_plays_eight_bars_and_one_is_kept(ask: Ask, with_one: Project) -> None:
    def says(body: Row) -> str:
        n = next(n for n, way in enumerate(chat_punch.WAYS) if body["messages"][-1]["content"].endswith(way))
        return [
            lines({**HARDER, "attack": 25}),
            lines({"do": "eq", "track": "Kick", "band": "bell", "hz": 60, "db": 3, "bars": [1, 8]}),
            lines(level("Pad", -3)),
            lines({**HARDER, "amount": 12, "mix": 40}),
            lines({"do": "eq", "track": "Kick", "band": "bell", "hz": 60, "db": 2}, {**HARDER, "attack": 15}),
        ][n]

    one, server = ask(says)
    turn = one.say("make the kick hit harder")
    assert [v["name"] for v in turn.versions] == list("ABCDE") and len(server.asked) == 5
    assert turn.bars == [1, 8] and turn.before and all(v["after"] and not v["no_sound"] for v in turn.versions)
    assert len(turn.versions[4]["lines"]) == 2 and "edits" not in Project.load(with_one.dir).data
    assert [v["doubts"] for v in turn.versions] == [[]] * 5  # zpkt chose the bars and the tracks of the round
    alone, after_eq = (turn.versions[n]["edits"][-1]["threshold"] for n in (0, 4))
    assert alone != after_eq  # it hears what the edits before it did
    assert one.keep(turn.id, "E").lines == Project.load(with_one.dir).data["edits"]
    assert one.keep(turn.id, "now").kept == "now"
