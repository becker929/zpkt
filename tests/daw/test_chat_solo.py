"""zpkt.daw.chat_solo: tracks alone, to listen to. No model is asked, and the song stays as it is."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import RATE
from tests.daw.test_chat import Ask, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from tests.daw.test_chat_kinds import everyday
from tests.daw.test_rest import live
from zpkt.daw import chat, chat_checks, chat_solo, chat_words, edits
from zpkt.daw.model import Project


def nobody(_body: object) -> str:
    raise AssertionError("a model was asked")


SOLOS = """Give me every instrument soloed on its own option
solo the kick
Solo each track please
instead of solo, use mute and unmute
let me hear the pad by itself
can you play the hats alone?
play them one by one
make the hats solo
I want to listen to each track one at a time
solo everything except the pad
play the hats
let me hear the kick and the pad again
solo it""".splitlines()
NO_SOLOS = """solo the kick and turn it up 2 dB
mute the kick and solo the pad
hats down 2 dB in the solo
bring the pad up during the guitar solo
solo section is bars 9 to 16
mute the hats
leave the pad alone
play the hats in bars 1 to 8
the kick is alone in the intro, add the hats
mute everything except the kick""".splitlines()


@pytest.mark.parametrize("message", SOLOS)
def test_a_solo_is_only_listened_to(song: Project, message: str) -> None:
    assert chat_solo.wanted(message, chat_words.state(song))


@pytest.mark.parametrize("message", NO_SOLOS)
def test_what_changes_the_song_is_no_solo(song: Project, message: str) -> None:
    assert not chat_solo.wanted(message, chat_words.state(song))


def test_no_everyday_message_is_taken_for_one() -> None:
    """Nor for one that asks for options: these go to the model as ever."""
    for words, given in everyday():
        tracks = [
            {"role": "other", "heard": [[1, given["bars"]]], "hush": "", "plays": [], **t} for t in given["tracks"]
        ]
        assert not chat_solo.wanted(words, {**given, "tracks": tracks}) and not chat_checks.options(words), words


def test_each_track_has_a_key_and_the_song_stays_as_it_is(ask: Ask, song: Project) -> None:
    one, _server = ask(nobody)
    was = (song.dir / "project.json").read_bytes()
    turn = one.say("Give me every instrument soloed on its own option", here={"bars": [9, 16], "at": 10})
    assert (song.dir / "project.json").read_bytes() == was and not turn.lines and not turn.versions
    assert turn.bars == [9, 16] and [row["name"] for row in turn.solos] == ["Kick", "Hats", "Clap", "Pad"]
    assert turn.changed == ["4 tracks, each alone, in bars 9 to 16. The song stays as it is"]
    sounds = {row["name"]: sf.read(row["file"])[0] for row in turn.solos}
    assert {len(sound) for sound in sounds.values()} == {8 * RATE}  # a bar is a second here
    for name, hz in (("Kick", 55), ("Clap", 1500), ("Pad", 330)):  # nothing but its own tone
        power = np.abs(np.fft.rfft(sounds[name][:, 0]))
        assert abs(np.argmax(power) / 8 - hz) < 5
    assert np.abs(sounds["Hats"][: 3 * RATE]).max() == 0  # they come in at bar 13

    alone = one.say("solo the pad")
    assert [row["name"] for row in alone.solos] == ["Pad"] and alone.bars == [9, 16]  # where it was heard last
    with pytest.raises(chat.ProjectError, match="changed nothing"):
        one.keep(turn.id, "Kick")


def test_a_track_that_is_silent_there_is_played_where_it_sounds(ask: Ask) -> None:
    one, _server = ask(nobody)
    turn = one.say("solo the clap", here={"bars": [1, 4], "at": 1})
    assert (
        turn.bars == [9, 12] and turn.said == "Clap doesn't sound in the bars that you hear, so this plays from bar 9."
    )
    assert one.say("solo the pad in bars 5 to 6").bars == [5, 6]
    some = one.say("solo the clap and the pad", here={"bars": [1, 4], "at": 1})
    assert [(row["name"], row["bars"]) for row in some.solos] == [("Clap", [9, 12]), ("Pad", [1, 4])]
    assert some.said == "Clap plays from bar 9." and some.bars == [1, 4]


def test_a_track_that_cannot_be_played_is_named(ask: Ask, song: Project) -> None:
    song.track("Hats")["devices"] = [live(0, "Erosion")]
    song.save()
    one, _server = ask(nobody)
    turn = one.say("solo every track", here={"bars": [13, 16], "at": 13})
    assert [row["name"] for row in turn.solos] == ["Kick", "Clap", "Pad"]
    assert turn.short.get("missing", turn.missing[0]).startswith("Hats")


def test_a_model_hears_only_that_somebody_listened(ask: Ask) -> None:
    one, server = ask(lambda _b: lines(level("Kick", 1)))
    one.say("solo each track", here={"bars": [9, 16], "at": 10})
    one.say("kick up 1 dB")
    told = json.dumps(server.asked[0]["messages"])
    assert "The person listened to tracks alone. Nothing was changed." in told and "9 to 16" not in told


def test_old_solos_make_room(ask: Ask, song: Project) -> None:
    one, _server = ask(nobody)
    first, second, third = (one.say("solo the kick") for _ in range(3))
    assert [Path(turn.solos[0]["file"]).exists() for turn in (first, second, third)] == [False, True, True]


def test_options_are_offered_and_none_is_made(ask: Ask, song: Project) -> None:
    by = iter(range(1, 9))
    one, server = ask(lambda _b: lines(level("Hats", next(by))))
    was = (song.dir / "project.json").read_bytes()
    turn = one.say("give me two options for the hats, one louder and one a lot louder")
    assert len(turn.versions) == 2 and (song.dir / "project.json").read_bytes() == was
    ways = sorted(body["messages"][-1]["content"].split("YOUR WAY: ")[1] for body in server.asked)
    assert [way[:23] for way in ways] == ["make only option 1 of t", "make only option 2 of t"]


@pytest.mark.parametrize(
    ("message", "many"),
    [("four versions of the hats", 4), ("each pad on its own key", 3), ("give me some options", 3), ("open my versions", 0),
     ("what are the options?", 0), ("hats down 2 dB", 0), ("two ways to open the drop", 2), ("the pad has its own bus", 0)],
)  # fmt: skip
def test_how_many_options_a_message_asks_for(message: str, many: int) -> None:
    assert chat_checks.options(message) == many


def test_a_muted_track_is_not_soloed_with_the_others(ask: Ask, song: Project) -> None:
    edits.change(song, "Pad.on=false")
    song.save()
    one, _server = ask(nobody)
    assert "Pad" not in [row["name"] for row in one.say("solo every track").solos]
    said = one.say("solo the pad")
    assert not said.solos and said.said == "Not heard. Pad: it is muted."
