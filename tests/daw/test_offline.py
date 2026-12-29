"""zpkt.daw.offline: what a small model on this machine takes while OpenRouter can't be reached. No model is asked here."""

from __future__ import annotations

import json
import socket
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.daw.chat_song import KEY, OpenRouter, a_song
from zpkt.ableton_live import config
from zpkt.daw import chat, chat_checks, chat_cli, chat_words, memory, offline, openrouter
from zpkt.daw.model import Project

SERVER = """#!{python}
import http.server, json, pathlib, sys
home = pathlib.Path({home!r})
port = int(sys.argv[sys.argv.index("--port") + 1])
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def told(self, value):
        data = json.dumps(value).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self): self.told({{"status": "ok"}})
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        with (home / "asked").open("a") as f: f.write("x")
        self.told({{"choices": [{{"message": {{"content": (home / "answer").read_text()}}}}]}})
http.server.HTTPServer(("127.0.0.1", port), Handler).serve_forever()
"""

Talk = Callable[..., chat.Chat]


def answer(home: Path, *edits: dict[str, Any]) -> None:
    (home / "answer").write_text(json.dumps({"edits": edits}))


def asked(home: Path) -> int:
    return len((home / "asked").read_text()) if (home / "asked").exists() else 0


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    for name, value in {
        "ZPKT_RIG_CONFIG": tmp_path / "rig.toml", "ZPKT_DAW_CHAT_KEY": tmp_path / "key.txt", "ZPKT_DAW_CHAT": "true",
        "ZPKT_DAW_KEEP": "off", "ZPKT_DAW_CHAT_OFFLINE": tmp_path / "small.gguf",
    }.items():  # fmt: skip
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv(chat.SESSION, raising=False)
    (tmp_path / "key.txt").write_text(KEY)
    (tmp_path / "small.gguf").write_text("a model")
    program = tmp_path / "bin" / "llama-server"
    program.parent.mkdir()
    program.write_text(SERVER.format(python=sys.executable, home=str(tmp_path)))
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent), prepend=":")
    monkeypatch.setattr(memory, "unused", lambda *_a: 8 * 1024**3)
    config.rig.cache_clear()
    return a_song(tmp_path)


@pytest.fixture
def talk(song: Project, tmp_path: Path) -> Iterator[Talk]:
    """A conversation. `door`: None where nothing answers at OpenRouter's address."""
    made = list[chat.Chat]()
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        nobody = one.getsockname()[1]

    def begin(door: openrouter.Door | None = None) -> chat.Chat:
        door = door or openrouter.Door(tmp_path / "key.txt", "127.0.0.1", nobody, plain=True)
        made.append(chat.Chat(lambda: Project.load(song.dir), door=door))
        return made[-1]

    yield begin
    for each in made:
        each._get_old()  # else its render speaks in the next test
        if each._here is not None:
            each._here.close()


def test_a_simple_message_is_done_here(talk: Talk, song: Project, tmp_path: Path) -> None:
    answer(tmp_path, {"do": "level", "track": "Hats", "by": -2})
    one, heard = talk(), list[str]()
    turn = one.say("hats down 2 dB", lambda what, _row: heard.append(what))
    assert turn.ok and turn.lines == Project.load(song.dir).data["edits"] == ["Hats.volume=-14dB"]
    assert heard == ["starting", "edits", "playing", "whole"] and turn.before and turn.after and not turn.dollars
    assert (turn.model, turn.host) == ("small", "this Mac") and "No internet" in turn.said
    assert "can't be reached" in turn.asked_before[0]["why"]
    heard.clear()
    one.say("clap down 2 dB", lambda what, _row: heard.append(what))  # it answers with the hats again
    assert heard == []  # it is open already


