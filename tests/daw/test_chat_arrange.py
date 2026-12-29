"""zpkt.daw.chat_arrange: a part of the song over many bars, and the parts of the song by name. No model is asked here."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import pytest

from tests.daw.test_chat import Ask, Row, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat_words, edits
from zpkt.daw.chat_arrange import KIND
from zpkt.daw.model import Project
from zpkt.daw.words import BAR


def bars_of(song: Project, track: str) -> set[int]:
    clips = next(t for t in Project.load(song.dir).tracks if t["name"] == track)["clips"]
    return {int(c["start"] // BAR) + 1 for c in clips}


@pytest.mark.parametrize(
    ("message", "needs"),
    [
        ("repeat the kick of bars 9 to 12 through the whole song", True), ("loop bars 1-8 of the hats until bar 24", True),
        ("copy the clap from bars 9 to 12 over bars 1 to 8", True), ("bring the pad back until the end", True),
        ("let the kick play what the clap plays", True), ("extend the kick to the end", True), ("loop the pad 4 times", True),
        ("use the kick instead of the clap in bars 1 to 8", True), ("repeat bars 9 to 16 of everything until bar 48", True),
        ("loop bars 9 to 12 of the clap over bars 1 to 40", True), ("the kick goes on through bars 9 to 16", True), ("the clap of bar 9 every 4 bars", True), ("copy bar 9 of the clap to every fourth bar", True),
        ("take the kick out every 8 bars", False), ("mute the clap every other bar", False),
        ("copy the clap from bars 9 to 12 to bar 1", False), ("hats down 2 dB for the whole song", False), ("kick up, all the way", False),
        ("mute the pad until bar 9", False), ("bring the pad back in bars 9 to 16", False), ("move the clap to bar 9", False),
    ],
)  # fmt: skip
def test_when_it_is_needed(song: Project, message: str, needs: bool) -> None:
    assert KIND.wanted(message, chat_words.state(song), []) is needs


def test_a_part_goes_on_until_a_bar(ask: Ask, song: Project) -> None:
    one, server = ask(lambda _b: lines({"do": "repeat", "track": "Hats", "bars": [1, 4], "into": [1, 30]}))
    turn = one.say("loop bars 1 to 4 of the hats until bar 30")
    assert turn.lines == ["Hats: copy 0 16 to 0 until 120"] and turn.changed == [
        "Hats: bars 1 to 4 repeated over bars 1 to 30"
    ]
    assert bars_of(song, "Hats") == set(range(1, 31)) and bars_of(song, "Kick") == set(range(1, 25)) and not turn.doubts
    assert turn.bars[0] == 5 and turn.before and turn.after  # the first bar that isn't as it was
    assert '"do":"repeat"' in server.asked[0]["messages"][-1]["content"]
    one.undo()
    assert bars_of(song, "Hats") == {*range(1, 9), *range(13, 25)}


def test_onto_another_track(ask: Ask, song: Project) -> None:
    one, _server = ask(
        lambda _b: lines({"do": "repeat", "track": "Kick", "onto": "Clap", "bars": [1, 24], "into": [1, 24]})
    )
    turn = one.say("let the clap play what the kick plays")
    assert turn.lines == ["Kick: copy 0 96 to 0 until 96 on Clap"] and turn.changed == [
        "Clap plays what Kick plays, bars 1 to 24"
    ]
    clap = next(t for t in Project.load(song.dir).tracks if t["name"] == "Clap")
    assert len(clap["clips"]) == 24 and {c["name"] for c in clap["clips"]} == {"Kick.wav"}


def test_every_so_many_bars(ask: Ask, song: Project) -> None:
    """What is between stays, and so does the one that it is copied from."""
    one, _server = ask(
        lambda _b: lines({"do": "repeat", "track": "Hats", "onto": "Clap", "bars": [1, 1], "into": [8, 24], "every": 8})
    )
    turn = one.say("the hats of bar 1 also on the clap, every 8 bars from bar 8")
    assert turn.lines == [f"Hats: copy 0 4 to {beat} on Clap" for beat in (28, 60, 92)] and not turn.doubts
    assert turn.changed == ["Hats's bar 1 on Clap every 8 bars, from bar 8 to 24"] and turn.bars[0] == 8
    assert bars_of(song, "Clap") == {8, *range(9, 25)}
    edit = {"do": "repeat", "track": "Hats", "bars": [8, 8], "into": [8, 24], "every": 8, "goal": 16}
    assert KIND.lines(edit, song) == ["Hats: copy 28 32 to 60", "Hats: copy 28 32 to 92"]


def test_a_whole_part_of_the_song(ask: Ask, song: Project) -> None:
    """Where a track is silent in the part, it is silent in each copy. The bars that are new can be named at once."""
    answer = lines(
        {"do": "repeat", "tracks": {}, "bars": [9, 16], "into": [25, 40]},
        {"do": "mute", "track": "Pad", "bars": [33, 40]},
    )
    one, _server = ask(lambda _b: answer)
    turn = one.say("repeat bars 9 to 16 of everything until bar 40, and mute the pad in bars 33 to 40")
    assert len(turn.edits) == 5 and not turn.left_out and not turn.doubts
    assert bars_of(song, "Hats") == {*range(1, 9), *range(13, 25), *range(29, 33), *range(37, 41)}
    assert turn.changed[0] == "Kick, Hats, Clap and Pad: bars 9 to 16 repeated over bars 25 to 40"


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        ({"track": "Clap", "bars": [1, 8], "into": [9, 24]}, "Clap plays nothing in bars 1 to 8"),
        ({"track": "Flute", "bars": [1, 8], "into": [9, 24]}, "no track 'Flute'"),
        ({"track": "Kick", "onto": "Tops", "bars": [1, 8], "into": [9, 24]}, "Tops a group track"),
        ({"track": "Kick", "bars": [1, 80], "into": [9, 24]}, '"bars" goes from a first to a last bar, up to 24'),
        ({"track": "Kick", "bars": [1, 8]}, "into"),
        ({"track": "Kick", "bars": [1, 8], "into": [9, 24], "every": 4}, '"every" is a number of bars, from 8 to 16'),
        ({"track": "Kick", "bars": [1, 8], "into": [1, 8]}, "where it already plays"),
    ],
)
def test_what_cannot_be(ask: Ask, edit: Row, why: str) -> None:
    one, _server = ask(lambda _b: lines({"do": "repeat", **edit}))
    turn = one.say("loop the kick until the end")
    assert why in turn.failed and not turn.edits


def test_bars_that_nobody_said_are_doubted(ask: Ask) -> None:
    one, _server = ask(lambda _b: lines({"do": "repeat", "track": "Kick", "bars": [1, 4], "into": [5, 12]}))
    assert "you didn't say bars 5 to 12" in one.say("loop bars 1 to 4 of the kick until bar 20").doubts[0]["why"]


def test_what_a_copy_leaves_behind_is_told(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda b: lines({"do": "repeat", "track": "Pad", "bars": [1, 4], "into": [5, 24]})
                       if "loop" in b["messages"][-1]["content"] else lines({"do": "mute", "track": "Pad", "bars": [3, 4]}))  # fmt: skip
    one.say("mute the pad in bars 3 to 4")
    assert (
        "the mutes of Pad in bars 1 to 4 stay there"
        in one.say("loop bars 1 to 4 of the pad to the end").doubts[0]["why"]
    )


def test_it_adds_to_what_is_there(song: Project) -> None:
    """A copy is heard only in its bars."""
    before = [dict(c) for c in song.tracks[0]["clips"]]
    after = edits.apply(song, ["Kick: copy 0 16 to 96 until 110"])
    assert after.tracks[0]["clips"][: len(before)] == before and after.end_beat() == 110


# ---- the parts of the song ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "parts"),
    [
        ("the drop is bars 33 to 64", {"drop": (33, 64)}), ("intro 1-16, second drop: 97-128", {"intro": (1, 16), "drop 2": (97, 128)}),
        ("bars 17 to 32 are the build", {"build": (17, 32)}), ("hats down in the break (bars 65 to 80)", {"break": (65, 80)}),
        ("drop 2 is 97 to 128", {"drop 2": (97, 128)}), ("drop 2 to 4 dB off the hats", {}), ("drop 2-3 dB", {}),
        ("mute the pad in bars 9 to 12", {}), ("the drop is bars 200 to 300", {}), ("Verse: bars 9-24. Chorus: bars 25-40", {"verse": (9, 24), "chorus": (25, 40)}),
    ],
)  # fmt: skip
def test_the_bars_of_a_part_are_told_once(message: str, parts: Row) -> None:
    assert chat_words.parts_named(message, 144) == parts


def test_a_part_keeps_its_bars_in_every_conversation(ask: Ask) -> None:
    one, server = ask(
        lambda b: lines(level("Hats", -2, 13, 24))
        if "hats" in b["messages"][-1]["content"].split("\n")[0]
        else "Noted."
    )
    one.say("the drop is bars 13 to 24, and the second verse is bars 5 to 8")
    one.new()
    turn = one.say("hats down 2 dB in the drop")
    now = server.asked[-1]["messages"][-1]["content"]
    assert (
        now
        == "hats down 2 dB in the drop\n(The drop is bars 13 to 24.\nHeard in bars 13 to 24: Kick, Hats, Clap, Pad.)"
    )
    assert not turn.doubts and turn.edits
    one.say("the drop is bars 9 to 24")  # said anew
    one.say("mute the pad in the drop, and in verse 2")
    assert (
        "The verse 2 is bars 5 to 8" in (now := server.asked[-1]["messages"][-1]["content"]) and "bars 9 to 24" in now
    )
    one.say("drop the pad 2 dB")
    assert server.asked[-1]["messages"][-1]["content"] == "drop the pad 2 dB"
