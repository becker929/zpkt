"""What code puts right behind the model of zpkt.daw.chat, after the real sessions of December 29: "which ones?", "mute all but
three", "list muted tracks", a copy of a bus, and an answer that calls something heard that isn't."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

from typing import Any

import pytest

from tests.daw.test_chat import Ask, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat_checks, chat_heard, chat_words, edits
from zpkt.daw.model import Project

HERE = {"bars": [13, 16], "at": 13, "id": 0, "key": "now"}


def test_which_ones_goes_on_from_the_count(ask: Ask) -> None:
    one, server = ask(lambda _b: lines(level("Pad", -1)))
    first = one.say("How many tracks are audible now?", here=HERE)
    assert "heard in bars 13 to 16" in first.said
    assert one.say("Which ones", here=HERE).said == one.say("and which ones?", here=HERE).said == first.said
    assert not server.asked
    one.say("pad down 1 dB", here=HERE)
    one.say("which ones", here=HERE)  # that is about something else now
    assert len(server.asked) >= 2


def test_muted_tracks_are_told_of_the_whole_song(ask: Ask, song: Project) -> None:
    edits.change(song, "Pad.on=false")
    edits.change(song, "Kick.on@ 0:off 16:on")
    song.save()
    one, server = ask(lambda _b: "")
    said = one.say("List muted tracks", here=HERE).said
    assert "in the song" in said and "Pad (muted)" in said and "Kick (muted in 1 to 4)" in said
    said = one.say("which tracks are muted here?", here=HERE).said
    assert "in bars 13 to 16" in said and "Pad" in said and "Kick" not in said
    assert not server.asked


def test_bars_in_the_first_message_count(ask: Ask) -> None:
    one, _server = ask(lambda _b: "")
    assert "in bars 13 to 16" in one.say("which tracks play in bars 13 to 16?").said


ROWS = ["kick", "Fills 1", "MonoSaw 5 MIDI", "MonoSaw 9 MIDI", "Saw chord", "Voices 1"]


def a_state(*off: str) -> dict[str, Any]:
    row = {"kind": "audio", "db": 0, "pan": 0, "sends": [], "plays": [[1, 8]], "empty": False, "into": None}
    tracks = [{**row, "name": n, "heard": [] if n in off else [[1, 8]], "hush": "it is muted" * (n in off)} for n in ROWS]  # fmt: skip
    return {"tempo": 120, "bars": 8, "tracks": tracks}


@pytest.mark.parametrize(
    ("message", "missing"),
    [
        ("Mute all but the three Saw tracks", ["kick", "Voices 1"]),
        ("mute everything except Saw chord", ["kick", "MonoSaw 5 MIDI", "MonoSaw 9 MIDI", "Voices 1"]),
        ("Mute all but the two Saw tracks", []),  # which of the three? The model has to say
        ("mute all but the saws", []),  # a word that is no name is the model's to understand
        ("mute all but Saw chord in bars 1 to 4", []),
        ("mute the kick", []),
    ],
)
def test_all_but_these_leaves_no_other_on(message: str, missing: list[str]) -> None:
    made = [{"do": "mute", "track": "Fills 1"}]
    found = chat_checks.all_off(message, a_state(), a_state("Fills 1"), made)
    assert [edit["track"] for edit in found] == missing


@pytest.mark.parametrize("said", ["mute all tracks", "Please mute all tracks.", "Mute everything", "okay, now mute all please"])  # fmt: skip
def test_all_tracks_can_be_muted_whatever_the_model_says(ask: Ask, said: str) -> None:
    for answer in ("I can't mute every track at once.", lines({"do": "mute", "track": "Kick"})):
        one, _server = ask(lambda _b, answer=answer: answer)
        turn = one.say(said)
        assert {edit["track"] for edit in turn.edits} == {"Kick", "Hats", "Clap", "Pad"} and not turn.failed
        assert all(edit["do"] == "mute" for edit in turn.edits) and "can't" not in turn.said
        one.undo()


@pytest.mark.parametrize("said", ["mute all hats", "mute all but the kick and hats", "mute all tracks in bars 1 to 8", "why did you mute all tracks?", "mute all 3"])  # fmt: skip
def test_what_is_not_about_all_tracks_adds_nothing(said: str) -> None:
    assert not chat_checks.ALL_MUTED.fullmatch(said)


def test_a_copy_of_a_bus_is_a_copy_of_what_plays_into_it(song: Project) -> None:
    state = chat_words.state(song)
    made = chat_words.edits_of({"do": "copy", "track": "Tops", "bars": [13, 16], "goal": 9}, state)
    assert [edit["track"] for edit in made] == ["Hats", "Clap"] and all(edit["goal"] == 9 for edit in made)
    assert [e["track"] for e in chat_words.edits_of({"do": "mute", "track": "Tops"}, state)] == ["Tops"]


@pytest.mark.parametrize(
    ("said", "behind"),
    [
        ('The copy landed in bars 6-8 on "kick", so it is heard there now.', " But kick isn't heard: it is muted."),
        ("kick plays on every beat.", " But kick isn't heard: it is muted."),
        ("Fills 1 is already heard in bars 12 to 16.", " But Fills 1 is heard in bars 1 to 8 only."),
        ("Fills 1 is already heard in bars 5 to 6.", ""),
        ("Audible now: Fills 1 and Air 10\u201312.", ""),  # these are no bars
        ("kick is muted, so it is not heard.", ""),
        ("Nothing to change.", ""),
    ],
)
def test_an_answer_cannot_call_something_heard_that_is_not(said: str, behind: str) -> None:
    assert chat_heard.put_right(said, a_state("kick")) == said + behind


def test_the_model_is_told_that_nobody_hears_its_edit() -> None:
    row = {"message": "copy it", "edits": [{"do": "copy", "track": "Bus", "bars": [69, 71], "goal": 6}], "said": "",
           "silent": "Bars 6 to 9 sound the same as before. Bus: nothing plays on it in bars 6 to 8."}  # fmt: skip
    came = chat_words._came_of(row)
    assert came.endswith("\n(Nobody hears that. Bus: nothing plays on it in bars 6 to 8.)")
    assert "same as before" not in came  # what was measured stays here
    assert "Nobody" not in chat_words._came_of({**row, "silent": "Bars 6 to 9 sound the same as before."})
