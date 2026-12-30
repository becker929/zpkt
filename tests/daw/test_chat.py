"""zpkt.daw.chat: a message becomes edits, and the changed bars are there twice, old and new. No model is asked here."""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import stat
import threading
from collections.abc import Callable, Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import KEY, RATE, OpenRouter, Says, a_song
from zpkt.ableton_live import config
from zpkt.daw import (
    chat,
    chat_checks,
    chat_cli,
    chat_ears,
    chat_words,
    cli,
    edits,
    lacks,
    openrouter,
    orders,
    planlog,
    runs,
    say,
    say_several,
    shadow,
)
from zpkt.daw.model import Project

Row = dict[str, Any]


def lines(*edits: Row) -> str:
    return "\n".join(json.dumps(edit) for edit in edits)


def level(track: str, by: float, *bars: int) -> Row:
    return {"do": "level", "track": track, "by": by, **({"bars": list(bars)} if bars else {})}


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setenv("ZPKT_RIG_CONFIG", str(tmp_path / "rig.toml"))
    monkeypatch.setenv("ZPKT_DAW_CHAT_KEY", str(tmp_path / "key.txt"))
    monkeypatch.setenv("ZPKT_DAW_CHAT", "true")
    monkeypatch.setenv("ZPKT_DAW_KEEP", "off")
    monkeypatch.delenv(chat.SESSION, raising=False)
    (tmp_path / "key.txt").write_text(f"my key: {KEY}\n")
    config.rig.cache_clear()
    return a_song(tmp_path)


@pytest.fixture
def ask(song: Project, tmp_path: Path) -> Iterator[Callable[[Says], tuple[chat.Chat, OpenRouter]]]:
    """A conversation whose model answers with what this says."""
    made, talks = list[OpenRouter](), list[chat.Chat]()

    def one(says: Says) -> tuple[chat.Chat, OpenRouter]:
        made.append(OpenRouter(says))
        talks.append(chat.Chat(lambda: Project.load(song.dir), door=made[-1].door(tmp_path / "key.txt")))
        return talks[-1], made[-1]

    yield one
    for talk in talks:
        talk._get_old()  # else its render speaks in the next test
    for server in made:
        server.close()


Ask = Callable[[Says], tuple[chat.Chat, OpenRouter]]


def quietly(argv: Any, _hears: Any) -> int:
    raise AssertionError(f"nothing should run: {argv}")


# ---- what leaves this machine ------------------------------------------------------------------------------------------