@pytest.mark.parametrize(
    ("message", "edits", "says"),
    [
        ("everything but the kick 2 dB down", [], "this compares or gathers tracks"),
        ("make the drop bigger", [], "this names a part of the song, and not its bars"),
        ("hats down 3 dB", [{"do": "level", "track": "Hats", "by": -4}], "I'm not sure that I read this right"),
        ("hats down 3 dB, clap out", [{"do": "level", "track": "Hats", "by": -3}, {"do": "mute", "track": "Pad"}], "not sure"),
        ("hats down 3 dB", [], "not sure"),
    ],
)  # fmt: skip
def test_what_it_is_not_sure_of_changes_nothing(
    talk: Talk, song: Project, tmp_path: Path, message: str, edits: list[dict[str, Any]], says: str
) -> None:
    answer(tmp_path, *edits)
    before = (song.dir / "project.json").read_bytes()
    turn = talk().say(message)
    assert (
        says in turn.failed
        and turn.failed.startswith("No internet, and ")
        and turn.failed.endswith("Nothing was changed")
    )
    assert (song.dir / "project.json").read_bytes() == before and not turn.edits
    assert asked(tmp_path) == bool("sure" in says)


def test_only_without_internet(talk: Talk, tmp_path: Path) -> None:
    """A busy host, a key that is refused and an empty account are said as they are."""
    answer(tmp_path, {"do": "level", "track": "Hats", "by": -2})
    for fault, says in (("!429", "too busy"), ("!401", "does not take this key"), ("!402", "no money left")):
        server = OpenRouter(lambda _b, fault=fault: fault)  # type: ignore[misc]
        turn = talk(server.door(tmp_path / "key.txt")).say("hats down 2 dB")
        assert says in turn.failed and not turn.edits
        server.close()
    assert not asked(tmp_path) and "can't be reached" in talk().say("careful: hats down 2 dB").failed


def test_it_is_off_until_it_is_named(talk: Talk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ZPKT_DAW_CHAT_OFFLINE")
    config.rig.cache_clear()
    assert config.rig().daw_chat_offline is None
    turn = talk().say("hats down 2 dB")
    assert "OpenRouter can't be reached" in turn.failed and not asked(tmp_path)


def test_it_ends_when_the_internet_is_back(talk: Talk, tmp_path: Path) -> None:
    answer(tmp_path, {"do": "level", "track": "Hats", "by": -2})
    server = OpenRouter(lambda _b: json.dumps({"do": "level", "track": "Hats", "by": -1}))
    one = talk()
    assert one.say("hats down 2 dB").ok and one._here is not None and one._here.open
    one._door = server.door(tmp_path / "key.txt")
    assert one.say("hats down 1 dB").model.startswith("DeepSeek")
    until = time.monotonic() + 5
    while one._here.open and time.monotonic() < until:
        time.sleep(0.02)
    assert not one._here.open
    server.close()


def test_it_does_not_start_without_room(talk: Talk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory, "unused", lambda *_a: 1024**3)
    assert "only 1.0 GB of memory are free" in talk().say("hats down 2 dB").failed
    monkeypatch.setattr(memory, "unused", lambda *_a: 8 * 1024**3)
    (tmp_path / "small.gguf").unlink()
    assert "daw_chat_offline in rig.toml names it" in talk().say("hats down 2 dB").failed


def test_the_person_is_told(talk: Talk, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    answer(tmp_path, {"do": "mute", "track": "Clap", "bars": [9, 12]})
    chat_cli.Talk(talk(), chat_cli.Player(False)).say("mute the clap in bars 9 to 12")
    out = capsys.readouterr().out
    assert out.startswith("no internet. The small model on this Mac starts\nClap muted in bars 9 to 12")
    assert "small at this Mac, $0.0000" in out


@pytest.mark.parametrize(
    ("message", "why"),
    [
        ("hats down 2 dB", ""), ("mute the clap in bars 9 to 12, and the kick up 1", ""), ("kick out for bar 8", ""),
        ("how loud is the kick?", "a question"), ("kick down 2, no wait, 3", "takes something back"),
        ("hats and clap the same", "compares"), ("more reverb on the pad", "by how much"), ("a bit less kick", "by how much"),
        ("fade the pad in", "a knob or a fade"), ("copy the clap to bar 17", "copies or moves"), ("2 dB down", "no track"),
        ("mute the hats in the chorus", "not its bars"),
    ],
)  # fmt: skip
def test_which_messages_are_simple(song: Project, message: str, why: str) -> None:
    told = offline.why_not(chat_checks.song_of(chat_words.state(song)), message)
    assert why in told if why else not told
