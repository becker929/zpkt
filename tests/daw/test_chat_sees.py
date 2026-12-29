"""zpkt.daw.chat_sees: what the model sees of a song, and looks up in it. Each part is off until it is named."""

# ruff: noqa: F811 (the fixtures of test_chat)
from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from tests.daw.test_chat import Ask, ask, level, lines, song  # noqa: F401  (ask and song are fixtures)
from zpkt.daw import chat, chat_sees, chat_words, edits, openrouter
from zpkt.daw.model import Project

PARTS = [
    {"tracks": ["Kick"], "into": "", "kind": "kick", "beat": "on every beat", "bars": [[1, 24]]},
    {"tracks": ["Hats", "Clap"], "into": "Tops", "kind": "hats", "beat": "between the beats", "bars": [[13, 24]]},
]


def with_eyes(one: chat.Chat, *tells: str) -> chat.Chat:
    """The chat with these parts on, and the sounds measured already."""
    one.rig = dataclasses.replace(one.rig, daw_chat_tells=frozenset(tells))
    run = one.run

    def measured(argv: Any, hears: Any) -> int:
        if argv[0] == "parts":
            hears(json.dumps({"parts": PARTS}))
            return 0
        return run(argv, hears)

    one.run = measured
    return one


def last(server: Any, n: int = -1) -> str:
    return str(server.asked[n]["messages"][-1]["content"])


def test_nothing_more_is_told_while_it_is_off(ask: Ask) -> None:
    one, server = ask(lambda _b: lines(level("Hats", -2)))
    one.say("this is too loud", here={"bars": [13, 16], "at": 13, "id": 0, "key": "now"})
    system = server.asked[0]["messages"][0]["content"]
    assert (
        system[0]["text"] == chat_words.RULES and "PERSON HEARS" not in last(server) and "tools" not in server.asked[0]
    )
    assert "WHAT THE TRACKS" not in system[1]["text"] and "CLIPS" not in system[1]["text"]


def test_what_the_person_hears_stands_behind_the_message(ask: Ask, song: Project) -> None:
    edits.change(song, "Pad.on=false")
    song.save()
    one, server = ask(lambda _b: lines({"do": "unmute", "track": "Pad"}, {"do": "mute", "track": "Kick"}))
    with_eyes(one, "here")
    first = one.say("pad on, kick off", here={"bars": [13, 16], "at": 13, "id": 0, "key": "now"})
    assert last(server).endswith(
        "THE PERSON HEARS: bars 13 to 16 of the song as it is.\n"
        "Heard there: Kick (kick on every beat), Hats + Clap (hats between the beats)."
    )
    one.say("no kick since then", here={"bars": [13, 16], "at": 13, "id": first.id, "key": "after"})
    assert last(server).endswith(
        "Heard there: Hats + Clap (hats between the beats), Pad.\n"
        "Your last edit: Pad on again; Kick muted. In these bars it brought in Pad and took out Kick."
    )
    one.say("this is better", here={"bars": [13, 16], "at": 13, "id": first.id, "key": "before"})
    assert 'the song without your edit "pad on, kick off", to compare' in last(server)


def test_what_is_muted_is_told_apart_from_what_is_heard(song: Project) -> None:
    off = {"tracks": ["Hats", "Clap"], "into": "Tops", "kind": "kick", "beat": "on every beat", "bars": [[13, 24]]}
    parts = [PARTS[0], {**off, "muted": ["Hats", "Clap"], "by": ["Tops"]}]
    song.track("Tops")["on"] = False
    state = chat_words.state(song)
    heard, muted = chat_sees.song(song, state, parts, {"sounds"}).split("AND WHAT WOULD PLAY, IF IT WERE ON:")
    assert "Kick: kick on every beat" in heard and "Hats" not in heard
    assert muted.strip() == (
        "Hats + Clap, layers of one sound into Tops: kick on every beat, bars 13 to 24. It isn't heard: Tops is muted"
    )
    told = chat_sees.now(chat_sees.Hears((13, 16)), state, parts, {"here"})
    assert "Heard there: Kick (kick on every beat), Pad." in told
    assert told.endswith("Not heard there: Hats + Clap (kick on every beat; Tops is muted).")
    one = [{**parts[1], "muted": ["Clap"], "by": ["Clap"]}]
    assert "Clap (kick on every beat with Hats; Clap is muted)" in chat_sees.now(chat_sees.Hears((13, 16)), state, one, {"here"})  # fmt: skip
    assert "Clap isn't heard: Clap is muted" in chat_sees.song(song, state, one, {"sounds"})
    down = [{**parts[1], "by": [], "down": ["Hats"]}]  # an unmute doesn't bring it back, so it is no candidate
    assert "Hats" not in chat_sees.song(song, state, down, {"sounds"}) + chat_sees.now(chat_sees.Hears((13, 16)), state, down, {"here"})  # fmt: skip
    assert "turned all the way down" in chat_sees.look({"at": "track", "track": "Hats"}, song, state, down, [], lambda *_a: 1)  # fmt: skip


