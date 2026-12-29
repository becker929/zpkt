"""A song that starts from nothing (`zpkt daw new`): made by the program in Rust, read and played by both.

Built and named by CI, as for test_rust_program.py: `ZPKT_RUST_PROGRAM` is the program.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import soundfile as sf

from zpkt.ableton_live import config
from zpkt.daw import chat_words, cli, edits, plan, runs
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.render import Render

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.fixture(autouse=True)
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "ZPKT_PROGRAM": PROGRAM, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_SETS_DIR": str(tmp_path / "sets"),
        "ZPKT_PROJECTS_DIR": str(tmp_path / "projects"), "ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"),
        "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "off",
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    plan.use_trust(None)


def zpkt(*words: str, code: int = 0) -> str:
    """What the program says to this line of `zpkt daw`."""
    ran = subprocess.run(
        [PROGRAM, "daw", *words], env={**os.environ, "ZPKT_DAW_RUST": "on"}, capture_output=True, text=True
    )
    assert ran.returncode == code, ran.stdout + ran.stderr
    return ran.stdout + ran.stderr


def song(*words: str) -> Project:
    zpkt("new", "night", "--tempo", "128", *words)
    return runs.find("night")


def rendered(*words: str) -> tuple[Any, int]:
    made = json.loads(zpkt("render", "night", "--json", *words))
    return sf.read(made["files"]["Main"]["file"])


def test_an_empty_song_is_silence_of_its_length() -> None:
    made = song("--bars", "4")
    assert (made.tempo, made.end_beat(), [t["name"] for t in made.tracks]) == (128.0, 16.0, ["Main"])
    sound, rate = rendered()
    assert abs(len(sound) / rate - 16 * 60 / 128) < 0.001 and not sound.any()
    assert zpkt("list").startswith("night\t")
    assert "SONG: 128 BPM, 4 bars" in chat_words.told(chat_words.state(made))
    assert "saved as version 1" in zpkt("save", "night", "empty")


def test_the_length_gives_way_to_what_is_in_the_song() -> None:
    made = song()
    assert made.end_beat() == 32.0  # nothing in it, and nobody said how long
    for lines, beats in ((["+track Bass midi", "Bass: notes 0 8"], 8.0), (["bars=16"], 64.0), (["bars=0"], 8.0)):
        zpkt("set", "night", *lines)
        assert runs.find("night").end_beat() == beats
    assert edits.apply(runs.find("night"), ["bars=3"]).end_beat() == 12.0  # tried in Python, by the program
    with pytest.raises(ProjectError, match="bars=64"):
        edits.apply(runs.find("night"), ["bars=long"])


def test_notes_without_an_instrument_are_silent() -> None:
    song("--bars", "1")
    zpkt("set", "night", "+track Bass midi", "Bass: notes 0 4 36@0+1")
    sound, _rate = rendered()
    assert not sound.any()
    ours = Render(runs.find("night"))
    assert ours.run(["Main"])["counts"]["jobs"] == 0


def test_what_cant_be_a_song_is_refused(tmp_path: Path) -> None:
    song()
    assert "there is a song 'night' already" in zpkt("new", "Night", "--tempo", "120", code=1)
    assert "--tempo 128" in zpkt("new", "other", code=1)
    assert "20 to 999" in zpkt("new", "other", "--tempo", "5", code=1)
    assert "1 to 2000 bars" in zpkt("new", "other", "--tempo", "120", "--bars", "0", code=1)
    assert "can't be a song's name" in zpkt("new", "a/b", "--tempo", "120", code=1)
    (tmp_path / "full").mkdir()
    (tmp_path / "full/file").write_text("x")
    assert "not empty" in zpkt("new", "other", "--tempo", "120", "--to", str(tmp_path / "full"), code=1)
    assert [name for name in runs.projects()] == ["night"]


def test_it_has_no_live_set_to_go_back_to() -> None:
    song()
    zpkt("set", "night", "+track Bass midi")
    said = zpkt("set", "night", "--clear", code=1)
    assert "not made from a Live set" in said
    with pytest.raises(SystemExit, match="not made from a Live set"):
        cli.main(["set", "night", "--clear"])
    assert len(runs.find("night").tracks) == 2


def test_python_hands_it_to_the_program() -> None:
    with pytest.raises(SystemExit) as end:
        cli.main(["new", "from python", "--tempo", "99"])
    assert not end.value.code and runs.find("from python").tempo == 99.0