def test_nothing_leaves_while_the_switch_is_off(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("ZPKT_DAW_CHAT")
    config.rig.cache_clear()
    monkeypatch.setattr(openrouter, "Door", lambda *_a, **_k: pytest.fail("a door was made"))
    monkeypatch.setattr(openrouter, "key_in", lambda *_a: pytest.fail("the key was read"))
    was = (song.dir / "project.json").read_bytes()
    for argv in (["hats down 2 dB"], []):
        with pytest.raises(SystemExit) as end:
            cli.main(["chat", "Secret name", *argv])
        assert "is off" in str(end.value.code) and "daw_chat = true" in str(end.value.code)
    with pytest.raises(SystemExit) as end:
        cli.main(["chat", "Secret name", "--show", "hats", "down", "2", "dB"])
    assert not end.value.code and "Nothing was sent" in capsys.readouterr().out
    assert (song.dir / "project.json").read_bytes() == was


def test_only_this_leaves(ask: Ask) -> None:
    """The whole body of a request, spelled out. What is added to it has to be added here, and to the README's list."""
    one, server = ask(lambda _b: lines(level("Hats", -2, 13, 16)))
    one.say("hats down 2 dB in bars 13 to 16")
    one.say("a bit less than that")
    body = server.asked[1]
    assert set(body) == {"model", "stream", "max_tokens", "reasoning", "messages", "provider"}
    assert body["provider"] == {"only": ["particle-ai/us/fast"], "allow_fallbacks": False, "require_parameters": True}
    system, *talk = body["messages"]
    rules, told = (part["text"] for part in system["content"])
    assert rules == chat_words.RULES
    assert told.splitlines() == [
        "SONG: 240 BPM, 24 bars",
        "RETURNS: Reverb. The master is Main.",
        "TRACKS:",
        "Kick (kick): -4 dB, bars 1-24",
        "Hats (hats): -12 dB, in Tops, its level moves, bars 1-8 13-24",
        "Clap (clap): -9 dB, in Tops, bars 9-24",
        "Pad (pad): -15 dB, Reverb -20, bars 1-24",
        "Tops (group of tracks): 0 dB, bars 1-24",
    ]
    assert talk == [
        {"role": "user", "content": "hats down 2 dB in bars 13 to 16"},
        {"role": "assistant", "content": '{"do": "level", "track": "Hats", "by": -2, "bars": [13, 16]}'},
        {"role": "user", "content": "a bit less than that"},
    ]
    sent = json.dumps(server.asked)
    assert not any(word in sent for word in ("Secret name", "private folder", ".wav", str(one.dir), KEY))
    assert server.keys == [f"Bearer {KEY}"] * 2  # the key is in the header, and only there


def test_what_is_shown_is_what_is_sent(ask: Ask) -> None:
    one, server = ask(lambda _b: lines(level("Kick", -1), {"do": "mute", "track": "Clap", "bars": [9, 9]}))
    message = "kick down 1. Hats down 2! Mute the clap in bar 9."
    shown = one.shown(message)
    one.say(message)
    assert len(shown) == 3 and sorted(map(json.dumps, shown)) == sorted(map(json.dumps, server.asked))


def test_the_key_is_told_nowhere(ask: Ask, capsys: pytest.CaptureFixture[str]) -> None:
    one, _server = ask(lambda _b: "!500")  # its error repeats the key
    turn = chat_cli.Talk(one, chat_cli.Player(False)).say("kick down 1 dB")
    told = capsys.readouterr()
    everywhere = "".join(f.read_text() for f in one.book.home.rglob("*.json*"))
    assert "(the key)" in turn.failed and KEY not in json.dumps(asdict(turn)) + told.out + told.err + everywhere
    assert KEY not in repr(one.door) and KEY not in repr(vars(one.rig))


def test_without_a_key_it_says_where_one_belongs(ask: Ask, tmp_path: Path) -> None:
    one, server = ask(lambda _b: "")
    (tmp_path / "key.txt").write_text("nothing here")
    turn = one.say("kick down 1 dB")
    assert "key.txt" in turn.failed and "Nothing was changed" in turn.failed and not server.asked


# ---- a message is one step -----------------------------------------------------------------------------------------------


def test_the_changed_bars_are_there_old_and_new(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines(level("Hats", -6, 13, 16), {"do": "mute", "track": "Kick", "bars": [13, 16]}))
    heard = list[str]()
    turn = one.say("hats down 6 dB and no kick in bars 13 to 16", lambda what, _row: heard.append(what))
    assert turn.ok and heard == ["edits", "playing", "whole"] and turn.bars == [13, 17]
    assert turn.changed == ["Hats 6 dB quieter in bars 13 to 16", "Kick muted in bars 13 to 16"]
    assert Project.load(song.dir).data["edits"] == turn.lines
    (old, rate), (new, _rate) = sf.read(turn.before), sf.read(turn.after)
    assert old.shape == new.shape == (5 * rate, 2) and turn.louder is not None and turn.louder < -2
    whole, _rate = sf.read(turn.song)
    was, _rate = sf.read(turn.song_before)
    at, end = 12 * rate, 17 * rate - rate // 50  # at 240 BPM a bar is a second. The end is faded out
    assert np.allclose(whole[at:end], new[: end - at]) and np.allclose(was[at:end], old[: end - at])  # the same moment
    assert np.abs(old - new).max() > 0.1 and not turn.silent


def test_undo_keeps_the_old_one(ask: Ask, song: Project) -> None:
    answers = iter([lines(level("Kick", -2)), lines({"do": "eq", "track": "Pad", "band": "hp", "hz": 200}), "Fine."])
    one, _server = ask(lambda _b: next(answers))
    file = song.dir / "project.json"
    states = [file.read_bytes()]
    for message in ("kick down 2", "thin the pad"):
        assert one.say(message).edits
        states.append(file.read_bytes())
    one.say("is it good?")
    back = one.undo()  # of the EQ, which no edit can take away. The question changed nothing
    assert file.read_bytes() == states[1] and back.message == "thin the pad" and Path(back.after).is_file()
    one.undo()
    assert file.read_bytes() == states[0]
    with pytest.raises(say.ProjectError, match="nothing to take back"):
        one.undo()


def test_undo_leaves_what_something_else_changed(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines(level("Kick", -2)))
    one.say("kick down 2")
    chat.here(["set", str(song.dir), "Clap.volume=-20dB"], lambda _line: None)
    one.undo()
    now = Project.load(song.dir)
    assert now.data["edits"] == ["Clap.volume=-20dB"] and now.track("Kick")["volume"] == song.track("Kick")["volume"]
    one.say("kick down 2")
    now = Project.load(song.dir)
    now.data["edits"] = ["Pad.volume=-3dB"]  # begun anew by something else
    now.save()
    with pytest.raises(say.ProjectError, match="changed in another way"):
        one.undo()
    assert Project.load(song.dir).data == now.data


def test_the_song_is_saved_and_opened_between_messages(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines(level("Kick", -2)))
    file = song.dir / "project.json"
    before = file.read_bytes()
    one.save("before")
    one.say("kick down 2")
    after = file.read_bytes()
    done = one.open(1)
    assert file.read_bytes() == before and done["saved"]["n"] == 2
    assert [(row["name"], row["now"]) for row in one.saved()] == [("before", True), ("before opening 1", False)]
    with pytest.raises(say.ProjectError, match="changed in another way"):
        one.undo()  # the version doesn't have that message
    one.open("2")
    assert file.read_bytes() == after
    one.undo()  # and this one has it
    assert file.read_bytes() == before


def test_a_typed_conversation_saves_and_opens(ask: Ask, song: Project, capsys: Any, monkeypatch: Any) -> None:
    one, server = ask(lambda _b: lines(level("Kick", -2)))
    typed = iter(["saved", "save as one", "save", "kick down 2", "open 1", "saved", "open 7", "open the hats", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(typed))
    assert chat_cli.converse(one, chat_cli.Talk(one, chat_cli.Player(False))) == 0
    said = capsys.readouterr()
    for words in ("nothing is saved yet", 'saved as 1 "one"', 'it is saved already, as 1 "one"', 'the song is 1 "one" now',
                  'what was there is 2 "before opening 1"', '  1 "one", the song now'):  # fmt: skip
        assert words in said.out
    assert "there is no version 7" in said.err
    assert [m["content"] for m in server.asked[-1]["messages"] if m["role"] == "user"][-1] == "open the hats"


def test_an_undone_message_is_no_part_of_the_conversation(ask: Ask) -> None:
    one, server = ask(lambda _b: lines(level("Kick", -2)))
    one.say("first")
    one.say("second")
    one.undo()
    one.say("third")
    assert [m["content"] for m in server.asked[-1]["messages"] if m["role"] == "user"] == ["first", "third"]
    one.new()
    one.say("fourth")
    assert [m["content"] for m in server.asked[-1]["messages"] if m["role"] == "user"] == ["fourth"]


def test_a_question_changes_nothing(ask: Ask, song: Project) -> None:
    was = (song.dir / "project.json").read_bytes()
    one, _server = ask(lambda _b: "The kick is at -4 dB.")
    one.run = quietly if one._ready else one.run
    turn = one.say("how loud is the kick?")
    assert turn.ok and turn.said == "The kick is at -4 dB." and not turn.edits
    assert (song.dir / "project.json").read_bytes() == was


def test_a_song_that_is_like_that_already_says_so(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines({"do": "unmute", "track": "Kick"}))
    turn = one.say("bring the kick back")
    assert turn.ok and "already" in turn.said and not Project.load(song.dir).data.get("edits")


# ---- what goes wrong --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", ["!429", "!503", "!404", "!cut", "!length", "!error", "!slow"])
def test_the_next_host_is_asked_and_half_an_answer_is_none(
    ask: Ask, song: Project, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    quick = openrouter.Mind(openrouter.QUICK.name, "deepseek/x", ("one", "two"), 0.3, 5.0)
    monkeypatch.setattr(openrouter, "QUICK", quick)
    one, server = ask(lambda body: fault if body["provider"]["only"] == ["one"] else lines(level("Hats", -2)))
    turn = one.say("hats down 2 dB")
    assert turn.lines == ["Hats.volume=-14dB"] and turn.host == "two"
    assert [row["host"] for row in turn.asked_before] == ["one"] and len(server.asked) == 2
    assert Project.load(song.dir).data["edits"] == turn.lines


def test_the_stronger_model_answers_when_no_quick_host_does(ask: Ask) -> None:
    one, server = ask(lambda b: lines(level("Hats", -2)) if "claude" in b["model"] else "!429")
    turn = one.say("hats down 2 dB")
    assert turn.edits and turn.model == "Claude Sonnet 5.6" and len(server.asked) == 4
    assert server.asked[-1]["messages"][0]["content"][-1]["cache_control"]


def test_when_nobody_answers_nothing_is_changed(ask: Ask, song: Project) -> None:
    was = (song.dir / "project.json").read_bytes()
    one, _server = ask(lambda _b: "!cut")
    turn = one.say("hats down 2 dB")
    assert not turn.ok and "nobody answered" in turn.failed and "Nothing was changed" in turn.failed
    assert len(turn.asked_before) == 6 and (song.dir / "project.json").read_bytes() == was
    assert one.book.conversation() == []


@pytest.mark.parametrize(("status", "says"), [("!401", "does not take this key"), ("!402", "no money left")])
def test_a_key_that_is_no_good_is_said_at_once(ask: Ask, status: str, says: str) -> None:
    one, server = ask(lambda _b: status)
    assert says in one.say("hats down 2 dB").failed and len(server.asked) == 1


def test_one_part_without_an_answer_changes_nothing(ask: Ask, song: Project) -> None:
    def says(body: Row) -> str:
        return "!400" if "YOUR PART: Mute" in body["messages"][-1]["content"] else lines(level("Kick", -1))

    one, _server = ask(says)
    turn = one.say("Kick down 1 dB. Mute the clap in bar 9. Pad down 1 dB.")
    assert not turn.ok and not turn.edits and not Project.load(song.dir).data.get("edits")


def test_parts_are_put_together_in_the_order_of_the_message(ask: Ask) -> None:
    def says(body: Row) -> str:
        part = body["messages"][-1]["content"].partition("YOUR PART: ")[2]
        return lines(level(part.split()[0], -1))

    one, server = ask(says)
    turn = one.say("Kick down 1 dB. Clap down 1 dB. Pad down 1 dB.")
    assert [edit["track"] for edit in turn.edits] == ["Kick", "Clap", "Pad"] and len(server.asked) == 3


def test_what_cannot_be_made_goes_to_the_stronger_one_once(ask: Ask) -> None:
    def says(body: Row) -> str:
        if "claude" in body["model"]:
            return lines(level("Clap", -3))
        return lines(level("Hats", -2)) + '\n{"do":"level","track":"Clap","by"'

    one, server = ask(says)
    turn = one.say("hats down 2, clap down 3")
    assert turn.lines == ["Hats.volume=-14dB", "Clap.volume=-12dB"] and not turn.left_out
    assert turn.model == "DeepSeek V4.1 Flash, Claude Sonnet 5.6" and len(server.asked) == 2
    assert "could not be made" in server.asked[1]["messages"][-1]["content"]


def test_what_still_cannot_be_made_is_told(ask: Ask, capsys: pytest.CaptureFixture[str]) -> None:
    one, _server = ask(lambda _b: lines(level("Hats", -2), {"do": "tempo", "to": 130}) + '\n{"do":"level","tra')
    turn = chat_cli.Talk(one, chat_cli.Player(False)).say("hats down 2, and faster")
    out = capsys.readouterr().out
    assert turn.changed[0].startswith("Hats 2 dB quieter") and out.count("NOT done:") == 2
    assert "there is no edit 'tempo'" in out and "could not be read" in out


def test_an_edit_that_set_refuses_changes_nothing(ask: Ask, song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    one, _server = ask(lambda _b: lines(level("Hats", -2)))
    real = one.run
    monkeypatch.setattr(one, "run", lambda argv, hears: 1 if argv[0] == "set" else real(argv, hears))
    was = (song.dir / "project.json").read_bytes()
    turn = one.say("hats down 2")
    assert not turn.ok and not turn.edits and not turn.lines and "did not make the edits" in turn.failed
    assert (song.dir / "project.json").read_bytes() == was


def test_an_edit_that_cannot_be_heard_is_made_and_says_so(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines(level("Hats", -2)))
    song.data["tracks"][3]["clips"][0]["file"] = "/nowhere.wav"
    song.save()
    turn = one.say("hats down 2")
    assert turn.ok and turn.lines and turn.no_sound and not turn.after
    assert Project.load(song.dir).data["edits"] == turn.lines


def test_it_stops_at_what_it_may_spend_in_a_day(ask: Ask) -> None:
    one, server = ask(lambda _b: "Yes.")
    one.say("is it good?")
    assert one.spent.today() == pytest.approx(0.001)
    one.spent.add(5.0)
    turn = one.say("is it good?")
    assert "may spend $2" in turn.failed and len(server.asked) == 1


def test_careful_goes_straight_to_the_stronger_one(ask: Ask) -> None:
    one, server = ask(lambda _b: "Yes.")
    assert one.say("careful: Is it good? Say so. Or not.").model == "Claude Sonnet 5.6"
    assert [b["messages"][-1]["content"] for b in server.asked] == ["Is it good? Say so. Or not."]


# ---- shadow mode, the command line, and another program ------------------------------------------------------------------------


def test_shadow_mode_gets_the_persons_own_words(ask: Ask, song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "true")
    config.rig.cache_clear()
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: lambda *_: lines({"edits": [level("Hats", -3)]}))
    one, _server = ask(lambda _b: lines(level("Hats", -3)))
    monkeypatch.setenv(chat.SESSION, one.book.id)
    heard = list[str]()
    turn = one.say("lower the hats by 3 dB", lambda what, _row: heard.append(what))
    assert turn.lines == ["Hats.volume=-15dB"] and heard[-1] == "options"
    assert "the edit model's options (not applied)" in turn.options and "the same as yours" in turn.options
    (row,) = [json.loads(line) for line in (runs.home() / "shadow.jsonl").read_text().splitlines()]
    assert row["prompts"] == ["lower the hats by 3 dB"] and row["did"] == [turn.lines]
    message = next(e for e in planlog.events() if e["e"] == "message")
    assert message["words"] == "lower the hats by 3 dB" and message["source"] == "zpkt daw chat"


def test_nobody_waits_for_the_small_model(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "true")
    config.rig.cache_clear()
    monkeypatch.setattr(shadow, "WAIT_S", 20.0)
    held = threading.Event()
    monkeypatch.setattr(say, "the_rigs", lambda *_a, **_k: lambda *_: str(held.wait(20)))
    one, _server = ask(lambda _b: lines(level("Hats", -3)))
    turn = one.say("lower the hats by 3 dB", lambda what, _row: held.set() if what == "whole" else None)
    assert held.is_set() and turn.after and turn.options


def test_the_command_line(
    ask: Ask, song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter([lines(level("Hats", -2, 13, 16)), "It is at -4 dB."])
    one, _server = ask(lambda _b: next(answers))
    monkeypatch.setattr(chat, "Chat", lambda _load: one)

    def run(*argv: str) -> tuple[Any, str]:
        with pytest.raises(SystemExit) as end:
            cli.main(["chat", "Secret name", *argv])
        return end.value.code, capsys.readouterr().out

    code, out = run("--quiet", "hats", "down", "2", "in", "bars", "13", "to", "16")
    assert not code and "Hats 2 dB quieter in bars 13 to 16" in out and "--undo" in out and "bars 13 to 17, old:" in out
    code, out = run("--json", "how loud is the kick?")
    assert not code and json.loads(out)["said"] == "It is at -4 dB."
    typed = iter(["help", "a", "undo", "undo", "quit"])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(typed))
    code, out = run()
    assert not code and "is taken back" in out and not Project.load(song.dir).data.get("edits")
    assert stat.S_IMODE(one.book.file.stat().st_mode) == 0o600 and stat.S_IMODE(one.book.home.stat().st_mode) == 0o700
    assert chat.SESSION not in os.environ  # else the next command here would take its edit for one of the chat's


def test_another_program_makes_the_edits(ask: Ask, song: Project, tmp_path: Path) -> None:
    import sys

    program = tmp_path / "zpkt-other"
    program.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/asked\nexec {sys.executable} -m zpkt.cli "$@"\n')
    program.chmod(0o755)
    one, _server = ask(lambda _b: lines(level("Hats", -2, 13, 16)))
    one.run = chat.another(str(program))
    turn = one.say("hats down 2 in bars 13 to 16")
    assert turn.ok and turn.before and turn.after and Project.load(song.dir).data["edits"] == turn.lines
    assert [line.split()[:2] for line in (tmp_path / "asked").read_text().splitlines()] == [
        ["daw", "render"], ["daw", "set"], ["daw", "render"],
    ]  # fmt: skip
    one.run = chat.another(str(tmp_path / "no-such-zpkt"))
    turn = one.say("hats down 2 in bars 13 to 16")
    assert "does not start" in turn.failed and not turn.edits


def test_zpkt_in_rust_makes_them_where_it_is_the_one_in_use(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Two programs would close each other's plug-ins."""
    rig, program = config.rig(), tmp_path / "zpkt"
    monkeypatch.setenv("ZPKT_PROGRAM", str(program))
    monkeypatch.delenv("ZPKT_DAW_RUST", raising=False)
    assert chat.program_of(rig) == ""  # nobody has built it
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    assert chat.program_of(rig) == str(program)
    assert chat.program_of(dataclasses.replace(rig, daw_chat_program="mine")) == "mine"
    monkeypatch.setenv("ZPKT_DAW_RUST", "off")
    assert chat.program_of(rig) == ""


# ---- several versions of a vague message ---------------------------------------------------------------------------------


def three(body: Row) -> str:
    way = body["messages"][-1]["content"].partition("YOUR WAY: ")[2]
    if "levels, the plainest" in way:
        return lines(level("Kick", 2, 13, 16), level("Pad", 1))
    return lines({"do": "mute", "track": "Pad", "bars": [13, 13]}) if "what plays when" in way else "I can't do that."


def test_a_vague_message_gets_versions_and_the_song_stays(ask: Ask, song: Project) -> None:
    one, server = ask(three)
    heard = list[tuple[str, Row]]()
    before = (song.dir / "project.json").read_bytes()
    turn = one.say("make the drop bigger", lambda what, row: heard.append((what, row)))
    assert len(server.asked) == 3 and [what for what, _row in heard] == ["versions", "version", "version", "whole"]
    assert (song.dir / "project.json").read_bytes() == before and turn.ok and not turn.edits and not turn.after
    assert [v["name"] for v in turn.versions] == ["A", "B"]  # the one without an edit is none
    assert turn.doubts == [] and [len(v["doubts"]) for v in turn.versions] == [2, 1]  # nobody said where the drop is
    sounds = [sf.read(file)[0] for file in (turn.before, *(v["after"] for v in turn.versions))]
    assert len({sound.shape for sound in sounds}) == 1 and all(np.abs(sounds[0] - s).max() > 0.01 for s in sounds[1:])
    assert not heard[0][1]["before"] and heard[1][1]["before"]  # what is said early is no more than what is there

    kept = one.keep(turn.id, "b")
    assert kept.kept == "B" and kept.changed == ["Pad muted in bar 13"] and kept.bars == turn.bars
    assert (kept.before, kept.after) == (turn.before, turn.versions[1]["after"])  # all versions keep the same bars
    assert Project.load(song.dir).data["edits"] == kept.lines == turn.versions[1]["lines"]
    whole, rate = sf.read(kept.song)
    at = (kept.bars[0] - 1) * rate
    np.testing.assert_allclose(sounds[2][:-1000], whole[at : at + len(sounds[2]) - 1000], atol=1e-4)
    with pytest.raises(chat.ProjectError, match="no version D, only now, A, B"):
        one.keep(turn.id, "D")
    assert [t["kept"] for t in one.history()] == ["B"]
    one.undo()
    assert (song.dir / "project.json").read_bytes() == before and one.history() == []


def test_any_version_as_often_as_the_person_likes(ask: Ask, song: Project) -> None:
    one, server = ask(lambda b: three(b) if "YOUR WAY" in b["messages"][-1]["content"] else lines(level("Hats", -2)))
    file, done = song.dir / "project.json", list[str]()
    run = one.run
    one.run = lambda argv, hears: done.append(argv[0]) or run(argv, hears)  # type: ignore[func-returns-value]
    turn = one.say("make it bigger")
    seen = {"now": file.read_bytes()}
    for name in ("A", "B"):
        assert one.keep(turn.id, name).kept == name
        seen[name] = file.read_bytes()
    assert len(set(seen.values())) == 3
    done.clear()
    for name in ("A", "now", "B", "B", "now", "A"):
        got = one.keep(turn.id, name)
        assert file.read_bytes() == seen[name] and got.kept == name and Path(got.song).is_file()
        assert got.after == next((v["after"] for v in turn.versions if v["name"] == name), "")
    assert not done  # what was made once needs no command, so shadow mode hears of it once

    clear = one.say("hats down 2 dB")
    told = server.asked[-1]["messages"][2]["content"]
    assert "The person took A, and it is made." in told
    after = file.read_bytes()
    assert clear.kept == "after" and Path(clear.song_before).is_file() and clear.song_before != clear.song
    with pytest.raises(chat.ProjectError, match="a later message changed the song"):
        one.keep(turn.id, "B")
    assert one.keep(clear.id, "before").song == clear.song_before and file.read_bytes() == seen["A"]
    assert "The person took this back" in one.question("and now?")[2][0][3][1]
    one.keep(clear.id, "after")
    assert file.read_bytes() == after
    one.keep(clear.id, "before")
    one.undo()  # the step before it: the other one is not in the song
    assert file.read_bytes() == seen["now"]


def test_the_next_message_knows_the_versions(ask: Ask) -> None:
    one, server = ask(lambda b: three(b) if "YOUR WAY" in b["messages"][-1]["content"] else lines(level("Kick", 1)))
    one.say("make it bigger")
    turn = one.say("like A, but only the kick and only 1 dB")
    assert turn.lines == ["Kick.volume=-3dB"]
    told = server.asked[3]["messages"][2]["content"]
    assert "None of them is made" in told and "Version B:" in told


def test_versions_that_all_fail_change_nothing(ask: Ask, song: Project) -> None:
    one, _server = ask(lambda _b: lines(level("Snare", 2)))
    turn = one.say("make it punchier", versions=2)
    assert turn.failed.startswith("Nothing was changed: this song has no track 'Snare'") and not turn.versions
    one, _server = ask(lambda _b: "Which bars is the drop?")
    turn = one.say("make the drop bigger")
    assert turn.ok and turn.said == "Which bars is the drop?" and not turn.versions


def test_versions_go_through_shadow_mode(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "true")
    config.rig.cache_clear()
    done = list[list[str]]()
    one, _server = ask(three)
    one.run = lambda argv, hears: done.append(list(argv)) or 0  # type: ignore[func-returns-value]
    turn = one.say("make it bigger")
    assert all(v["no_sound"] == "the render said nothing" for v in turn.versions) and turn.ok
    assert all("--prompt=make it bigger" in argv for argv in done if any(a.startswith("--variant") for a in argv))
    assert sum(any(a.startswith("--variant") for a in argv) for argv in done) == 2


def test_versions_on_the_command_line(ask: Ask, capsys: pytest.CaptureFixture[str]) -> None:
    one, _server = ask(three)
    talk = chat_cli.Talk(one, chat_cli.Player(False))
    talk.say("versions: hats up 1 dB in bars 13 to 16")
    out = capsys.readouterr().out
    assert "2 versions, none of them made yet. Bars 13 to 15 of each." in out and "\nB: Pad muted in bar 13" in out
    talk.ab("b")
    talk.ab("c")
    out = capsys.readouterr().out
    assert "-B.wav" in out and "there is no c here" in out
    assert talk.keep("a").kept == "A"
    assert talk.keep("now").kept == "now"
    assert "the song is as it was before that message" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("message", "is_vague"),
    [
        ("make the drop bigger", True), ("can you make the kick punchier?", True), ("darker intro", True), ("thin the pad", False),
        ("the kick 2 dB down, it is too big", False), ("mute the pad, the drop feels empty", False), ("less hats", False),
        ("why does the kick feel thin?", False), ("kick and clap tighter", False), ("a bit more", False),
    ],
)  # fmt: skip
def test_what_is_vague(song: Project, message: str, is_vague: bool) -> None:
    assert chat_checks.vague(chat_checks.song_of(chat_words.state(song)), message) is is_vague


# ---- where the message doesn't say so ------------------------------------------------------------------------------------


def said(message: str, bars: Any = None, **edit: Any) -> Row:
    return {"message": message, "edits": [{**edit, "bars": bars}] if edit else []}


@pytest.mark.parametrize(
    ("message", "edit", "before", "why"),
    [
        ("hats down 2 dB in bars 13 to 16", level("Hats", -2, 13, 16), [], ""),
        ("hats down 2 dB in bars 13 to 16", level("Hats", -2), [], "you named a place, and this changes the whole song"),
        ("hats down 2 dB in the drop", level("Hats", -2), [], "you named a place, and this changes the whole song"),
        ("thin the pad in the second verse", {"do": "eq", "track": "Pad", "band": "hp", "hz": 200}, [], "this changes the whole song"),
        ("thin the pad in bars 13 to 16", {"do": "eq", "track": "Pad", "band": "hp", "hz": 200, "bars": [13, 16]}, [], ""),
        ("hats down 2 dB in bars 13 to 16", level("Hats", -2, 17, 20), [], "you didn't say bars 17 to 20"),
        ("hats down 2 dB in the drop", level("Hats", -2, 13, 24), [said("the drop is bars 13 to 24")], ""),
        ("hats down 2 dB", level("Hats", -4), [], "the message doesn't say 4 for the level of Hats"),
        ("hats down 2 dB", level("Hats", 2), [], "2 more or less?"),
        ("hats down 2 dB", level("Kick", -2), [], "the message doesn't name Kick"),
        ("tops down 2 dB", level("Tops", -2), [], ""),
        ("a bit less than that", level("Hats", -1, 13, 16), [said("hats", [13, 16], do="level", track="Hats", by=-2)], ""),
        ("a bit less than that", level("Hats", -1), [said("hats", [13, 16], do="level", track="Hats", by=-2)], "the last one was for bars 13 to 16"),
        ("no, 3 dB down", level("Hats", -1), [said("hats", do="level", track="Hats", by=-2)], ""),
        ("make it warmer", level("Pad", 1), [], ""),
        ("make it warmer", level("Pad", 1, 9, 12), [], ""),
        ("make the drop warmer", level("Pad", 1, 9, 12), [], "you didn't say bars 9 to 12"),
        ("drop the hats 2 dB", level("Hats", -2), [], ""),
        ("pad 30% left", {"do": "pan", "track": "Pad", "side": "right", "far": 30, "unit": "%"}, [], "doesn't say right"),
    ],
)  # fmt: skip
def test_what_the_message_does_not_say_is_doubted(song: Project, message: str, edit: Row, before: list[Row], why: str) -> None:  # fmt: skip
    found = chat_checks.doubts(chat_checks.song_of(chat_words.state(song)), message, [(edit, edit)], before)
    assert [why in told for _edit, told in found] == ([True] if why else [])


@pytest.mark.parametrize(
    ("message", "edit", "why"),
    [
        ("three ideas for the pad", level("Pad", 1, 9, 12), ""),
        ("three ideas for the pad", level("Kick", -1), ""),
        ("three ideas for the pad in bars 13 to 16", level("Pad", 1, 9, 12), "you didn't say bars 9 to 12"),
        ("three ideas for the pad in bars 13 to 16", level("Pad", 1), "you named a place"),
    ],
)
def test_zpkt_chose_the_bars_and_tracks_of_one_of_several_versions(
    song: Project, message: str, edit: Row, why: str
) -> None:
    its = chat_checks.song_of(chat_words.state(song))
    assert chat_checks.doubts(its, message, [(edit, edit)])  # when it is just made, it is said
    found = chat_checks.doubts(its, message, [(edit, edit)], one_of=True)
    assert [why in told for _edit, told in found] == ([True] if why else [])


def test_the_checks_leave_right_edits_alone_and_find_a_lost_place() -> None:
    """75 messages with the edits that they mean (scripts/data/several_asks.json)."""
    held = json.loads((Path(__file__).parents[2] / "scripts/data/several_asks.json").read_text())
    lost = found = 0
    for ask in held["asks"]:
        song = held["songs"][ask["song"]]
        names = [t["name"] for t in song["tracks"] if t["kind"] != "return"], [t["name"] for t in song["tracks"] if t["kind"] == "return"]  # fmt: skip
        sections = {name: (first, last) for name, (first, last) in song["sections"].items()}
        its = say_several.Song([*names[0], "Main"], names[1], song["bars"], sections)
        want = [edit for edit in ask["want"] if edit["do"] not in ("knob", "ask", "cannot", "tempo")]
        assert chat_checks.doubts(its, ask["say"], [(edit, edit) for edit in want]) == []
        for n, edit in enumerate(want):
            if edit.get("bars") and edit["do"] in ("level", "send", "send_off", "pan", "mute", "unmute"):
                whole = {k: v for k, v in edit.items() if k != "bars"}
                pairs = [(whole, whole) if i == n else (one, one) for i, one in enumerate(want)]
                lost += 1
                found += any(one is whole for one, _why in chat_checks.doubts(its, ask["say"], pairs))
    assert lost > 100 and found / lost > 0.85


def test_a_doubtful_edit_is_made_and_said(ask: Ask, song: Project, capsys: pytest.CaptureFixture[str]) -> None:
    one, _server = ask(lambda _b: lines({"do": "level", "tracks": {"role": ["hats", "clap"]}, "by": -2}))
    turn = chat_cli.Talk(one, chat_cli.Player(False)).say("hats and claps down 2 dB in bars 13 to 16")
    assert len(turn.edits) == 2 and Project.load(song.dir).data["edits"] == turn.lines and turn.before and turn.after
    assert len(turn.doubts) == 1  # a rule is doubted once
    assert (
        "LOOK AT THIS: Hats 2 dB quieter\n  you named a place, and this changes the whole song"
        in capsys.readouterr().out
    )


# ---- what nobody hears, and what is not done ---------------------------------------------------------------------------------


def test_what_this_song_does_not_have_needs_no_second_model(ask: Ask) -> None:
    vocal = {"do": "mute", "tracks": {"role": "vocal"}, "bars": [13, 16]}
    one, server = ask(lambda _b: lines(vocal, level("Snare", -3), level("kick", 1, 13, 16)))
    turn = one.say("mute all vocals in bars 13 to 16, snare down 3, and the kick up 1 dB there")
    assert len(server.asked) == 1 and [edit["track"] for edit in turn.edits] == ["Kick"]
    assert [row["why"] for row in turn.left_out] == ["no track is called like vocal", "this song has no track 'Snare'"]


def test_a_part_that_the_model_forgets_is_named(ask: Ask, capsys: pytest.CaptureFixture[str]) -> None:
    kick = lines(level("Kick", 1))
    says = iter([kick, f"{kick}\nThere are no vocals to mute.", lines(level("Pad", 1))])
    one, _server = ask(lambda _b: next(says))
    turn = chat_cli.Talk(one, chat_cli.Player(False)).say("mute all vocals, and the kick up 1 dB")
    assert turn.edits and "NOT done: vocals, this song has no such track" in capsys.readouterr().out
    turn = one.say("mute all vocals, and the kick up 1 dB")
    assert turn.edits and turn.said == "There are no vocals to mute." and not turn.left_out
    assert not one.say("the pad up 1 dB in the break").left_out


def test_the_model_is_told_what_is_heard(ask: Ask, song: Project) -> None:
    now = edits.apply(song, ["Tops.on=false", "Pad.on@ 0:off 48:on"])
    assert chat_words.told(chat_words.state(now)).splitlines()[3:] == [
        "Kick (kick): -4 dB, bars 1-24",
        "Hats (hats): -12 dB, in Tops, NOT HEARD (Tops is muted), bars 1-8 13-24",
        "Clap (clap): -9 dB, in Tops, NOT HEARD (Tops is muted), bars 9-24",
        "Pad (pad): -15 dB, Reverb -20, muted in some bars, bars 13-24",
        "Tops (group of tracks): 0 dB, NOT HEARD (it is muted)",
    ]
    one, server = ask(lambda _b: "Fine.")
    one.say("what is in bars 9 to 12?")
    assert server.asked[0]["messages"][-1]["content"].endswith("\n(Heard in bars 9 to 12: Kick, Clap, Pad.)")


@pytest.mark.parametrize(
    ("before", "why"),
    [
        (["Hats.on=false"], "it is muted"), (["Tops.on=false"], "Tops is muted"), (["Hats.volume=-70dB"], "it is all the way down"),
        (["Tops.volume=-90dB"], "Tops is all the way down"), (["Hats: cut 0 96"], "nothing plays on it"),
        (["Hats.on@ 0:off 80:on"], ""), ([], ""),
    ],
)  # fmt: skip
def test_why_a_track_is_not_heard(song: Project, before: list[str], why: str) -> None:
    row = chat_words.state(edits.apply(song, before))["tracks"][1]
    assert (row["name"], row["hush"]) == ("Hats", why) and bool(row["heard"]) is not bool(why)


def test_a_bus_is_heard_where_its_members_are(song: Project) -> None:
    now = edits.apply(song, ["Clap.on=false", "Pad.on=false"])
    assert {t["name"]: t["heard"] for t in chat_words.state(now)["tracks"]} == {
        "Kick": [[1, 24]], "Hats": [[1, 8], [13, 24]], "Clap": [], "Pad": [], "Tops": [[1, 8], [13, 24]], "Reverb": [],
        "Main": [[1, 24]],
    }  # fmt: skip


def test_an_edit_that_nobody_hears_says_so(ask: Ask, song: Project, capsys: pytest.CaptureFixture[str]) -> None:
    """On December 29, 2026, the first try on a real song edited silent bars and a muted bus, without a word."""
    edits.change(song, "Hats.on=false")
    song.save()
    says = iter([lines(level("Hats", -2, 13, 16)), lines(level("Hats", -2, 13, 16), level("Kick", -2, 13, 16))])
    one, _server = ask(lambda _b: next(says))
    turn = chat_cli.Talk(one, chat_cli.Player(False)).say("hats down 2 dB in bars 13 to 16")
    assert turn.ok and Project.load(song.dir).data["edits"][-1] == turn.lines[0] and turn.before and turn.after
    assert turn.silent == "Bars 13 to 17 sound the same as before. Hats: it is muted."
    assert f"NOT HEARD: {turn.silent}" in capsys.readouterr().out
    turn = one.say("hats and kick down 2 dB in bars 13 to 16")
    assert turn.silent == "Hats: it is muted."  # the kick is heard


def test_silent_bars_are_called_silent(ask: Ask, song: Project) -> None:
    for name in ("Kick", "Hats", "Clap", "Pad"):
        edits.change(song, f"{name}: cut 48 64")
    song.save()
    one, _server = ask(lambda _b: lines(level("Kick", -2, 13, 14)))
    turn = one.say("kick down 2 dB in bars 13 to 14")
    assert turn.silent == "Bars 13 to 15 are silent, before and after. Kick: nothing plays on it in bars 13 to 14."


def test_no_version_that_nobody_hears(ask: Ask, song: Project) -> None:
    edits.change(song, "Tops.on=false")
    song.save()

    def says(body: Row) -> str:
        way = body["messages"][-1]["content"].partition("YOUR WAY: ")[2]
        return lines(level("Hats" if "plainest" in way else "Kick" if "what plays when" in way else "Clap", 2, 13, 16))

    one, _server = ask(says)
    turn = one.say("make bars 13 to 16 bigger")
    assert [(v["name"], v["changed"]) for v in turn.versions] == [("A", ["Kick 2 dB louder in bars 13 to 16"])]
    one, _server = ask(lambda _b: lines(level("Hats", 2, 13, 16)))
    turn = one.say("make bars 13 to 16 bigger")
    assert not turn.versions and turn.ok and "Nobody could hear" in turn.said and "Hats: Tops is muted" in turn.said


def test_what_needs_live_is_said_in_a_line() -> None:
    long = ("the edited place does not come before the song: Fill has a stage that only Live can make\n"
            "zpkt daw cannot play 1 track of this song yet, so nothing was rendered.\n  Fill: a stretched audio clip, Auto Filter\n"
            "Give each device a stand-in in the project's substitutes.json, or switch it off with `zpkt daw set`.")  # fmt: skip
    assert chat_ears.short(long) == "zpkt daw can't play this yet. Fill: a stretched audio clip, Auto Filter"
    assert chat_ears.short("one\n  the disk is full  \n") == "the disk is full"


def big_song(song: Project) -> dict[str, list[str]]:
    """As on December 29, 2026, when "Please unmute all tracks" gave no sound, and three long lists: a song with most of its tracks
    muted, and among them a click, monitor tracks, empty ones, and some that only Live can play."""
    kinds = {
        "music": [f"Synth {n}" for n in range(1, 7)], "lives": [f"Rack {n}" for n in range(1, 6)], "empty": ["Crash src", "Old bus", "Spare"],
        "helpers": ["Click", "mon A", "mon B"],
    }  # fmt: skip
    pad = song.track("Pad")
    for kind, names in kinds.items():
        for name in names:
            track = {**copy.deepcopy(pad), "id": 100 + len(song.tracks), "name": name, "on": False, "volume": 0.05}
            track["clips"] = [] if kind == "empty" else track["clips"]
            if kind == "lives":
                track["devices"] = [{"index": 0, "kind": "live", "tag": "DrumGroupDevice", "name": "Rack", "on": True, "automated": False, "xml": ""}]  # fmt: skip
            song.data["tracks"].insert(-2, track)
    song.save()
    return kinds


def test_unmute_all_tracks_is_heard_and_told_in_short_lines(
    ask: Ask, song: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    kinds, every = big_song(song), '{"do":"unmute","tracks":{"not_role":[]}}'
    says = iter([every, lines(level("Kick", -6)), lines(level("Rack 5", -2)), '{"do":"mute","tracks":{"not_role":[]}}'])
    one, _server = ask(lambda _b: next(says))
    turn = chat_cli.Talk(one, chat_cli.Player(False)).say("Please unmute all tracks")
    now = {t["name"]: t["on"] for t in Project.load(song.dir).tracks}
    assert all(now[name] for name in kinds["music"] + kinds["lives"])
    assert not any(now[name] for name in kinds["empty"] + kinds["helpers"])
    assert turn.said == "I left Click, mon A and mon B as they were, and 3 empty tracks."
    assert not turn.no_sound and turn.before and turn.after and turn.song and not turn.silent  # and the sound is there
    was, is_ = (sf.read(file)[0] for file in (turn.before, turn.after))
    assert was.shape == is_.shape and np.abs(was - is_).max() > 0.01
    assert turn.missing == [f"Rack {n}: Drum Rack" for n in range(1, 6)]
    assert turn.short["missing"] == "5 tracks can't be played yet: Rack 1, Rack 2, Rack 3 and 2 more"
    assert turn.short["changed"] == "11 tracks on again" and "Kick" not in turn.changed[0]  # that one was on
    assert "Synth 6" in turn.changed[0]
    out = capsys.readouterr().out
    assert f"\n{turn.short['missing']}\n" in out and "nothing plays on it" not in out and "11 tracks on again" in out  # fmt: skip

    turn = one.say("kick down 6 dB")  # what is still missing is only counted
    assert turn.after and turn.short == {"missing": "Still left out: 5 tracks can't be played yet"} and turn.missing
    turn = one.say("rack 5 down 2 dB")
    assert turn.silent.endswith("sound the same as before.") and turn.short["missing"].startswith("5 tracks can't be played yet: Rack 5")  # fmt: skip


@pytest.mark.parametrize(
    ("message", "do", "stay"),
    [
        ("unmute all tracks", "unmute", ["Click", "mon A", "Spare"]), ("unmute everything", "unmute", ["Click", "mon A", "Spare"]),
        ("unmute all tracks, the click too", "unmute", ["Spare"]), ("unmute all tracks and Spare", "unmute", ["Click", "mon A"]),
        ("unmute all tracks, also the empty ones", "unmute", ["Click", "mon A"]),
        ("mute every track", "mute", ["mon A", "Spare"]),  # the click is heard, so it goes quiet with the others
        ("unmute the click and mon A", "unmute", []), ("all hats down 2 dB", "level", []),
    ],
)  # fmt: skip
def test_all_tracks_are_those_of_the_music(song: Project, message: str, do: str, stay: list[str]) -> None:
    big_song(song)
    song.track("Click")["on"] = True
    state = chat_words.state(song)
    edits_ = [{"do": do, "track": name} for name in ("Kick", "Click", "mon A", "Spare", "Synth 1")]
    helpers, empty = chat_checks.left_alone(state, message, edits_)
    assert [*helpers, *empty] == stay


def test_a_bus_is_empty_when_nothing_could_play_into_it(song: Project) -> None:
    now = edits.apply(song, ["Hats.on=false", "Clap.on=false", "Tops.on=false", "Pad: cut 0 96"])
    empty = {t["name"]: t["empty"] for t in chat_words.state(now)["tracks"]}
    assert empty == {"Kick": False, "Hats": False, "Clap": False, "Pad": True, "Tops": False, "Reverb": True, "Main": False}  # fmt: skip


def test_a_version_of_tracks_that_cannot_be_played_says_so(ask: Ask, song: Project) -> None:
    big_song(song)
    ways = iter([lines(level("Kick", 2)), '{"do":"unmute","track":"Rack 1"}', '{"do":"unmute","track":"Synth 1"}'])
    lock = threading.Lock()

    def says(_body: Row) -> str:
        with lock:
            return next(ways)

    one, _server = ask(says)
    turn = one.say("make it bigger")
    assert sorted(v["no_sound"] for v in turn.versions) == ["", "", "zpkt daw can't play Rack 1 yet"]
    assert turn.missing == ["Rack 1: Drum Rack"]


def test_what_a_sound_goes_without_is_told_in_a_line() -> None:
    a, b, c = ({"track": name, "what": what, "heard": bus} for name, what, bus in [("A", "Gate", False), ("B: x", "Rack, Gate", False), ("Bus", "Gate, Echo", True)])  # fmt: skip
    assert [chat_ears.gone(line) for line in lacks.Without({"A": ["Gate"], "B: x": ["Rack", "Gate"]}, {"Bus": ["Gate", "Echo"]}).lines()] == [a, b, c]  # fmt: skip
    assert chat_ears.gone("Main: /a/b.wav") is None
    told = {
        "A can't be played yet, so it's left out": ([a], [], []), "Bus plays without its Gate and Echo": ([c], [], []),
        "2 tracks can't be played yet: A and B: x. Bus plays without some effects": ([a, b, c], [], []),
        "Still left out: 1 track can't be played yet": ([a], [a], []), "Bus plays without its Gate and Echo, as before": ([c], [c], []),
        "2 tracks can't be played yet: B: x and A": ([a, b], [a, b], ["B: x"]), "": ([], [a], []),
    }  # fmt: skip
    assert {chat_ears.missing(*about)[1] for about in told.values()} == set(told)


def test_the_first_bar_that_is_heard_is_played(song: Project) -> None:
    state = chat_words.state(song)
    assert chat_words.place_of([level("Hats", -1, 9, 16)], state, None) == (13, 16)
    assert chat_words.place_of([level("Hats", -1, 9, 10), level("Clap", -1, 3, 12)], state, None) == (9, 12)
    assert chat_words.place_of([level("Hats", -1, 9, 10)], state, None) == (9, 10)  # nobody hears it


@pytest.mark.parametrize(
    ("message", "by", "becomes"),
    [
        ("all hats down 2 dB in bars 17 to 24", -1, -2), ("hats down 2", -3, -2), ("hats up 1.5 dB", 1, 1.5),
        ("no, only 2 dB down", -1, -1), ("hats down 2 dB in total", -1, -1), ("hats down 2 dB, kick down 3 dB", -1, -1),
        ("hats to -2 dB", -1, -1), ("hats down 2 dB", 1, 1), ("a bit less", -1, -1),
    ],
)  # fmt: skip
def test_down_2_db_is_2_db_from_now(song: Project, message: str, by: float, becomes: float) -> None:
    its = chat_checks.song_of(chat_words.state(song))
    assert [edit["by"] for edit in chat_checks.as_said(its, message, [level("Hats", by)])] == [becomes]


def test_a_new_talk_begins_a_new_conversation(ask: Ask, monkeypatch: pytest.MonkeyPatch) -> None:
    one, server = ask(lambda _b: "Fine.")
    one.say("the first one")
    typed = iter(["the next one", "quit"])
    monkeypatch.setattr("builtins.input", lambda _ask: next(typed))
    chat_cli.converse(one, chat_cli.Talk(one, chat_cli.Player(False)))
    assert [m["content"] for m in server.asked[-1]["messages"][1:]] == ["the next one"]


# ---- what the model writes -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "edits", "words", "broken"),
    [
        ('{"do":"mute","track":"A"}\n{"do":"mute","track":"B"}', 2, "", 0),
        ('```json\n[{"do":"mute","track":"A"},\n{"do":"mute","track":"B"}]\n```', 2, "", 0),
        ('{"edits":[{"do":"mute","track":"A {x}"}]}', 1, "", 0),
        ("There is no cowbell [yet], so no.", 0, "There is no cowbell [yet], so no.", 0),
        ('{"do":"mute","track":"A"}\n{"do":"mute","tra\n{"do":"mute","track":"C"}', 2, "", 1),
        ('{"track":"A"}', 0, "", 1),
        ("", 0, "", 0),
    ],
)
def test_no_piece_of_an_answer_is_lost(answer: str, edits: int, words: str, broken: int) -> None:
    found, said, wrong = chat_words.read(answer)
    assert (len(found), said, len(wrong)) == (edits, words, broken)


def test_each_edit_that_can_have_bars_is_shown_with_them() -> None:
    """A quick model writes what it was shown. On December 29, 2026, half of its wrong edits were for the whole song in place of
    the section that was named, and it had never been shown that kind of edit with bars."""
    shown = {}
    for line in chat_words.FORMS.splitlines():
        if line.startswith("{"):
            one = json.JSONDecoder().raw_decode(line.replace(":T", ':"T"').replace(":R", ':"R"'))[0]
            shown[one["do"]] = one
    alike = {"unmute": "mute", "fade_out": "fade_in", "move": "copy", "send_off": "send"}
    assert {*shown, *alike} == chat_words.KINDS
    for do in chat_words.KINDS:
        must, may = orders.FIELDS[do]
        assert ("bars" in shown[alike.get(do, do)]) == ("bars" in must | may), do


def test_an_eq_of_all_bars_is_one_of_the_whole_song(song: Project) -> None:
    state = chat_words.state(song)
    eq = {"do": "eq", "track": "Pad", "band": "hp", "hz": 200}
    assert chat_words.edits_of({**eq, "bars": [13, 16]}, state) == [{**eq, "bars": [13, 16]}]
    assert chat_words.edits_of({**eq, "bars": [1, 24]}, state) == [eq]


def test_an_eq_of_some_bars_is_heard_there_alone_and_comes_out_with_undo(ask: Ask) -> None:
    cut = {"do": "eq", "track": "Pad", "band": "bell", "hz": 330, "db": -12, "bars": [13, 16]}
    one, _server = ask(lambda _b: lines(cut))
    was = (one.dir / "project.json").read_bytes()
    turn = one.say("cut the mud on the pad in bars 13 to 16")
    assert turn.edits == [cut] and turn.lines == ["Pad/+device eq bell=330,-12 beats=48-64"]
    assert turn.changed == ["Pad EQ at 330 Hz, -12 dB in bars 13 to 16"] and not turn.doubts and not turn.silent
    old, new = (sf.read(file)[0] for file in (turn.song_before, turn.song))
    apart = np.abs(old - new).max(axis=1)
    bar, fade = RATE * 240 / 240.0, round(0.02 * RATE)
    assert apart[: round(12 * bar) - fade].max() == 0.0 and apart[round(16 * bar) + 1 :].max() == 0.0
    assert apart[round(12 * bar) : round(16 * bar) - fade].max() > 0.02
    one.undo()
    assert (one.dir / "project.json").read_bytes() == was


def test_a_rule_names_the_tracks(song: Project) -> None:
    state = chat_words.state(song)

    def who(**rule: Any) -> list[str]:
        return [t["name"] for t in chat_words.picked(rule, state)]

    assert who(role=["hats", "clap"]) == ["Hats", "Clap"]
    assert who() == ["Kick", "Hats", "Clap", "Pad"]  # never the group: its members are in it already
    assert who(plays_in=[9, 12]) == ["Kick", "Clap", "Pad"] and who(silent_in=[9, 12]) == ["Hats"]
    assert who(quieter_than="Clap") == ["Hats", "Pad"] and who(louder_than=-10, leave_out="loudest") == ["Clap"]
    assert who(sends_to="Reverb") == ["Pad"] and who(only="2 quietest", but_not=["Pad"]) == ["Hats", "Clap"]
    with pytest.raises(say.ProjectError, match="can't be picked by colour"):
        who(colour="red")
    with pytest.raises(say.ProjectError, match="no track is called like vocal"):
        chat_words.edits_of({"do": "mute", "tracks": {"role": "vocal"}}, state)
    (one,) = chat_words.edits_of({"do": "level", "track": "Pad", "to": {"halfway": ["Kick", "Clap"]}}, state)
    assert one["to"] == -6.5


def test_a_name_that_two_tracks_have_is_asked_about(song: Project) -> None:
    song.data["tracks"][1]["name"] = "Kick"
    with pytest.raises(say.ProjectError, match="two tracks are called Kick"):
        chat_words.edits_of(level("Kick", -1), chat_words.state(song))


def test_a_track_whose_name_looks_like_an_option(ask: Ask, song: Project) -> None:
    song.data["tracks"][0]["name"] = "--clear"
    song.save()
    one, _server = ask(lambda _b: lines(level("--clear", -1)))
    turn = one.say("turn that track down")
    assert turn.lines == ["--clear.volume=-5dB"] and Project.load(song.dir).data["edits"] == turn.lines


HEARS: dict[str, Any] = {"bars": [13, 20], "at": 14}


def test_an_answer_plays_where_the_person_listens(ask: Ask, song: Project) -> None:
    """On December 29, 2026, "bring in the hats" took a person from bar 69 to bar 1, where the kick doesn't play."""
    edits.change(song, "Hats.on=false")
    song.save()
    answers = iter(
        [{"do": "unmute", "track": "Hats"}, level("Pad", -2), level("Clap", 2, 15, 16), level("Hats", -2, 1, 4)]
    )
    one, _server = ask(lambda _b: lines(next(answers)))
    turn = one.say("bring in the hats", here=HEARS)
    assert (turn.bars, turn.said, turn.failed) == ([13, 20], "", "")  # just those bars, all eight
    assert [len(sf.read(file)[0]) for file in (turn.before, turn.after)] == [8 * RATE] * 2  # a bar is a second here
    assert one.say("pad down 2 dB", here={"bars": [1, 24], "at": 11}).bars == [9, 12]  # of a long stretch, what plays
    assert one.say("clap up 2 dB in bars 15 and 16", here=HEARS).bars == [13, 20]
    moved = one.say("hats down 2 dB in bars 1 to 4", here=HEARS)
    assert moved.bars == [1, 5] and not moved.said  # the person said where


def test_it_says_so_when_the_answer_plays_elsewhere(ask: Ask) -> None:
    one, _server = ask(lambda _b: lines(level("Clap", 3)))
    turn = one.say("clap up 3 dB", here={"bars": [1, 4], "at": 2})
    assert turn.bars[0] == 9 and turn.said == "Clap doesn't sound in bars 1 to 4, so this plays from bar 9."
    assert one.keep(turn.id, "before").bars == one.keep(turn.id, "after").bars == turn.bars


def test_versions_play_where_the_person_listens(ask: Ask) -> None:
    by = iter(range(1, 9))
    one, _server = ask(lambda _b: lines(level("Kick", next(by))))
    turn = one.say("make it bigger", here=HEARS)
    assert turn.bars == [13, 20] and len(turn.versions) == 3
    assert one.keep(turn.id, "B").bars == [13, 20]


def test_what_the_page_says_of_the_place_is_checked() -> None:
    for wrong in (
        None,
        {},
        {"bars": [0, 4]},
        {"bars": [5, 2]},
        {"bars": "ab"},
        {"bars": [1, 32]},
        {"bars": [30, 34]},
        [1],
    ):
        assert chat_words.listened(wrong, 24) is None
    assert chat_words.listened({"bars": [21, 28]}, 24) == (21, 24)


def test_the_same_place_is_heard_again(song: Project) -> None:
    state = chat_words.state(song)
    whole = [level("Hats", -1)]
    assert chat_words.place_of([level("Hats", -1, 13, 16)], state, None) == (13, 16)
    assert chat_words.place_of(whole, state, [15, 18]) == (15, 16)
    assert chat_words.place_of(whole, state, [9, 12]) == (13, 14)  # the hats are silent there
    assert chat_words.place_of([level("Main", -1)], state, None) == (13, 14)  # where the most plays
    copied = [{"do": "copy", "track": "Clap", "bars": [9, 10], "goal": 1}]
    assert chat_words.place_of(copied, state, None) == (1, 2)
