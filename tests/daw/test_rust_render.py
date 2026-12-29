"""The render in Rust (zpkt-daw/crates/zpkt-render), held to Python's on made-up songs: the same jobs by the same
names, the same samples in each, and the same files.

CI's `rust` job builds the program and names it in ZPKT_RUST_RENDER.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from tests.daw import songs
from zpkt.daw.render import Render

PROGRAM = os.environ.get("ZPKT_RUST_RENDER", "")
CLOSE_DB = -130.0  # Rubber Band adds up in another order when another compiler built it
TRACKS = ["Main", "Bus", "Track 1"]


@pytest.mark.skipif(not PROGRAM, reason="the render in Rust is not built")
@pytest.mark.parametrize("seed", range(8))
def test_a_song_is_rendered_the_same(seed: int, tmp_path: Path) -> None:
    song = songs.song(tmp_path, seed)
    theirs, whole = tmp_path / "rust", bool(seed % 2)
    shutil.copytree(song.dir, theirs)
    render = Render(song, 2.0, 14.0, whole=whole)
    files = render.run(TRACKS)["files"]
    env = {**os.environ, **({} if whole else {"RANGE": "1"})}
    ran = subprocess.run([PROGRAM, theirs, "2", "14", *TRACKS], env=env, capture_output=True, text=True, check=True)
    made = json.loads(ran.stdout)
    assert not made["error"]
    more = {fp: {k: v for k, v in job.items() if k not in ("fp", "kind", "deps", "track", "track_name")}
            for fp, job in render.jobs.items()}  # fmt: skip
    assert {fp: job["more"] for fp, job in made["jobs"].items()} == json.loads(json.dumps(more))
    for name, file in files.items():
        rust = Path(made["files"][name])
        assert rust.name == file.name
        (one, rate), (other, its_rate) = sf.read(rust), sf.read(file)
        apart, loud = float(np.abs(one - other).max()), float(np.abs(other).max())
        assert rate == its_rate and apart <= loud * 10 ** (CLOSE_DB / 20), f"{name}: {apart / max(loud, 1e-9):g}"
