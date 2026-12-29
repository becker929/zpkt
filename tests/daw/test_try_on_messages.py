"""scripts/try_on_messages.py: the day's messages, what a model makes of them, and a page. All of it is invented."""

from __future__ import annotations

import contextlib
import json
import stat
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from scripts import try_on_messages as t

from zpkt.daw import cli, say, shadow
from zpkt.daw.model import Project

from .test_planlog import T0, run, says, song

__all__ = ["song"]
DAY = datetime.fromtimestamp(T0).date()


def answers(said: list[Any], _form: dict[str, Any]) -> str:
    words = said[-1]["content"]
    if "hats" in words:
        return json.dumps({"edits": [{"do": "level", "track": "Hats", "by": -3}]})
    return json.dumps({"edits": [{"do": "ask", "for": "track", "part": words}]})


@pytest.fixture
def day(song: Project, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setattr(shadow, "WAIT_S", 30.0)
    says('hats down 3 dB & "please"', "m1", 1)
    run("set", "asks", "Hats.volume=-7.5dB", "--prompt", "lower the hats by 3 dB")
    says("why is the deploy script red", "m2", 2)
    return song


def test_a_logged_message_is_tried_on_the_song_as_it_was(day: Project) -> None:
    rows, _counts = t.gathered(DAY, Path.home())
    assert [r["words"] for r in rows] == ['hats down 3 dB & "please"'] and rows[0]["as it was"]
    got = t.tried(rows[0], answers)
    assert len(got["makes"]) == 1 and not got["refused"] and got["same"] is True


@pytest.mark.parametrize("program", ["zpkt", "zpkt-python", "zpkt-rust"])
def test_a_message_that_the_log_missed_comes_from_the_transcript(day: Project, program: str) -> None:
    says("clap 2 dB louder", "n1", 60, "another-session")
    file = Path.home() / ".claude/projects/-Users-me-zpkt/another-session.jsonl"
    call = {
        "type": "tool_use",
        "id": "c1",
        "name": "Bash",
        "input": {"command": f"{program} daw set asks 'Clap.volume=+2dB'"},
    }
    row = {"type": "assistant", "timestamp": T0 + 61, "message": {"content": [call]}}
    with file.open("a") as f:
        f.write(json.dumps(row, separators=(",", ":")) + "\n")
    says("why does the zpkt deploy script fail", "n2", 200, "another-session")
    rows, counts = t.gathered(DAY, Path.home())
    assert [r["words"] for r in rows][1:] == ["clap 2 dB louder"] and not rows[1]["as it was"]
    assert counts["left out: about something else"] == 1 and counts["to try"] == 2
    got = t.tried(rows[1], answers)
    assert got["open"] and not got["makes"] and "clap" in t.page([got], DAY)


def test_the_day_before_has_nothing(day: Project) -> None:
    assert not t.gathered(DAY.replace(year=DAY.year - 1), Path.home())[0]


def test_the_page_is_private_and_nothing_is_printed_of_a_message(
    day: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextlib.contextmanager
    def server(_model: Path) -> Iterator[Any]:
        yield SimpleNamespace(url="")

    monkeypatch.setattr(t, "planner", server)
    monkeypatch.setattr(say, "served", lambda *_a, **_k: answers)
    file, before = tmp_path / "out" / "day.html", (day.dir / "project.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["x", "m.gguf", "--day", str(DAY), "--page", str(file)])
    capsys.readouterr()
    t.main()
    said, made = capsys.readouterr().out.lower(), file.read_text()
    assert "hats" not in said and "asks" not in said and "please" not in said
    assert "3 dB &amp; &quot;please&quot;" in made and "None of this was applied" in made
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert (day.dir / "project.json").read_bytes() == before


assert cli