def test_what_plays_is_measured_before_the_next_message(ask: Ask, song: Project) -> None:
    """A mute changes it, so an answer that rests on the older one would be wrong."""
    one, _server = ask(lambda _b: lines({"do": "mute", "track": "Pad"}))
    with_eyes(one, "sounds")
    one.say("pad off")
    assert one._measures is not None
    one._measures.join(5)
    assert one._plays is not None and one._plays[0] == chat._mark((one.dir / chat.PROJECT).read_bytes())


def test_it_looks_things_up_and_goes_on(ask: Ask) -> None:
    looks = [
        lines({"do": "look", "at": "find", "word": "pad"}, {"do": "look", "at": "track", "track": "Pad"}),
        lines({"do": "look", "at": "sounds", "bars": [1, 4]}, {"do": "look", "at": "history"}),
        lines(level("Pad", -2)),
    ]
    one, server = ask(lambda _b: looks[len(server.asked) - 1])
    with_eyes(one, "looks")
    turn = one.say("that soft one is too loud")
    assert turn.lines == ["Pad.volume=-17dB"] and len(server.asked) == 3
    assert turn.looked == ["find pad", "track Pad", "sounds [1, 4]", "history"]
    told = last(server, 1)
    assert "THE SONG SAYS:\nfind pad:\nPad: the track Pad, Pad" in told
    assert "Pad (pad): -15 dB, Reverb -20, bars 1-24" in told and 'Pad: "Pad" 1-24' in told
    assert "Kick: kick on every beat, bars 1 to 24" in last(server) and "Hats + Clap" not in last(server)
    assert "Nothing was changed yet." in last(server)
    sent = json.dumps(server.asked)
    assert not any(word in sent for word in ("private folder", ".wav", "Secret name", str(one.dir)))


def test_it_does_not_look_for_ever(ask: Ask) -> None:
    one, server = ask(lambda _b: lines({"do": "look", "at": "history"}))
    turn = with_eyes(one, "looks").say("what now")
    assert len(server.asked) == 1 + chat_sees.MOST_LOOKS and "Look up nothing more." in last(server)
    assert turn.failed.startswith("Nothing was changed")


def test_a_look_is_no_edit_while_it_is_off(ask: Ask) -> None:
    one, _server = ask(lambda _b: lines({"do": "look", "at": "history"}))
    assert "there is no edit 'look'" in one.say("what now").failed


def test_clips_and_samples_are_told_by_name_and_never_by_path(song: Project) -> None:
    text = chat_sees.song(song, chat_words.state(song), PARTS, {"sounds", "names"})
    assert (
        "Kick: kick on every beat, bars 1 to 24" in text and "Hats + Clap, layers of one sound into Tops: hats" in text
    )
    assert 'Hats: "Hats" 1-8 13-24' in text and "/" not in text and ".wav" not in text


@pytest.mark.parametrize(
    ("asked", "found"),
    [
        ({"at": "track", "track": "Nobody"}, "Nobody"),
        ({"at": "knobs", "track": "Kick"}, "no plug-in"),
        ({"at": "notes", "track": "Kick", "bars": [1, 2]}, "No notes"),
        ({"at": "find", "word": "hat"}, "Hats: the track Hats"),
        ({"at": "find", "word": "teapot"}, "Nothing here is called teapot"),
        ({"at": "everything"}, "there is no look at 'everything'"),
        ({"at": "sounds", "bars": "all"}, "Kick: kick on every beat"),
    ],
)
def test_each_look_answers(song: Project, asked: dict[str, Any], found: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_sees.in_rust, "knobs", lambda *_a: [])
    got = chat_sees.look({"do": "look", **asked}, song, chat_words.state(song), PARTS, [], lambda *_a: 1)
    assert found in got


def test_notes_are_told_with_bar_beat_and_name() -> None:
    clip = {"kind": "midi", "start": 128.0, "end": 132.0, "start_rel": 0.0, "loop_on": False, "loop_start": 0.0, "loop_end": 4.0,
            "notes": [[36, 0.0, 0.5, 100], [43, 2.5, 0.25, 90]]}  # fmt: skip
    assert chat_sees.notes({"clips": [clip]}, (33, 33), None) == "33:1 C1 0.5; 33:3.5 G1 0.25"  # type: ignore[arg-type]


def test_a_tool_call_becomes_the_same_line() -> None:
    body = openrouter.body_of(openrouter.QUICK, "one", "R", "S", [("user", "m")], [chat_sees.CALL])
    assert body["tools"][0]["function"]["name"] == "look"
    assert openrouter._as_line('{"at": "track", "track": "Kick"}') == '{"do": "look", "at": "track", "track": "Kick"}'
    assert json.loads(openrouter._as_line("{broken"))["do"] == "look"
