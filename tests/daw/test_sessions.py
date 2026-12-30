"""scripts/sessions.py: the made-up conversations. A chat with a right model passes, and planted mistakes are found. No model is asked."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from scripts import daw_monkey, sessions
from scripts import session_judge as judge

from zpkt.ableton_live import config
from zpkt.daw import chat
from zpkt.daw.model import PROJECT, Project, ProjectError

HELD = json.loads(sessions.FILE.read_text())
Row = dict[str, Any]


@pytest.fixture
def begin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    for name, value in {"ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_CHAT": "true",
                        "ZPKT_EDIT_MODEL_SHADOW": "false", "ZPKT_DAW_KEEP": "off", "ZPKT_DAW_RUST": "off"}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    song, some = sessions.made_up(tmp_path, HELD["song"]).dir, list[sessions.Session]()

    def one() -> sessions.Session:
        some.append(sessions.Session(lambda: Project.load(song), sessions.Recorded()))
        return some[-1]

    yield one
    for session in some:
        session.end()
    config.rig.cache_clear()


def named(name: str) -> Row:
    return next(row for some in ("sessions", "goals") for row in HELD[some] if row["name"] == name)


@pytest.mark.parametrize("name", [row["name"] for row in HELD["sessions"]])
def test_a_chat_with_a_right_model_passes(begin: Callable[[], sessions.Session], name: str) -> None:
    one = begin()
    one.right = True
    told = one.replay(named(name)["steps"])
    assert not {row.id: row.why for row in told if row.verdict == "wrong"}
    assert [row.id for row in told if row.verdict == "skipped"] == [
        str(step["id"]) for step in named(name)["steps"] if step.get("only_if")
    ]


def test_mistakes_of_the_model_are_found_and_count_once(begin: Callable[[], sessions.Session]) -> None:
    """It mutes the wrong track. The next message is answered from the right song all the same."""
    one = begin()
    told = {row.id: row for row in one.replay(named("fifteen messages in a row")["steps"][:6])}
    assert told["3"].verdict == "wrong" and told["3"].why == [
        "still heard in bars 1 to 20: Ana (-22 dB), Ana harmony (-24 dB)", "changed too: Whistle",
    ]  # fmt: skip
    assert told["4"].verdict == "wrong" and told["5"].verdict == "right"  # and 4 is asked, since 3 went wrong
    now = one.song()
    assert now.track("Whistle")["on"] and not now.track("Ana harmony")["on"]
    assert [row["message"] for row in one.talk.history()][-3:] == [
        "no singing for now", "what is playing in the whole song now?", "how many tracks is that?",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("must", "why"),
    [
        ({"silent": ["Upright"]}, "still heard in bars 1 to 20: Upright (-20 dB)"),
        ({"silent": ["Organ"], "bars": [13, 16]}, ""),  # muted there, and its fade doesn't count
        ({"silent": ["Trumpet", "Tuba"]}, ""),  # it is on, and its group is muted
        ({"plays": ["Trumpet"]}, "not heard in bars 1 to 20: Trumpet (-120 dB)"),
        ({"plays": ["Ana"], "bars": [1, 8]}, ""),
        ({"plays": ["Ana"], "bars": [1, 8], "every": True}, "not heard in bars 1 to 8: Ana (-22 dB)"),
        ({"only": ["Ana"]}, "changed too: Thud"),
        ({"changed": ["Thud", "Ana"]}, "not changed: Ana"),
        ({"no_edit": True}, "it wrote into the song: Thud.volume=-7dB"),
        ({"as": [{"do": "level", "track": "Thud", "by": -3}]}, ""),
        ({"as": [{"do": "level", "track": "Thud", "by": -2}]}, "not as it should be: Thud"),
        ({"hears": [1, 4]}, "it plays bars 13 to 15, not bars 1 to 4"),
        ({"names": ["Ana"]}, "the answer leaves out Ana"),
        ({"counts": {"but": ["Click"]}}, "it doesn't say that there are 15"),
        ({"any": [[{"no_edit": True}], [{"changed": ["Thud"]}]]}, ""),
    ],
)
def test_each_check(begin: Callable[[], sessions.Session], must: Row, why: str) -> None:
    one = begin()
    one.door.begin("", ['{"do":"level","track":"Thud","by":-3}'])
    _turn, after = one.say("thud down 3 dB", {"bars": [13, 15], "at": 13})
    assert judge.wrong([must], after) == ([why] if why else [])


def test_what_only_keys_a_compressor_is_not_heard(begin: Callable[[], sessions.Session]) -> None:
    """The trumpet is behind a muted bus, and the bass is still ducked by it. So Main is another one without the trumpet."""
    one = begin()
    after = judge.After({"no_sound": ""}, one.song(), one.song(), one.talk.run)
    assert judge.unkeyed(after.now) == ["Upright/0.on=false"]
    names, bars = judge.who({"heard": True}, after), (1, 20)
    assert "Upright" in names and "Trumpet" not in names
    keyed = judge.After(after.turn, after.before, after.now, after.run)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(judge, "unkeyed", lambda _song: [])
        assert any(judge.differs(keyed, ["Trumpet"], bars))  # so the test above would find a fault
    assert not any(judge.differs(after, ["Trumpet"], bars))


def test_muted_is_by_a_switch_or_a_bus(begin: Callable[[], sessions.Session]) -> None:
    song = begin().song()
    assert [name for name in judge.with_clips(song) if judge.muted(song, name)] == [
        "Trumpet", "Trombone", "Tuba", "Whistle", "Click",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("said", "count"),
    [
        ("11 tracks are heard in bars 1 to 4: 1 Pad, 2 Pad 2 and 3 Pad 3.", 11),
        ("In bars 13 to 16 there are three tracks.", 3),
        ("No edit. Pad 2 is one of 7 tracks.", 7),
        ("Nothing is heard in bar 4.", 0),
        ("Pad 2 and Pad 3.", None),
    ],
)
def test_the_numbers_of_a_list_are_no_count(said: str, count: int | None) -> None:
    assert judge.counted(said, ["Pad", "Pad 2", "Pad 3"]) == count


def test_a_track_is_named_as_people_write_it() -> None:
    names = ["Pad", "Pad 2", "Pad 3", "Pad 4"]
    assert judge.named("Pad 2–4 are on", names) == ["Pad 2", "Pad 3", "Pad 4"]
    assert judge.named("pad and Pad 3", names) == ["Pad", "Pad 3"]


def test_a_goal_is_reached_or_not(begin: Callable[[], sessions.Session]) -> None:
    """The second model hears of the goal in words, and never which tracks are meant."""
    goal = named("the heartbeat at the start")
    there, talked = sessions.chats(begin(), goal)
    assert there and [row["hears"] for row in talked] == [
        "Bars 1 to 8 have no deep thump, or not all of it. It still plays near the end.",
        "A deep thump plays through bars 1 to 8. It still plays near the end.",
    ]
    words = goal["goal"] + " ".join(part.get(key, "") for part in goal["must"] for key in ("then", "else"))
    assert not judge.named(words, ["Thud", "Paper bag"])
    there, talked = sessions.chats(begin(), {**goal, "messages": ["what is it?"], "must": [{"silent": ["Upright"]}]})
    assert not there and talked[-1]["say"] == "GIVE UP"


def test_a_persons_song_is_worked_on_in_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, begin: Any, capsys: Any
) -> None:
    song = begin().talk.dir
    for name in sessions.LEFT_BEHIND:
        (song / name).mkdir(exist_ok=True)
        (song / name / "big").write_text("x")
    (tmp_path / "copy").mkdir()
    was = (song / PROJECT).read_bytes()
    with (
        pytest.raises(sessions.Stopped, match="was used"),
        sessions.copied(HELD["song"]["name"], tmp_path / "copy", 5, 0.01),
    ):
        pass
    monkeypatch.setattr(sessions, "touched", lambda *_: 0.0)
    with sessions.copied(HELD["song"]["name"], tmp_path / "copy", 5, 0.01) as (copy, may):
        may()
        assert copy != song and (copy / PROJECT).read_bytes() == was and not (copy / "renders").exists()
        assert chat.Spent().file.is_relative_to(tmp_path / "copy") and config.rig().daw_chat_dollars == 0.01
        Project.load(copy).data["tracks"].clear()
        monkeypatch.setattr(sessions, "touched", lambda *_: 1e12)
        with pytest.raises(sessions.Stopped, match="in use"):
            may()
    assert not copy.exists() and (song / PROJECT).read_bytes() == was and "as it was" in capsys.readouterr().out


def test_a_wrong_name_in_the_checks_is_told(begin: Callable[[], sessions.Session]) -> None:
    with pytest.raises((ValueError, ProjectError), match="Nobody"):
        begin().replay([{"id": "1", "say": "play it from bar 1", "must": [{"plays": ["Nobody"]}]}])


def test_a_long_walk_finds_an_undo_that_does_nothing(
    begin: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """scripts/daw_monkey.py --walk: right as it is, and wrong once undo leaves the song alone."""
    (tmp_path / "heard").mkdir()
    walk = lambda steps: daw_monkey.walk(  # noqa: E731
        begin().talk.dir, steps, np.random.default_rng(3), tmp_path / "heard", False, lambda: None
    )
    failed, did = walk(25)
    assert not failed and did["undo"] and did["level"] + did["mute"], capsys.readouterr().out
    begin().talk.book.file.unlink()  # what was typed before is no part of the next walk
    monkeypatch.setattr(chat.Chat, "_take_out", lambda *_: None)
    assert walk(12)[0] and "undo gives another song" in capsys.readouterr().out


def test_a_run_lets_go_of_what_it_made_and_stops_before_a_disk_is_full(
    begin: Callable[[], sessions.Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    one = begin()
    cache = one.talk.dir / "cache"
    monkeypatch.setattr(sessions, "CACHE_GB", 0.0)
    one.run(["render", str(one.talk.dir), "--rest"], lambda _line: None)
    assert cache.is_dir() and not any(file.suffix == ".npy" for file in cache.iterdir())
    one.needs = 1e9
    with pytest.raises(sessions.Stopped, match="GB are free on the disk of"):
        one.replay(HELD["sessions"][0]["steps"])


def test_a_run_that_breaks_off_tells_what_it_cost_and_what_came_of_it(
    begin: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    real, seen = judge.wrong, list[Any]()

    def breaks(must: Any, after: judge.After) -> list[str]:
        seen.append(must)
        if len(seen) > 1:
            chat.Spent().add(0.0123)  # that of the message that broke it
            raise OSError(28, "No space left on device")
        return real(must, after)

    monkeypatch.setattr(judge, "wrong", breaks)
    file, there = tmp_path / "out.json", tmp_path / "disk"
    there.mkdir()
    assert sessions.main(["replay", "--right", "--json", str(file), "--tmp", str(there)]) == 1
    out = capsys.readouterr().out
    assert "BROKEN OFF by an error" in out and "No space left on device" in out and "$0.0123" in out
    kept = [step for row in json.loads(file.read_text()) for step in row["steps"] if step["verdict"] != "skipped"]
    assert len(kept) == 1 and kept[0]["verdict"] == "right" and not list(there.iterdir())
