"""zpkt.daw.chat_tracks: the chat gives tracks other names, groups them and deletes them. No model is asked here.

The lines are made by the program in Rust, so `ZPKT_RUST_PROGRAM` has to name it, as in CI."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import os

import pytest

from tests.daw.test_chat import Ask, Row, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat_checks, chat_sees, chat_words, edits
from zpkt.daw.chat_tracks import KIND, now_called
from zpkt.daw.model import Project

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")


@pytest.fixture(autouse=True)
def in_rust(monkeypatch: pytest.MonkeyPatch) -> None:
    if not PROGRAM:
        pytest.skip("ZPKT_RUST_PROGRAM names no program")
    monkeypatch.setenv("ZPKT_PROGRAM", PROGRAM)
    monkeypatch.setenv("ZPKT_DAW_RUST", "on")
    monkeypatch.setenv("ZPKT_PYTHON", "off")


def names(song: Project) -> list[str]:
    return [track["name"] for track in Project.load(song.dir).tracks]


@pytest.mark.parametrize(
    ("message", "needs"),
    [
        ("rename the pad to Warm pad", True), ("call the clap Snap from now on", True), ("give all tracks clearer names", True),
        ("delete the empty tracks", True), ("delete the empty tracks and buses", True), ("remove the clap track", True),
        ("clean up the unused tracks", True), ("put the kick and the pad in a group called Low", True), ("ungroup tops", True),
        ("move the kick into tops", True), ("take the hats out of tops", True), ("make a new group for the drums", True), ("make a drum group of the kick and the hats", True),
        ("hats down 2 dB", False), ("mute tops", False), ("take the clap out in bars 9 to 12", False), ("tops up 1 dB", False),
        ("remove the reverb from the pad", False), ("drop the hats in bars 17 to 24", False), ("the pad feels empty", False),
        ("bring the pad back in bars 9 to 16", False), ("cut the lows of tops", False), ("make the group of hits louder", False),
    ],
)  # fmt: skip
def test_when_it_is_needed(song: Project, message: str, needs: bool) -> None:
    assert KIND.wanted(message, chat_words.state(song), []) is needs


def test_several_new_names_at_once(ask: Ask, song: Project) -> None:
    one, server = ask(lambda _b: lines({"do": "rename", "names": {"kick": "Hats", "Hats": "Kick", "Pad": "Warm pad"}}))
    turn = one.say("swap the names of the kick and the hats, and call the pad Warm pad")
    assert names(song) == ["Hats", "Kick", "Clap", "Warm pad", "Tops", "Reverb", "Main"]
    assert turn.changed == ["Kick is called Hats now; Hats is called Kick now; Pad is called Warm pad now"]
    assert "sound the same as before" in turn.silent and turn.before and turn.after and not turn.doubts
    assert "The groups now: Tops (Hats, Clap)." in server.asked[0]["messages"][-1]["content"]
    one.undo()
    assert names(song) == ["Kick", "Hats", "Clap", "Pad", "Tops", "Reverb", "Main"]


def test_a_name_that_is_taken_is_refused(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines({"do": "rename", "names": {"Pad": "Clap"}}))
    turn = one.say("call the pad Clap")
    assert "two tracks would be called 'Clap'" in turn.failed and names(song)[3] == "Pad"


def test_the_empty_ones_go_and_the_answer_names_them(ask: Ask, song: Project) -> None:
    edits.keep(song, ["+track Noise audio", "+track Drum bus audio", "+track Loose midi out=Drum bus"])
    one, _server = ask(lambda _b: lines({"do": "delete", "empty": True}))
    turn = one.say("delete all empty tracks")
    assert names(song) == ["Kick", "Hats", "Clap", "Pad", "Tops", "Reverb", "Main"]
    assert turn.changed == ["Deleted 3 empty tracks and buses: Noise, Drum bus and Loose"] and not turn.versions
    assert "sound the same as before" in turn.silent and not turn.offer and not turn.doubts
    assert "no track, bus or group is empty" in one.say("delete the empty tracks").failed
    one.undo()
    assert "Loose" in names(song)


def test_a_track_that_is_heard_goes_only_after_a_yes(ask: Ask, song: Project) -> None:
    one, server = ask(lambda _b: lines({"do": "delete", "tracks": ["Pad", "Tops"]}))
    turn = one.say("delete the pad and the tops")
    assert turn.said == "Hats, Clap and Pad are heard now. Should I delete Pad and Tops, 4 tracks in all?"
    assert not turn.lines and "Pad" in names(song) and not turn.failed
    turn = one.say("yes")
    assert turn.lines == ['-tracks ["Pad","Tops"]'] and names(song) == ["Kick", "Reverb", "Main"]
    assert turn.changed == ["Deleted 4 tracks and buses: Hats, Clap, Pad and Tops"] and len(server.asked) == 1
    assert turn.before and turn.after and "same" not in turn.silent
    one.undo()
    assert len(names(song)) == 7


def test_what_is_muted_goes_at_once_and_is_told(ask: Ask, song: Project) -> None:
    edits.keep(song, ["Clap.on=false"])
    one, _server = ask(lambda _b: lines({"do": "delete", "track": "Clap"}))
    turn = one.say("delete the clap track")
    assert turn.changed == ["Deleted Clap. Clap had clips, and nobody heard them: it was off"]
    assert turn.lines == ['-tracks ["Clap"]'] and "Clap" not in names(song)


def test_into_a_group_and_out_of_it(ask: Ask, song: Project) -> None:
    answers = [
        lines({"do": "group", "tracks": ["Kick", "Pad"], "into": "Low end"}, level("Low end", -3)),
        lines({"do": "group", "tracks": ["Pad"], "into": None}),
        lines({"do": "ungroup", "track": "Low end"}),
    ]
    one, _server = ask(lambda _b: answers.pop(0))
    turn = one.say("put the kick and the pad in a group called Low end, and turn that down 3 dB")
    assert turn.changed[0] == "Kick and Pad put into a new group, Low end" and not turn.left_out
    assert names(song)[:3] == ["Low end", "Kick", "Pad"] and turn.changed[1] == "Low end 3 dB quieter"
    assert one.say("take the pad out of its group").changed == ["Pad taken out of its group"]
    assert one.say("ungroup low end").changed == ["The group Low end is gone, and its tracks stay"]
    assert names(song) == ["Kick", "Hats", "Clap", "Tops", "Pad", "Reverb", "Main"]


def test_no_bars_and_no_master(ask: Ask) -> None:
    one, _server = ask(lambda _b: lines({"do": "delete", "track": "Pad", "bars": [1, 4]}))
    assert 'Write "cut" for some bars' in one.say("delete the pad track").failed
    one, _server = ask(lambda _b: lines({"do": "delete", "track": "Main"}))
    assert "the master can't be deleted" in one.say("delete the main track").failed


def test_a_track_still_answers_to_its_old_name(ask: Ask, song: Project) -> None:
    edits.keep(song, ["Pad.name=Fills 4", "Hats.name=Tss"])
    made = Project.load(song.dir)
    made.track("Fills 4")["was"], made.track("Tss")["was"] = "Pad 2", "Hats"
    made.save()
    state = chat_words.state(made)
    assert now_called("mute pad 2, and the hats", state) == "mute Fills 4, and the hats"  # "hats" may be any
    assert now_called("rename the clap to Pad 2", state) == "rename the clap to Pad 2"
    one, _server = ask(lambda _b: lines(level("Fills 4", -2)))
    turn = one.say("pad 2 down 2 dB")
    assert turn.changed[0].startswith("Fills 4") and not turn.doubts and turn.typed == "pad 2 down 2 dB"
    assert "it was called Pad 2" in chat_sees.find("pad 2", made, state)


def test_empty_is_not_vague(song: Project) -> None:
    its = chat_checks.song_of(chat_words.state(song))
    assert not chat_checks.vague(its, "clean up the empty tracks") and chat_checks.vague(its, "the drop feels empty")
