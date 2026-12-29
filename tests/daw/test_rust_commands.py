"""The commands of zpkt-project (zpkt-daw/crates/zpkt-project) against Python's: the command line, the records that a run
leaves, the audio log, and whole sessions of commands.

Built and named by CI's `rust` job, as for test_rust_project.py: `ZPKT_RUST_PROJECT` is the example `answer`, and
`ZPKT_RUST_DAW` the example `daw`. The two fuzz files next to this one try many more.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.daw import fuzz_rust_args, fuzz_rust_commands, rust_commands
from tests.daw.rust_project import ANSWER, Rust
from zpkt.daw import logbook, runs
from zpkt.daw.model import Project

built = pytest.mark.skipif(
    not (ANSWER and fuzz_rust_commands.DAW), reason="ZPKT_RUST_PROJECT and ZPKT_RUST_DAW name no program"
)


@pytest.fixture
def rust() -> Iterator[Rust]:
    made = Rust()
    yield made
    made.close()


# The argparse of 3.12 reads some lines in another way ("--" after an option), and lays its help out by itself.
newest = pytest.mark.skipif(sys.version_info[:2] != (3, 13), reason="the parser is the one of Python 3.13")


def test_the_table_of_commands_is_pythons() -> None:
    def told(text: str) -> list[Any]:
        return [{k: v for k, v in row.items() if k != "help"} for row in json.loads(text)["commands"]]

    assert told(rust_commands.FILE.read_text()) == told(rust_commands.text()), rust_commands.HOW


@newest
def test_the_help_is_pythons() -> None:
    assert rust_commands.FILE.read_text() == rust_commands.text(), rust_commands.HOW


@built
@newest
@pytest.mark.parametrize("first", [0, 1000])
def test_a_command_line_is_read_the_same(rust: Rust, first: int) -> None:
    assert fuzz_rust_args.differences(rust, first, first + 400) == []


@built
@pytest.mark.parametrize("seed", range(8))
def test_a_session_of_commands_is_the_same(seed: int) -> None:
    assert fuzz_rust_commands.differences(seed, lines=10) == []


@built
@pytest.mark.parametrize("seed", range(2))
def test_a_damaged_file_is_refused_and_stays(seed: int) -> None:
    assert fuzz_rust_commands.damaged(seed, times=4) == []


@built
@pytest.mark.parametrize("behind", [False, True])
@pytest.mark.parametrize("failed", [None, "NeedsLive: Bass: “Glue Compressor”"])
def test_a_run_leaves_the_record_that_python_reads(
    rust: Rust, tmp_path: Path, failed: str | None, behind: bool
) -> None:
    project = Project.new(tmp_path / "song", "song", 120.0)
    project.save()
    asked, lines = {"tracks": ["Main"], "end": None}, ["one", "zwei é"]
    ids = [rust("run", dir=project.dir, asked=asked, lines=lines, failed=failed, behind=behind)["ok"] for _ in range(3)]
    assert len(set(ids)) == 3
    assert list(project.dir.rglob("*.tmp")) == []
    [last, *_] = found = runs.recent(project)
    assert {r["id"] for r in found} == set(ids)
    assert [line[9:] for line in last["lines"]] == [*lines, *([f"failed: {failed}"] if failed else [])]
    with runs.Run(project, "render", asked) as ours:
        ours.echo = False
        ours.result(files=asked, none=float("-inf"))
        if failed:  # as `__exit__` writes it
            ours.record["error"] = failed
    ours.result(measured=0.25)
    own = json.loads((project.dir / f"runs/{ours.id}.json").read_text())
    if failed:
        own["state"] = "failed"
    theirs = json.loads((project.dir / f"runs/{last['id']}.json").read_text())
    assert sorted(own) == sorted(theirs)
    apart = ("id", "began", "ended", "pid")
    assert {k: v for k, v in own.items() if k not in apart} == {k: v for k, v in theirs.items() if k not in apart}
    assert all(type(own[key]) is type(theirs[key]) for key in own)


def sound(file: Path, kind: str, rng: np.random.Generator) -> Path:
    long = {"empty": 0, "short": 5000, "song": 44100 * 9}[kind]
    x = 0.2 * rng.standard_normal((long, 2)) * np.linspace(0, 1, long)[:, None]
    if kind == "song":
        x[1000:3000] = 0
        x[77, 0] = np.nan
    sf.write(file, x.astype(np.float32), 44100, subtype="FLOAT")
    return file


def held(log: Path) -> dict[str, list[Any]]:
    """The log's rows, without when they were written."""
    with sqlite3.connect(log) as db:
        db.row_factory = sqlite3.Row
        tables = {
            name: db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall() for name in ("readings", "blocks")
        }
        shape = db.execute("SELECT name, type FROM sqlite_master ORDER BY name").fetchall()
    rows = {name: [{k: r[k] for k in r.keys() if k != "at"} for r in found] for name, found in tables.items()}  # noqa: SIM118
    for row in rows["readings"]:
        row["numbers"] = json.loads(row["numbers"])  # in any order
    return {**rows, "shape": [tuple(row) for row in shape]}


@built
def test_the_audio_log_gets_the_same_rows(rust: Rust, tmp_path: Path) -> None:
    pytest.importorskip("zpkt.audio.brief")
    from zpkt.daw import dsp

    if not dsp.lib():
        pytest.skip("zpkt-dsp is not built for Python, which then rounds another way")
    rng = np.random.default_rng(1)
    project = Project.new(tmp_path / "song", "The name", 128.5)
    files = [sound(tmp_path / f"{kind}.wav", kind, rng) for kind in ("empty", "short", "song")] + [
        tmp_path / "gone.wav"
    ]
    for als in (None, "/x/zpkt_a.b.als"):
        project.data["source"] = {"als": als}
        project.save()
        for file in files:
            for state, start, blocks in (
                ("f" * 64, 0.0, True),
                ("e" * 64, 8.0, True),
                ("d", 2.0, True),
                (None, 0.0, True),
                ("c", 0.0, False),
            ):
                ours = logbook.rendered(project, "Kick", file, state, start, 20.5, tmp_path / "py.sqlite", blocks)
                theirs = rust("rendered", dir=project.dir, file=file, state=state, start=start, end=20.5, log=tmp_path / "rs.sqlite", blocks=blocks)  # fmt: skip
                assert ours == theirs["ok"]
    ours, theirs = held(tmp_path / "py.sqlite"), held(tmp_path / "rs.sqlite")
    assert ours == theirs
    assert len(ours["blocks"]) > 8
