"""`zpkt daw round`: a round whose versions are files, made, kept, announced and read from the command line."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt import cli
from zpkt.app import rounds


@pytest.fixture
def said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """The set's files in a folder of the test's own; the phone notifications that would have gone out."""
    sent: list[tuple[Any, ...]] = []

    def notify(*a: Any) -> threading.Thread:
        thread = threading.Thread(target=lambda: sent.append(a))
        thread.start()
        return thread

    monkeypatch.setattr(rounds.projects, "step_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(rounds, "notify", notify)
    return sent


def zpkt(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[Any, str, str]:
    monkeypatch.setattr(sys, "argv", ["zpkt", *argv])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    out = capsys.readouterr()
    return stop.value.code, out.out, out.err


def test_a_round_from_new_to_read(
    tmp_path: Path,
    said: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec, mix, how = tmp_path / "spec.json", tmp_path / "mix.wav", tmp_path / "how.json"
    spec.write_text(json.dumps({"question": "Which kick?", "bars": [1, 2], "versions": {"A": {"reveal": "as it was"}}}))
    sf.write(str(mix), np.zeros((4410, 2)), 44100)
    how.write_text(json.dumps({"edits": ["Kick.volume=-6dB"]}))

    code, out, _ = zpkt(monkeypatch, capsys, "daw", "round", "new", "song_test", str(spec))
    assert code == 0 and json.loads(out) == {"n": 0, "folder": str(tmp_path / "song_test" / "rounds" / "000")}

    code, out, _ = zpkt(
        monkeypatch, capsys, "daw", "round", "take", "song_test", "0", "A", str(mix), "--note", str(how)
    )
    kept = json.loads((tmp_path / "song_test" / "rounds" / "000" / "A" / "take.json").read_text())
    assert code == 0 and json.loads(out)["files"]["mix"]["seconds"] == 0.1
    assert kept["edits"] == ["Kick.volume=-6dB"]

    code, out, _ = zpkt(monkeypatch, capsys, "daw", "round", "ready", "song_test", "0", "--url", "https://x.test/r")
    assert code == 0 and json.loads(out) == {"n": 0, "state": "ready"}
    assert len(said) == 1 and said[0][2] == "https://x.test/r"

    code, out, _ = zpkt(monkeypatch, capsys, "daw", "round", "read", "song_test", "0")
    assert code == 0 and json.loads(out)["state"] == "ready"


def test_a_round_that_cannot_be_made_says_why_on_one_line(
    said: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = zpkt(monkeypatch, capsys, "daw", "round", "read", "song_test", "7")
    assert code == 1 and out == "" and err == "zpkt daw round: there is no round 7\n"


def test_the_help_still_lists_the_command(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = zpkt(monkeypatch, capsys, "daw", "--help")
    assert code == 0 and "a listening round of versions this engine rendered" in " ".join(out.split())
