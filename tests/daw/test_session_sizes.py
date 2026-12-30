"""scripts/session_sizes.py: the sizes, and the table of what came of them. The runs themselves are scripts/sessions.py's."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from typing import Any

import pytest
from scripts import session_sizes as sizes


def test_a_size_keeps_what_the_rig_has_on() -> None:
    base = frozenset({"knobs", "looks"})
    assert sizes.tells("off", base) == "knobs"
    assert sizes.tells("heard", base) == "here,knobs,sounds"
    assert sizes.tells("looks", base) == "here,knobs,looks,names,sounds"


def test_the_kick_has_to_be_found_whole() -> None:
    row = {"tracks": ["A", "B", "C"], "kind": "kick", "beat": "on every beat"}
    assert sizes.one_kick([{**row, "kind": "bass"}, row], ["A", "B", "C"])
    assert not sizes.one_kick([{**row, "tracks": ["A", "B"]}, {**row, "tracks": ["C"]}], ["A", "B", "C"])
    assert not sizes.one_kick([{**row, "kind": "bass"}], ["A", "B", "C"])


def test_a_run_finds_the_songs_of_the_rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The sizes are measured in a data folder of their own, and the runs after it need the person's again."""
    seen = dict[str, str]()

    def fake(argv: list[str], **more: Any) -> subprocess.CompletedProcess[str]:
        seen.update(more["env"], project=argv[argv.index("--project") + 1])
        return subprocess.CompletedProcess(argv, 0, "right\n$0.0312, 9 s in all\n")

    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("ZPKT_DATA_DIR", "/gone")
    args = argparse.Namespace(rig={"ZPKT_DATA_DIR": "/mine"}, file=Path("f"), project="Song", only=None, quiet=5.0)
    assert sizes.run("goals", "heard", args, frozenset({"knobs"}), 1.0, tmp_path / "none.json") == (0, 0.0312, [])
    assert (seen["ZPKT_DATA_DIR"], seen["ZPKT_DAW_CHAT_TELLS"], seen["project"]) == (
        "/mine",
        "here,knobs,sounds",
        "Song",
    )


def told(*verdicts: str) -> list[dict[str, Any]]:
    steps = [{"id": str(n), "say": f"message {n}", "verdict": v, "seconds": {"playing": 1.0 + n}} for n, v in enumerate(verdicts, 1)]  # fmt: skip
    return [{"name": "one", "steps": steps}]


def test_the_table_counts_and_names_what_went_wrong() -> None:
    goals = [{"name": "g", "there": True, "talked": []}]
    rows: dict[str, Any] = {
        "off": [(told("right", "wrong", "skipped"), goals, 0.08), (told("right", "wrong", "skipped"), [{**goals[0], "there": False}], 0.06)],
        "heard": [(told("right", "right", "skipped"), goals, 0.1)],
    }  # fmt: skip
    text = sizes.table(rows)
    assert "| off | 2 of 4 | 0 of 2 | 1 of 2 | 2.5 s | 3.0 s | 0.070 |" in text
    assert "| heard | 2 of 2 | 1 of 1 | 1 of 1 | 2.5 s | 2.0 s | 0.100 |" in text
    assert "| 2: message 2 | 0 of 2 | 1 of 1 |" in text and "message 1 " not in text and "message 3" not in text
