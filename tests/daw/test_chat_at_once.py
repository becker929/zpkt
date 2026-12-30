"""Several at once on one song: pages, programs, a stop in the middle. More of it, at random: tests/daw/fuzz_chat_at_once.py."""

from __future__ import annotations

import collections
import json
import subprocess
import sys
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from tests.daw import fuzz_chat_at_once as fuzz
from zpkt.ableton_live import config
from zpkt.app.chat_page import ChatPage
from zpkt.daw import chat, runs
from zpkt.daw.model import ProjectError

PANS = [f"{track}.pan=0.{n}" for track in ("Kick", "Hats", "Clap", "Pad") for n in (1, 2)]


@pytest.fixture(autouse=True)
def on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"RIG_CONFIG": "rig.toml", "DAW_CHAT_KEY": "key.txt"}.items():
        monkeypatch.setenv(f"ZPKT_{name}", str(tmp_path / value))
    monkeypatch.setenv("ZPKT_DAW_CHAT", "true")
    monkeypatch.setenv("ZPKT_DAW_KEEP", "off")
    config.rig.cache_clear()


@pytest.fixture
def world(tmp_path: Path) -> Iterator[fuzz.World]:
    one = fuzz.World(tmp_path, slow=0.0)
    yield one
    one.model.close()


def held(world: fuzz.World) -> list[str]:
    return list(world.data().get("edits", []))


@pytest.mark.parametrize("more", [(), ("outside",), ("fails", "back")], ids=lambda more: "-".join(more) or "pages")
@pytest.mark.parametrize("seed", [6, 45])
def test_random_taps_at_once_break_no_promise(tmp_path: Path, seed: int, more: Sequence[str]) -> None:
    assert fuzz.one(tmp_path, seed, pages=3, more=more, steps=5) == []


def test_programs_that_edit_a_song_at_once_lose_nothing(world: fuzz.World) -> None:
    program = str(Path(sys.executable).with_name("zpkt"))  # with the one in Rust too: test_chat_at_once_in_rust.py
    others = [subprocess.Popen([program, "daw", "set", str(world.song.dir), line], stdout=subprocess.DEVNULL) for line in PANS[::2]]  # fmt: skip
    here = [threading.Thread(target=world.other, args=(line,)) for line in PANS[1::2]]
    for thread in here:
        thread.start()
    for thread in here:
        thread.join()
    assert [other.wait() for other in others] == [0] * 4
    assert sorted(held(world)) == sorted(PANS)


def test_who_waits_too_long_for_a_song_is_told(world: fuzz.World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runs, "WAITS_S", 0.05)
    said = list[str]()
    with runs.alone(world.song.dir), runs.alone(world.song.dir):  # the same thread may ask twice
        other = threading.Thread(target=chat.here, args=(["set", str(world.song.dir), PANS[0]], said.append))
        other.start()
        other.join()
    assert "another program has been changing this song" in " ".join(said) and held(world) == []


def test_a_pick_that_fails_leaves_the_song_and_the_book_as_they_were(world: fuzz.World) -> None:
    talk = world.talk()
    turn = talk.keep(talk.say("make the kick bigger").id, "A")
    before, world.fails = held(world), 1.0
    with pytest.raises(ProjectError, match="did not make the edits"):
        talk.keep(turn.id, "B")
    assert held(world) == before == turn.lines
    assert [row["kept"] for row in talk.history()] == ["A"]


def test_what_another_program_did_during_a_message_that_fails_stays(world: fuzz.World) -> None:
    talk = world.talk()

    def run(argv: Sequence[str], hears: chat.Hears) -> int:
        if argv[0] == "set":
            world.other(PANS[0])
            return 1
        return world.run(argv, hears)

    talk.run = run
    assert "did not make the edits" in talk.say("hats down 3 dB").failed and held(world) == PANS[:1]


def test_the_book_has_an_edit_before_its_sound_is_there(world: fuzz.World) -> None:
    """So a stop meanwhile loses the sound, and undo still finds the edit."""
    talk, seen = world.talk(), list[Any]()

    def tell(what: str, _row: Any) -> None:
        if what == "edits":  # as a chat that is started now reads it
            seen.append(([row["lines"] for row in world.talk().history()], talk.history(), held(world)))

    turn = talk.say("hats down 3 dB", tell)
    assert seen == [([turn.lines], [], turn.lines)]
    assert [row["no_sound"] for row in talk.history()] == [""]


def test_a_sound_is_not_noted_for_a_song_that_changed_meanwhile(world: fuzz.World) -> None:
    talk = world.talk()

    def run(argv: Sequence[str], hears: chat.Hears) -> int:
        code = world.run(argv, hears)
        if argv[0] == "render" and not held(world):
            world.other(PANS[0])
        return code

    talk.run = run
    assert talk.now() and not talk._known()
    assert talk.now() == talk._known()


def test_a_page_from_before_a_restart_gets_nobody_elses_answer(world: fuzz.World) -> None:
    old, new = (ChatPage(lambda _name: world.talk()) for _ in range(2))
    old._last = new._last - 5  # it was started earlier
    job = old.say(fuzz.NAME, "hats down 3 dB")
    fuzz.follow(old, job)
    fuzz.follow(new, new.say(fuzz.NAME, "kick up 2 dB"))
    with pytest.raises(ProjectError, match="started anew"):
        new.news(job, 0, 0.1)


def test_what_two_songs_cost_at_once_is_counted_whole(world: fuzz.World) -> None:
    spent = chat.Spent()
    spent.file.parent.mkdir(parents=True, exist_ok=True)
    payers = [threading.Thread(target=lambda: [spent.add(0.01) for _ in range(20)]) for _ in range(4)]
    for payer in payers:
        payer.start()
    for payer in payers:
        payer.join()
    assert spent.today() == pytest.approx(0.8)


def test_the_file_of_a_song_is_whole_while_many_save_it(world: fuzz.World) -> None:
    song, broken = runs.find(fuzz.NAME), collections.Counter[str]()

    def save() -> None:
        for _ in range(20):
            try:
                song.save()
                json.loads(world.file.read_bytes())
            except (OSError, ValueError) as why:
                broken[type(why).__name__] += 1

    savers = [threading.Thread(target=save) for _ in range(4)]
    for saver in savers:
        saver.start()
    for saver in savers:
        saver.join()
    assert not broken
