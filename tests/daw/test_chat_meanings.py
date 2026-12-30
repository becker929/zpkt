"""A message with more than one meaning: each is a version with a name of its own, and nothing is made until one is taken."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.test_chat import Ask, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat, chat_cli, chat_words, edits
from zpkt.daw.model import Project

HERE = {"bars": [13, 16], "at": 13, "id": 0, "key": "now"}


def means(says: str) -> dict[str, Any]:
    return {"do": "reading", "says": says}


def mute(track: str, *bars: int, do: str = "mute") -> dict[str, Any]:
    return {"do": do, "track": track, **({"bars": list(bars)} if bars else {})}


THE_DRUM = lines(
    means("unmute the kick"), mute("Kick", do="unmute"),
    means("unmute the tops, two tracks"), mute("Hats", do="unmute"), mute("Clap", do="unmute"),
)  # fmt: skip


@pytest.fixture
def quiet(song: Project) -> Project:
    for line in ("Kick.on=false", "Hats.on=false", "Clap.on=false"):
        edits.change(song, line)
    song.save()
    return song


def test_each_meaning_is_a_version_with_a_name_and_the_song_stays(ask: Ask, quiet: Project) -> None:
    one, server = ask(lambda _b: THE_DRUM)
    before, told = (quiet.dir / "project.json").read_bytes(), list[tuple[str, Any]]()
    turn = one.say("unmute the drum", lambda what, row: told.append((what, row)), here=HERE)
    assert len(server.asked) == 1  # as quick as a message with one meaning
    assert [what for what, _row in told] == ["versions", "version", "version", "whole"]
    assert [(v["name"], v["says"]) for v in turn.versions] == [("A", "unmute the kick"), ("B", "unmute the tops, two tracks")]  # fmt: skip
    assert (quiet.dir / "project.json").read_bytes() == before and not turn.edits and not turn.kept and turn.ok
    assert turn.bars == [13, 16] and not turn.said and not turn.left_out and not any(v["doubts"] for v in turn.versions)
    now, a, b = (sf.read(file)[0] for file in (turn.before, *(v["after"] for v in turn.versions)))
    assert min(np.abs(now - a).max(), np.abs(now - b).max(), np.abs(a - b).max()) > 0.01

    kept = one.keep(turn.id, "B")
    assert [edit["track"] for edit in kept.edits] == ["Hats", "Clap"] and kept.kept == "B"
    one.say("a bit less of that")
    assert "Version B (unmute the tops, two tracks):" in server.asked[-1]["messages"][2]["content"]


def test_the_terminal_tells_the_name_of_each(ask: Ask, quiet: Project, capsys: pytest.CaptureFixture[str]) -> None:
    one, _server = ask(lambda _b: THE_DRUM)
    chat_cli.Talk(one, chat_cli.Player(False)).say("unmute the drum")
    out = capsys.readouterr().out
    assert "A: unmute the kick. Kick on" in out and "B: unmute the tops, two tracks. " in out


def test_one_plain_meaning_is_just_made(ask: Ask, quiet: Project) -> None:
    for answer in (
        lines(mute("Kick", do="unmute")),
        lines(means("unmute the kick"), mute("Kick", do="unmute")),  # one is no choice
        lines(means("unmute the kick"), mute("Kick", do="unmute"), means("the kick again"), mute("Kick", do="unmute")),
        lines(means("mute the kick"), mute("Kick"), means("unmute the kick"), mute("Kick", do="unmute")),  # it is muted
        lines(
            means("x"), mute("Drum", do="unmute"), means("unmute the kick"), mute("Kick", do="unmute")
        ),  # no such track
    ):
        one, server = ask(lambda _b, answer=answer: answer)
        turn = one.say("unmute the kick")
        assert turn.kept == "after" and not turn.versions and turn.changed == ["Kick on again"], answer
        assert len(server.asked) == 1 and not turn.left_out
        one.undo()


def test_who_asks_for_one_version_gets_the_best_guess(ask: Ask, quiet: Project) -> None:
    one, _server = ask(lambda _b: THE_DRUM)
    assert one.say("unmute the drum", versions=1).changed == ["Kick on again"]


def test_all_tracks_have_one_meaning(ask: Ask, quiet: Project) -> None:
    one, _server = ask(lambda _b: THE_DRUM)
    turn = one.say("unmute all tracks")
    assert not turn.versions and {edit["track"] for edit in turn.edits} == {"Kick", "Hats", "Clap"}


def test_it_goes_where_every_meaning_is_heard(ask: Ask, quiet: Project) -> None:
    one, _server = ask(lambda _b: THE_DRUM)
    turn = one.say("unmute the drum", here={"bars": [1, 4], "at": 1, "id": 0, "key": "now"})
    assert turn.bars == [1, 4]  # the hats are heard there
    clap = lines(means("unmute the kick"), mute("Kick", do="unmute"), means("unmute the clap"), mute("Clap", do="unmute"))  # fmt: skip
    one, _server = ask(lambda _b: clap)
    turn = one.say("unmute the drum", here={"bars": [1, 4], "at": 1, "id": 0, "key": "now"})
    assert turn.bars == [9, 12] and turn.said == "This plays bars 9 to 12, where you hear the difference between them."
    assert all(v["after"] for v in turn.versions)


def test_a_meaning_that_is_heard_far_away_is_told(ask: Ask, song: Project) -> None:
    answer = lines(means("pad down at the start"), level("Pad", -3, 1, 2), means("pad down at the end"), level("Pad", -3, 21, 24))  # fmt: skip
    one, _server = ask(lambda _b: answer)
    turn = one.say("pad down")
    assert turn.kept == "after" and turn.edits == [level("Pad", -3, 1, 2)]
    assert turn.left_out == [
        {"edit": "pad down at the end", "why": "this is heard in bars 21 to 24, far from the first meaning"}
    ]


def test_two_that_sound_the_same_are_one(ask: Ask, song: Project) -> None:
    both = (level("Hats", -3), level("Clap", -3))
    answer = lines(means("the bus down"), level("Tops", -3), means("both down"), *both, means("the kick down"), level("Kick", -3))  # fmt: skip
    one, _server = ask(lambda _b: answer)
    turn = one.say("drums down 3 dB")
    assert [(v["name"], v["says"]) for v in turn.versions] == [("A", "the bus down"), ("B", "the kick down")]
    one, _server = ask(lambda _b: lines(means("the bus down"), level("Tops", -3), means("both down"), *both))
    turn = one.say("drums down 3 dB")
    assert not turn.versions and turn.kept == "after" and turn.edits == [level("Tops", -3)] and turn.after


def test_a_part_that_every_meaning_has() -> None:
    texts = [lines(level("Pad", -1), means("one"), mute("Kick"), means("two."), mute("Clap")), lines(mute("Hats"))]
    got = chat_words.readings(texts)
    assert [says for says, _texts in got] == ["one", "two"]
    each = [[edit["track"] for text in its for edit in chat_words.read(text)[0]] for _says, its in got]
    assert each == [["Pad", "Kick", "Hats"], ["Pad", "Clap", "Hats"]]
    inside = json.dumps({**means("one"), "edits": [mute("Kick")]}) + json.dumps({**means("two"), "edits": [mute("Clap")]})  # fmt: skip
    assert [chat_words.read(its[0])[0] for _says, its in chat_words.readings([inside])] == [[mute("Kick")], [mute("Clap")]]  # fmt: skip
    assert chat_words.readings(["What do you mean?"]) == [("", ["What do you mean?"])]
    assert len(chat_words.readings([lines(*(means(str(n)) for n in range(9)))])) == chat_words.MOST_READINGS


def test_the_rules_say_how_and_that_it_is_rare() -> None:
    assert '{"do":"reading","says":"unmute the 4x4 kick, three tracks"}' in chat_words.RULES
    assert "your best guess first" in chat_words.RULES and "That is nearly always so." in chat_words.RULES
    assert chat.USUAL <= chat_words.MOST_READINGS
