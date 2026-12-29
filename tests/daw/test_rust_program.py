"""`zpkt daw` in Rust against Python: random edits on made-up songs, by the program itself, with its plug-ins kept open.
Each is heard at the edited place, rendered and proved, with no Python (scripts/daw_monkey.py)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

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
    assert (known.returncode, known.stdout) == (0, "no projects yet: zpkt daw import SET\n")
    still = subprocess.run([PROGRAM, "daw", "speed"], env=env, capture_output=True, text=True)
    assert still.returncode == 1 and "still done in Python" in still.stderr
