"""zpkt-daw/crates/zpkt-project against the Python it replaces: the same files, the same answers, the same refusals.

Built and named by CI's `rust` job. Here: `cargo build -p zpkt-project --examples` in zpkt-daw, and
`ZPKT_RUST_PROJECT=zpkt-daw/target/debug/examples/answer pytest tests/daw/test_rust_project.py`. The songs are made up
(made_up_sets.py). `python -m tests.daw.fuzz_rust_project` tries thousands of them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw import made_up_sets
from tests.daw.fuzz_rust_project import differences
from tests.daw.rust_project import ANSWER, Rust, files, python
from zpkt.daw import importer

pytestmark = pytest.mark.skipif(not ANSWER, reason="ZPKT_RUST_PROJECT names no program")
REPO = Path(__file__).parents[2]


@pytest.fixture
def rust(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Rust]:
    home = tmp_path / "home"
    for name in (
        "Kilo/Serum 2.vst3",
        "serum2.vst3",
        "kHs Transient Shaper.vst3/Contents",
        "x/nested.vst3/Decapitator.vst3",
    ):
        (home / "Library/Audio/Plug-Ins/VST3" / name).mkdir(parents=True)
    (home / "Library/Audio/Plug-Ins/Components/ValhallaSupermassive.component").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    made = Rust()
    yield made
    made.close()


def imported(rust: Rust, als: Path, work: Path) -> dict[str, Any]:
    """Imported by both, to the same files. Answers the project's data."""
    ours, theirs = python(lambda: importer.from_als(als, work / "py").data), rust("import", als=als, to=work / "rs")
    assert ("no" in ours) == ("no" in theirs), (ours, theirs)
    if "ok" in ours:
        assert files(work / "py") == files(work / "rs")
    return ours.get("ok", {})


@pytest.mark.parametrize("odd", [0.0, 0.03])
def test_a_set_is_read_to_the_same_files(rust: Rust, tmp_path: Path, odd: float) -> None:
    kinds = set()
    for seed in range(30):
        als = made_up_sets.write(tmp_path / f"{seed}.als", seed, odd)
        data = imported(rust, als, tmp_path / str(seed))
        kinds |= {d["kind"] for t in data.get("tracks", []) for d in t["devices"]}
    assert {"live", "vst2", "vst3", "pass"} <= kinds


@pytest.mark.parametrize("name", ["L12-automation", "example-140"])
def test_a_set_that_live_saved_is_read_to_the_same_files(rust: Rust, tmp_path: Path, name: str) -> None:
    assert imported(rust, REPO / "audio/mlab/calibration/fixtures" / f"{name}.als", tmp_path)["tracks"]


@pytest.mark.parametrize("first", [100, 200, 300, 400])
def test_edits_plans_and_stand_ins_are_the_same(rust: Rust, tmp_path: Path, first: int) -> None:
    sf.write(tmp_path / "ramp.wav", np.linspace(0.1, 0.9, 30000, dtype=np.float32), 44100, subtype="FLOAT")
    for seed in range(first, first + 5):
        (tmp_path / str(seed)).mkdir()
        (tmp_path / str(seed) / "ramp.wav").symlink_to(tmp_path / "ramp.wav")
        assert differences(rust, seed, tmp_path / str(seed)) == []
