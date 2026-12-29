"""zpkt.daw.chat_order and chat_heard: "the third" is counted by code, and "which are audible?" is read from the song."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import pytest

from tests.daw.test_chat import Ask, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from tests.daw.test_chat_kinds import everyday
from zpkt.daw import chat_heard, chat_order, chat_words, edits
from zpkt.daw.model import Project

NAMES = ["Kick", "Hats", "Clap", "Pad", "Pad 2"]
COUNTED = {
    "The third is the one to keep, mute the first two": "Pad is the one to keep, mute Kick and Hats",
    "the third in your earlier sequence should be unmuted": "Pad should be unmuted",
    "mute the first and third": "mute Kick and Pad",
    "mute the first, second and third tracks": "mute Kick, Hats and Pad",
    "the last two down 2 dB": "Hats and Pad down 2 dB",
    "unmute option 3 and bring the 2nd one up": "unmute Pad and bring Hats up",
    "play the last one": "play Pad",
}
OTHER = """the second drop should be louder
mute the hats in the first 8 bars
undo the last one
hats down at first
open the first version
the last change was better""".splitlines()


@pytest.mark.parametrize(("message", "meant"), COUNTED.items())
def test_words_that_count_become_names(message: str, meant: str) -> None:
    assert chat_order.in_names(message, ["Kick", "Hats", "Pad"], "", NAMES) == meant


@pytest.mark.parametrize("message", OTHER)
def test_words_that_count_something_else_stay(message: str) -> None:
    assert chat_order.in_names(message, ["Kick", "Hats", "Pad"], "", NAMES) == message


def test_a_place_that_the_list_does_not_have() -> None:
    with pytest.raises(chat_order.NotThere, match="That list has 2: 1 Kick and 2 Pad 2"):
        chat_order.in_names("mute the third", ["Kick", "Pad 2"], "", NAMES)


def test_this_is_the_track_that_plays_alone() -> None:
    for message, meant in {
        "mute this one": "mute Clap", "This has the 4x4 kick": "Clap has the 4x4 kick", "bring it up 2 dB": "bring Clap up 2 dB",
        "this part should be louder": "this part should be louder", "bring the pad up, mute it": "bring the pad up, mute it",
    }.items():  # fmt: skip
        assert chat_order.in_names(message, [], "Clap", NAMES) == meant


def test_no_everyday_message_is_read_otherwise(song: Project) -> None:
    for words, given in everyday():
        names = [t["name"] for t in given["tracks"]]
        assert chat_order.in_names(words, [], "", names) == words and not chat_heard.wanted(words, given)


def test_a_list_is_heard_in_order_and_counted_in(ask: Ask, song: Project) -> None:
    """As on December 29, 2026: three parts in three places, one of them to keep. The song has to stay as it is until the mutes."""
    edits.change(song, "Pad.on@ 0:off 32:on")
    song.save()
    one, server = ask(lambda _b: '{"do": "mute", "tracks": ["Kick", "Clap"]}')
    was = (song.dir / "project.json").read_bytes()
    turn = one.say(
        "play the kick, the clap and the pad one at a time in order and tell me the order",
        here={"bars": [1, 4], "at": 1},
    )
    assert (song.dir / "project.json").read_bytes() == was and server.asked == []
    assert [(row["name"], row["bars"]) for row in turn.solos] == [("Kick", [1, 4]), ("Clap", [9, 12]), ("Pad", [9, 12])]
    assert turn.in_order and turn.said == "1 Kick, 2 Clap and 3 Pad. Clap plays from bar 9 and Pad plays from bar 9."
    turn = one.say("the third is the one to keep, mute the first two")
    assert turn.typed == "the third is the one to keep, mute the first two"
    assert "Pad is the one to keep, mute Kick and Clap" in str(server.asked[-1]["messages"][-1])
    assert {edit["track"] for edit in turn.edits} == {"Kick", "Clap"} and not turn.doubts
    one.say("the third in your earlier sequence should be louder")
    assert "Pad should be louder" in str(server.asked[-1]["messages"][-1])
    assert one.say("mute the fifth").failed == "That list has 3: 1 Kick, 2 Clap and 3 Pad. Nothing was changed"


def test_the_key_that_plays_is_this(ask: Ask) -> None:
    one, server = ask(lambda _b: lines(level("Hats", 2)))
    solos = one.say("solo each track", here={"bars": [13, 16], "at": 13})
    one.say("bring this one up 2 dB", here={"bars": [13, 16], "at": 14, "id": solos.id, "key": "solo2"})
    assert "bring Hats up 2 dB" in str(server.asked[-1]["messages"][-1])


def test_who_is_heard(ask: Ask, song: Project) -> None:
    edits.change(song, "Tops.on=false")  # the hats and the clap play into it
    song.save()
    one, server = ask(lambda _b: "")
    turn = one.say("how many are audible?", here={"bars": [5, 12], "at": 6})
    assert turn.said == "2 tracks are heard in bars 5 to 12: 1 Kick and 2 Pad."
    assert turn.listed == ["Kick", "Pad"] and server.asked == []
    assert one.say("which tracks are muted?", here={"bars": [5, 12], "at": 6}).said == (
        "2 tracks are silent in bars 5 to 12, though there are clips: 1 Hats (Tops is muted) and 2 Clap (Tops is muted)."
    )
    state = chat_words.state(song)
    for message in ("how loud is the kick?", "what is on the pad", "which one has the 4x4 kick", "mute what is on"):
        assert not chat_heard.wanted(message, state)


def test_unmute_all_means_all(ask: Ask, song: Project) -> None:
    for line in ("Pad.on@ 0:off 32:on", "Clap.on=false", "Kick.on=false"):
        edits.change(song, line)
    song.save()
    one, _server = ask(lambda _b: '{"do": "unmute", "tracks": ["Clap", "Kick"]}\nThe pad is muted in some bars only.')
    turn = one.say("unmute all tracks")
    assert {edit["track"] for edit in turn.edits} == {"Clap", "Kick", "Pad"} and not turn.said and not turn.doubts
    pad = one._load().track("Pad")
    assert pad["on"] and not (pad.get("moves") or {}).get("on")
