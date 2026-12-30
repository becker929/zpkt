"""What is heard tells the model of zpkt.daw.chat what a message is about, and not where its edits end. And the mistakes that
each size of its view made on December 29: "mute vocals" left a voice on, buses were called tracks, a shut gate was heard."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.test_chat import Ask, Row, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from tests.daw.test_chat_sees import last, with_eyes
from zpkt.daw import chat_checks, chat_heard, chat_words
from zpkt.daw.model import Project

HERE = {"bars": [13, 16], "at": 13, "id": 0, "key": "now"}


def mute(track: str, *bars: int) -> Row:
    return {"do": "mute", "track": track, **({"bars": list(bars)} if bars else {})}


@pytest.mark.parametrize(
    ("message", "wrote", "bars"),
    [
        ("mute the kick and the pad", [13, 16], None),
        ("hats down 2 dB", [13, 17], None),  # as in "bars 1 to 5", where 1 to 4 are heard
        ("mute the kick", [13, 14], None),  # "mute fills" became one of bars 69 to 71
        ("mute the kick", [9, 24], None),
        ("mute the first hit of the kick", [13, 13], [13, 13]),
        ("mute the kick", [1, 8], [1, 8]),  # it chose another place, and says so
        ("mute the kick here", [13, 16], [13, 16]),
        ("mute the kick in this part", [13, 16], [13, 16]),
        ("mute the currently open kick", [13, 16], [13, 16]),
        ("mute the kick in bars 13 to 16", [13, 16], [13, 16]),
        ("mute the last bar of the kick", [16, 16], [16, 16]),
        ("mute the kick until the drop", [13, 16], [13, 16]),
        ("give it more energy", [13, 16], [13, 16]),  # where is left to the model
    ],
)
def test_the_bars_that_are_heard_are_no_place(song: Project, message: str, wrote: list[int], bars: list[int] | None) -> None:  # fmt: skip
    checked = chat_checks.song_of(chat_words.state(song))
    got = chat_checks.not_only_here(checked, message, [mute("Kick", *wrote)], (13, 16))
    assert [edit.get("bars") for edit in got] == [bars]
    assert chat_checks.not_only_here(checked, message, [mute("Kick", *wrote)], None) == [mute("Kick", *wrote)]


def test_bars_from_an_earlier_message_stay(song: Project) -> None:
    checked = chat_checks.song_of(chat_words.state(song))
    for before in ({"message": "pad off", "edits": [mute("Pad", 13, 16)]}, {"message": "pad off in 13-16", "edits": []}):  # fmt: skip
        assert chat_checks.not_only_here(checked, "now mute the kick too", [mute("Kick", 13, 16)], (13, 16), [before]) == [mute("Kick", 13, 16)]  # fmt: skip
    two = [mute("Kick", 13, 16), mute("Kick", 1, 4)]  # it chose places
    assert chat_checks.not_only_here(checked, "mute the kick", two, (13, 16)) == two


def test_a_mute_without_bars_is_one_of_the_whole_song(ask: Ask) -> None:
    said = lines(mute("Kick", 13, 16), mute("Pad", 13, 16), mute("Kick"))
    one, server = ask(lambda _b: said)
    turn = with_eyes(one, "here").say("mute the kick and the pad", here=HERE)
    assert turn.lines == ["Kick.on=false", "Pad.on=false"] and not turn.doubts
    rules = server.asked[0]["messages"][0]["content"][0]["text"]
    assert "and not where to edit" in rules and "A question is about the whole song too" in rules


def test_without_the_wider_view_the_model_knows_no_such_bars(ask: Ask) -> None:
    one, _server = ask(lambda _b: lines(mute("Kick", 13, 16)))
    assert [edit.get("bars") for edit in one.say("mute the kick", here=HERE).edits] == [[13, 16]]


# ---- "vocals" is all of them -------------------------------------------------------------------------------------------

NAMES = {
    "Old kick": "kick", "Kick mid": "kick", "Kick low": "kick", "Vocals": "vocal", "Vocals leftover": "vocal", "Reference vocals": "vocal",
    "Eggman and Subaru fills": "other", "Fill loop": "other", "Bass": "bass", "Sub bass": "bass",
}  # fmt: skip


def a_state(*off: str) -> Row:
    row = {"kind": "audio", "db": 0, "pan": 0, "sends": [], "plays": [[1, 8]], "empty": False, "into": None}
    tracks = [{**row, "name": n, "role": role, "heard": [] if n in off else [[1, 8]], "hush": ""} for n, role in NAMES.items()]  # fmt: skip
    return {"tempo": 120, "bars": 8, "tracks": tracks}


@pytest.mark.parametrize(
    ("message", "made", "missing"),
    [
        ("Mute vocals and kick", ["Vocals", "Kick mid", "Kick low"], ["Vocals leftover", "Old kick"]),
        ("Mute fills.", ["Fill loop"], ["Eggman and Subaru fills"]),
        ("okay, now mute the fills please", ["Fill loop"], ["Eggman and Subaru fills"]),
        ("mute all vocals", ["Vocals"], ["Vocals leftover"]),
        ("mute vocals", ["Vocals", "Vocals leftover"], []),
        ("mute Vocals", ["Vocals"], []),  # a name
        ("mute bass", ["Bass"], []),  # a name too
        ("mute the kick", ["Old kick"], []),  # one of them may be meant
        ("mute the old kick", ["Old kick"], []),
        ("mute the fills except the Fill loop", ["Eggman and Subaru fills"], []),
        ("mute vocals and lower the kick", ["Vocals"], []),
        ("mute it", ["Vocals"], []),
    ],
)
def test_a_bare_word_means_all_of_its_kind(message: str, made: list[str], missing: list[str]) -> None:
    found = chat_checks.all_of_them(message, a_state(), a_state(*made), [mute(name) for name in made])
    assert found == [mute(name) for name in missing]


def test_the_missing_mutes_get_the_same_bars() -> None:
    found = chat_checks.all_of_them("mute fills in bars 1 to 4", a_state(), a_state(), [mute("Fill loop", 1, 4)])
    assert mute("Eggman and Subaru fills", 1, 4) in found and all(edit["bars"] == [1, 4] for edit in found)
    for other in ([], [level("Fill loop", -3)], [mute("Fill loop"), mute("Vocals", 1, 4)]):
        assert not chat_checks.all_of_them("mute fills", a_state(), a_state(), other)


def test_all_of_a_kind_is_one_meaning(ask: Ask, song: Project) -> None:
    song.track("Clap")["name"] = "Hats low"
    song.save()
    says = [{"do": "reading", "says": "one"}, mute("Hats"), {"do": "reading", "says": "the other"}, mute("Hats low")]
    one, _server = ask(lambda _b: lines(*says))
    turn = one.say("mute hats")
    assert not turn.versions and turn.lines == ["Hats.on=false", "Hats low.on=false"]


# ---- how many are heard ------------------------------------------------------------------------------------------------


def test_a_bus_is_no_track_when_a_question_has_two_parts(ask: Ask) -> None:
    one, server = ask(lambda _b: "Kick, Hats, Clap and Pad. One has a kick.")
    one.say("What is currently audible? How many tracks contain a kick", here=HERE)
    behind = "(Heard in {}, without buses and groups, which are no tracks of their own: Kick, Hats, Clap, Pad.)"
    assert last(server).endswith(behind.format("the song"))  # the bars that are heard are told only with `here`
    with_eyes(one, "here").say("What is currently audible? How many tracks contain a kick", here=HERE)
    assert behind.format("bars 13 to 16") in last(server)
    one.say("hats down 2 dB. mute the pad", here=HERE)
    assert "no tracks of their own" not in last(server)


@pytest.mark.parametrize("loud", [0.0, 0.2])
def test_a_shut_gate_is_not_heard(ask: Ask, song: Project, loud: float) -> None:
    """On HW003 a bass behind two gates is silent in bars 1 to 5. The chat counted it."""
    song.track("Pad")["devices"] = [{"index": 0, "kind": "live", "tag": "Gate", "name": "chops", "on": True}]
    song.save()
    one, server = ask(lambda _b: "")
    asked = list[list[str]]()

    def run(argv: Any, hears: Any) -> int:
        asked.append(list(argv))
        file = f"{argv[argv.index('--into') + 1]}/Pad.wav"
        sf.write(file, np.full((400, 2), loud), 44100)
        hears(f"Pad: {file}")
        return 0

    one.run = run
    said = one.say("How many tracks are audible now", here=HERE).said
    assert said.startswith("4 tracks" if loud else "3 tracks") and ("lets nothing through" in said) == (not loud)
    assert len(asked) == 1 and "--track=Pad" in asked[0] and "--track=Kick" not in asked[0] and not server.asked
    assert chat_heard.answer("heard", chat_words.state(song), (13, 16), ["Pad"])[0] == ["Kick", "Hats", "Clap"]
