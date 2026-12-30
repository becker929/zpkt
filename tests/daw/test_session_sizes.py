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
    args = argparse.Namespace(
        rig={"ZPKT_DATA_DIR": "/mine"}, file=Path("f"), project="Song", only=None, quiet=5.0, tmp=None, names=None
    )
    assert sizes.run("goals", "heard", args, frozenset({"knobs"}), 1.0, tmp_path / "none.json") == ("", 0.0312, [])
    assert (seen["ZPKT_DATA_DIR"], seen["ZPKT_DAW_CHAT_TELLS"], seen["project"]) == (
        "/mine",
        "here,knobs,sounds",
        "Song",
    )


def test_a_run_that_says_nothing_of_its_cost_counts_as_dear(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    file, said = tmp_path / "off.json", (1, "Traceback\n")

    def fake(argv: list[str], **_more: Any) -> subprocess.CompletedProcess[str]:
        assert not file.exists()  # of an earlier test
        file.write_text('[{"name": "one", "steps": []}]')
        return subprocess.CompletedProcess(argv, *said)

    monkeypatch.setattr(subprocess, "run", fake)
    args = argparse.Namespace(rig={}, file=Path("f"), project=None, only=None, quiet=5.0, tmp=None, names=None)
    file.write_text("old")
    run = lambda: sizes.run("replay", "off", args, frozenset(), 1.0, file)  # noqa: E731
    kept = [{"name": "one", "steps": []}]
    assert run() == ("a run ended with 1", sizes.ONE_RUN, kept)
    said = (1, "BROKEN OFF by an error\n$0.0410, 9 s in all\n")
    assert run() == ("a run ended with 1", 0.041, kept)
    said = (0, "Stopped: only 3.0 GB are free on the disk of /x, and a run needs 6\n$0.0200\n")
    assert run() == ("GB are free on the disk", 0.02, kept)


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


@pytest.mark.parametrize("no_goals", [False, True])
def test_a_replay_counts_without_its_goals(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], no_goals: bool
) -> None:
    """The second replay of the widest view was paid for on December 29, and its table left it out: no time was left for goals."""
    ran = list[str]()

    def run(what: str, size: str, *_more: Any) -> tuple[str, float, Any]:
        ran.append(what)
        steps = [{"id": "1", "say": "hats off", "verdict": "right", "seconds": {}}]
        return ("a run ended with 1", 0.0, []) if what == "goals" else ("", 0.05, [{"name": "one", "steps": steps}])

    monkeypatch.setattr(sizes, "measured", lambda *_a: {"off": (2694, 0.0)})
    monkeypatch.setattr(sizes, "run", run)
    argv = ["x", "--ask", "--times", "1", "--out", str(tmp_path), *(["--no-goals"] if no_goals else [])]
    monkeypatch.setattr("sys.argv", argv)
    assert sizes.main() == (0 if no_goals else 1)
    assert (
        "| off | 1 of 1 | 1 of 1 | 0 of 0 |" in capsys.readouterr().out and ran == ["replay", "goals"][: 2 - no_goals]
    )
