"""zpkt-daw/crates/zpkt-cli: the `zpkt` command in Rust, against the real process that keeps the plug-ins open.

Built and named by CI's `rust` job. Here: `make rust` and `ZPKT_QUICK_DOOR=.venv/bin/zpkt pytest tests/daw/test_quick_door.py`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import keep, runs
from zpkt.daw.model import MAIN_ID, Project

RATE = 44100
DOOR = os.environ.get("ZPKT_QUICK_DOOR", "")
pytestmark = pytest.mark.skipif(not DOOR, reason="ZPKT_QUICK_DOOR names no zpkt command in Rust")


@pytest.fixture
def zpkt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The door in an environment of its own, whose Python is this one."""
    venv, ours = tmp_path / "venv", Path(sys.prefix)
    (venv / "bin").mkdir(parents=True)
    (venv / "lib").symlink_to(ours / "lib")
    shutil.copy(ours / "pyvenv.cfg", venv)
    (venv / "bin/python").symlink_to((ours / "bin/python").resolve())
    shutil.copy(DOOR, venv / "bin/zpkt")
    monkeypatch.setenv("ZPKT_DAW_RUST", "off")  # what is tried here is the way to a Python that keeps the plug-ins
    monkeypatch.setenv("ZPKT_DAW_KEEP", "on")
    monkeypatch.setenv("ZPKT_EDIT_MODEL_SHADOW", "false")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    yield venv / "bin/zpkt"
    keep.end()


@pytest.fixture
def song(tmp_path: Path) -> Project:
    """Two seconds of noise."""
    noise = np.random.default_rng(1).standard_normal((2 * RATE, 2)) * 0.1
    sf.write(tmp_path / "noise.wav", noise, RATE, subtype="FLOAT")
    clip = {"kind": "audio", "file": str(tmp_path / "noise.wav"), "from_s": 0.0, "to_s": 2.0, "gain": 1.0, "pitch": 0,
            "fade_in": 0, "fade_out": 0, "plain": True, "warped": False, "loop": False, "start": 0.0,
            "end": 4.0}  # fmt: skip
    like = {"group": -1, "volume": 1.0, "pan": 0.0, "on": True, "sends": [], "flags": [], "devices": []}
    project = Project.new(tmp_path / "song", "song", 120.0)
    project.data["tracks"] = [
        {**like, "id": 1, "name": "noise", "kind": "audio", "out": "main", "clips": [clip], "xml": "1"},
        {**like, "id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "clips": [], "xml": "2"},
    ]
    project.save()
    runs.register(project)
    return project


def test_a_render_starts_no_python_once_the_plug_ins_are_kept(zpkt: Path, song: Project, tmp_path: Path) -> None:
    def run(*argv: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([zpkt, *argv], env={**os.environ, **env}, cwd=tmp_path, capture_output=True, text=True)

    def without_python(*argv: str, **env: str) -> subprocess.CompletedProcess[str]:
        python = zpkt.with_name("python")
        python.rename(python.with_name("away"))
        python.write_text("#!/bin/sh\necho a python started\nexit 9\n")
        python.chmod(0o755)
        try:
            return run(*argv, **env)
        finally:
            python.with_name("away").replace(python)

    quieter = ["daw", "render", "song", "--variant", "noise.volume=-6dB"]
    first = run(*quieter)
    assert first.returncode == 0 and "the plug-ins stay open now" in first.stderr, first.stderr
    again = without_python(*quieter)
    assert again.returncode == 0 and "from the cache" in again.stdout, again.stdout + again.stderr
    files = [line for line in first.stdout.splitlines() if ".wav" in line and "Main [" in line]
    assert files and files[0] in again.stdout
    gone = without_python("daw", "render", "no such song")
    assert gone.returncode == 1 and "no project" in gone.stderr
    refused = without_python(*quieter, ZPKT_EDIT_MODEL_SHADOW="true")
    assert refused.returncode == 9  # other settings than the keeper's: a Python has to look
    for argv in (["daw", "status"], ["daw", "render", "song", "--fresh"], ["daw", "render", "song", "--help"], []):
        assert without_python(*argv).returncode == 9, argv
    assert run("daw", "status").stdout.startswith("song")
    assert without_python(*quieter, ZPKT_DAW_KEEP="off").returncode == 9
