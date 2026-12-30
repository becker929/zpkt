"""Several at once on one song, with the zpkt program in Rust. More of it, at random: tests/app/fuzz_rust_chat_at_once.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.app import fuzz_rust_chat_at_once as fuzz
from tests.daw.chat_song import KEY, a_song
from zpkt.ableton_live import config

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.fixture(autouse=True)
def on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"DATA_DIR": "rig", "CONFIG_DIR": "config", "RIG_CONFIG": "rig.toml", "DAW_CHAT_KEY": "key.txt",
                        "PAGE_SECRET_FILE": "secret"}.items():  # fmt: skip
        monkeypatch.setenv(f"ZPKT_{name}", str(tmp_path / value))
    monkeypatch.setenv("ZPKT_DAW_CHAT", "true")
    monkeypatch.setenv("ZPKT_DAW_KEEP", "off")
    (tmp_path / "key.txt").write_text(KEY)
    config.rig.cache_clear()


def test_programs_in_rust_and_python_edit_a_song_at_once_and_lose_nothing(tmp_path: Path) -> None:
    song, python = a_song(tmp_path), str(Path(sys.executable).with_name("zpkt"))
    lines = {f"{track}.pan=0.{n}": program for track in ("Kick", "Hats", "Clap", "Pad") for n, program in enumerate([PROGRAM, PROGRAM, python], 1)}  # fmt: skip
    each = list[subprocess.Popen[bytes]]()
    for line, program in lines.items():
        env = {**os.environ, **({"ZPKT_DAW_RUST": "off"} if program == python else fuzz.RUST)}
        each.append(subprocess.Popen([program, "daw", "set", str(song.dir), line], stdout=subprocess.DEVNULL, env=env))
    assert [one.wait() for one in each] == [0] * len(lines)
    assert sorted(json.loads((song.dir / "project.json").read_bytes())["edits"]) == sorted(lines)


@pytest.mark.parametrize("beside", ["outside", "stop"])
def test_the_song_and_the_chats_book_agree_whatever_happens_beside(tmp_path: Path, beside: str) -> None:
    assert fuzz.one(tmp_path, 3, beside) == []
