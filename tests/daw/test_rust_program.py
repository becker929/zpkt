"""`zpkt daw` in Rust against Python: random edits on made-up songs, by the program itself, with its plug-ins kept open.
Each is heard at the edited place, rendered and proved, with no Python (scripts/daw_monkey.py)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import lacks

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
MONKEY = Path(__file__).parents[2] / "scripts/daw_monkey.py"

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.mark.parametrize("seed", [2, 7, 203, 301])
def test_random_edits_sound_as_python_renders_them(seed: int) -> None:
    asked = [
        str(MONKEY),
        "--kept",
        "--seed",
        str(seed),
        "--songs",
        "1",
        "--edits",
        "4",
        "--seconds",
        "60",
        "--program",
        PROGRAM,
    ]
    ran = subprocess.run([sys.executable, *asked], capture_output=True, text=True, timeout=240)
    assert ran.returncode == 0, ran.stdout[-3000:] + ran.stderr[-3000:]
    assert "quick within" in ran.stdout, ran.stdout


def test_what_is_still_python_says_so_when_python_is_off(tmp_path: Path) -> None:
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off"}
    known = subprocess.run([PROGRAM, "daw", "list"], env=env, capture_output=True, text=True)
    assert (known.returncode, known.stdout) == (
        0,
        "no projects yet: zpkt daw new NAME --tempo 128, or zpkt daw import SET\n",
    )
    still = subprocess.run([PROGRAM, "daw", "speed"], env=env, capture_output=True, text=True)
    assert still.returncode == 1 and "still done in Python" in still.stderr


def test_a_command_that_it_does_not_know_goes_to_python(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    program, python = Path(shutil.copy(PROGRAM, tmp_path / "bin/zpkt")), tmp_path / "bin/python"
    env = {name: value for name, value in os.environ.items() if name not in ("ZPKT_DAW_RUST", "ZPKT_PYTHON")}

    def said(*words: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([program, "daw", *words], env=env, capture_output=True, text=True)

    alone = said("sing", "hello")
    assert alone.returncode == 2 and "invalid choice: 'sing'" in alone.stderr
    python.write_text('#!/bin/sh\necho "$*"\n')
    python.chmod(0o755)
    assert said("sing", "hello").stdout == "-P -m zpkt.cli daw sing hello\n"
    assert "usage: zpkt daw" in said("--help").stdout


def test_a_rack_says_that_its_pads_hold_plug_ins_open(tmp_path: Path) -> None:
    """What open plug-ins make is only close, so it is made again to prove the song. A Drum Rack said nothing of those
    in its pads, and passed for exact."""
    from tests.daw import songs, toy

    both = [tmp_path / "effect", tmp_path / "synth"]
    for folder in both:
        folder.mkdir()
    song = songs.song(tmp_path / "song", 4, toys=(toy.build(both[0]), toy.build(both[1], instrument=True)))
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "on"}  # fmt: skip
    try:
        ran = subprocess.run([PROGRAM, "daw", "render", str(song.dir)], env=env, capture_output=True, text=True)
    finally:
        subprocess.run([PROGRAM, "daw", "keep", "--stop"], env=env, capture_output=True)
    rack = next(line for line in ran.stdout.splitlines() if "the slowest, Drums" in line)
    assert "kept open, rendered: toy" in rack


def test_the_rest_of_a_song_is_played_as_python_plays_it(tmp_path: Path) -> None:
    """`--rest` leaves out what can't be played yet, names it, and the others sound the same (zpkt.daw.lacks). Without
    the stand-ins of zpkt's own, which only Rust has for a stretched clip."""
    from tests.daw.test_rest import heard, lacking_song

    song = lacking_song(tmp_path / "song")
    sound, told = heard(song, "--rest", "--no-substitutes", "--variant=Kick.volume=-10dB")
    shutil.rmtree(song.dir / "cache")
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off", "ZPKT_DAW_KEEP": "off"}  # fmt: skip
    asked = [PROGRAM, "daw", "render", str(song.dir), "--no-substitutes", "--rest", "--variant=Kick.volume=-10dB"]
    ran = subprocess.run([*asked, "--json"], env=env, capture_output=True, text=True)
    assert ran.returncode == 0, ran.stderr
    answer = json.loads(ran.stdout)
    assert {k: answer[k] for k in ("left_out", "played_without")} == {
        k: told[k] for k in ("left_out", "played_without")
    }
    [file] = [row["file"] for row in answer["files"].values()]
    assert np.abs(sf.read(file)[0] - sound).max() < 1e-6
    lines = subprocess.run(asked, env=env, capture_output=True, text=True).stdout.splitlines()
    assert lacks.Without(told["left_out"], told["played_without"]).lines() == [
        line for line in lines if line.startswith((lacks.LEFT_OUT, lacks.PLAYED_WITHOUT))
    ]
    refused = subprocess.run(asked[:5], env=env, capture_output=True, text=True)
    assert refused.returncode and "cannot play 3 tracks" in refused.stdout + refused.stderr
    stood = subprocess.run([*asked[:4], "--rest", "--json"], env=env, capture_output=True, text=True)
    assert json.loads(stood.stdout)["left_out"] == {"Hats": ["Erosion"]}  # zpkt plays the stretched clip itself
