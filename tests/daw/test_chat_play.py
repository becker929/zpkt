"""zpkt.daw.chat_play: a message that only wants to hear the song. No model is asked, and the song stays as it is."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import pytest
import soundfile as sf

from tests.daw.chat_song import RATE
from tests.daw.test_chat import Ask, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from tests.daw.test_chat_kinds import everyday
from zpkt.daw import chat_play, chat_words
from zpkt.daw.model import Project

PLAYS = {
    "play bar 1": (1, None),
    "Play from bar 9.": (9, None),
    "give me a player from bar 1": (1, None),
    "can you play from the start?": (1, None),
    "play the whole song": (1, None),
    "start the song at bar 5": (5, None),
    "jump to 17": (17, None),
    "loop 1 to 8": (1, 8),
    "loop bar 3": (3, 3),
    "let me hear bars 13 to 16 again": (13, 16),
    "play the first four bars": (1, 4),
    "play the drop": (9, 16),
    "play from the drop": (9, None),
}
EDITS = """loop bars 1 to 8 four times
loop the kick in bars 1 to 8
play the hats in bars 1 to 8
start the hats at bar 9
the pad should play from bar 9
play bars 5 to 8 twice
make the drop louder
bring the song down 2 dB from bar 9
copy bars 1 to 8 to bar 17
play it""".splitlines()


@pytest.mark.parametrize(("message", "place"), PLAYS.items())
def test_what_only_wants_to_hear(song: Project, message: str, place: tuple[int, int | None]) -> None:
    assert chat_play.wanted(message, {**chat_words.state(song), "sections": {"drop": (9, 16)}}) == place


@pytest.mark.parametrize("message", EDITS)
def test_what_is_an_edit_or_says_no_place(song: Project, message: str) -> None:
    assert chat_play.wanted(message, {**chat_words.state(song), "sections": {"drop": (9, 16)}}) is None


def test_no_everyday_message_is_taken_for_it() -> None:
    for words, given in everyday():
        assert chat_play.wanted(words, given) is None, words


def test_it_plays_and_the_song_stays_as_it_is(ask: Ask, song: Project) -> None:
    one, server = ask(lambda _b: lines(level("Kick", 1)))
    was = (song.dir / "project.json").read_bytes()
    turn = one.say("loop 13 to 16")
    assert turn.plays == {"from": 13, "to": 16} and turn.said == "Bars 13 to 16, round and round."
    assert len(sf.read(turn.before)[0]) == 4 * RATE  # a bar is a second here
    turn = one.say("play from bar 9")
    assert turn.plays == {"from": 9, "to": None} and turn.bars == [9, 24]
    assert (song.dir / "project.json").read_bytes() == was and server.asked == []
    assert one.say("play bar 90").failed == "The song has bars 1 to 24, so I can't play that."
    one.say("kick up 1 dB")
    assert "play" not in str(server.asked[0]["messages"][-3:])  # the model has no use for it


def test_an_edit_of_nothing_is_not_written(ask: Ask, song: Project) -> None:
    was = (song.dir / "project.json").read_bytes()
    one, _server = ask(lambda _b: lines({**level("Kick", 0), "bars": [1, 2]}))
    turn = one.say("change something at bars 1 to 2 that does nothing")
    assert not turn.lines and turn.said == "That changes nothing, so I wrote nothing."
    assert (song.dir / "project.json").read_bytes() == was
