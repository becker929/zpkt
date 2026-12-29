"""A Saturator that an edit adds (`T/+device drive ...`), as the program in Rust plays it.

Built and named by CI, as for test_rust_program.py: `ZPKT_RUST_PROGRAM` is the program.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.daw.chat_song import a_song
from zpkt.daw.model import Project

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


def with_a_saturator(project: Project) -> Project:
    """The new ones are made from one that is in the song. This one is switched off."""
    knobs = {"Type": 0, "PreDrive": 0, "PostDrive": 0, "DryWet": 1, "Oversampling": "false", "PostClip": 0,
             "ColorOn": "false", "PreDcFilter": "false"}  # fmt: skip
    xml = "".join(f'<{k}><Manual Value="{v}"/></{k}>' for k, v in knobs.items())
    held = f'<Saturator Id="1"><On><Manual Value="false"/></On>{xml}</Saturator>'.encode()
    next(t for t in project.tracks if t["name"] == "Pad")["devices"].append({
        "index": 0, "kind": "live", "tag": "Saturator", "name": "Saturator", "on": False, "latency": None, "print": "s",
        "xml": project.put(held), "automated": False, "native": None,
    })  # fmt: skip
    project.save()
    return project


def test_a_sound_gets_fuller_and_no_louder_at_its_peaks(tmp_path: Path) -> None:
    project = with_a_saturator(a_song(tmp_path, "drive"))
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_DAW_KEEP": "off", "ZPKT_PYTHON": "off", "ZPKT_DAW_RUST": "on"}  # fmt: skip

    def heard(line: str) -> np.ndarray:
        words = [PROGRAM, "daw", "render", str(project.dir), "--track", "Kick", "--pre", f"--variant={line}"]
        ran = subprocess.run(words, env=env, capture_output=True, text=True, check=False)
        assert ran.returncode == 0, ran.stdout + ran.stderr
        file = re.search(r"^Kick \[.*\]: (.+\.wav)$", ran.stdout, re.M)
        assert file, ran.stdout
        return np.asarray(sf.read(file[1], dtype="float64")[0])

    plain = heard("as is")
    peak = 20 * np.log10(np.abs(plain).max())
    fuller = [heard(f"Kick/+device drive drive={6 - peak:.1f}dB type={kind} out={peak:.1f}dB") for kind in ("soft", "hard")]  # fmt: skip
    for sound in fuller:
        assert np.abs(sound).max() < 1.1 * np.abs(plain).max()  # what is cut off at four times the rate rings a little
        assert np.sqrt(np.mean(sound**2)) > 1.3 * np.sqrt(np.mean(plain**2))
    assert not np.allclose(*fuller, atol=1e-3)
