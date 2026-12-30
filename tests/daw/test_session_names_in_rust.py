"""A song with old versions gets new names, and the sessions that were typed before that are replayed on it. Only the program in
Rust can rename and delete tracks."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from scripts import session_names, session_sizes, sessions

from zpkt.ableton_live import config
from zpkt.daw import edits, versions
from zpkt.daw.model import Project

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")
DATA = Path(sessions.FILE).parent
FILE, TABLE = DATA / "hw003-dec29.json", DATA / "hw003-names.json"


@pytest.fixture
def renamed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """HW003 in tones with the versions 1 to 5, and then the new names."""
    for name, value in {"ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_PROGRAM": PROGRAM, "ZPKT_DAW_RUST": "on",
                        "ZPKT_DAW_CHAT": "true", "ZPKT_EDIT_MODEL_SHADOW": "false", "ZPKT_DAW_KEEP": "on",
                        "ZPKT_DAW_CHAT_DOLLARS": "0", "ZPKT_DAW_CHAT_OFFLINE": "", "ZPKT_DAW_CHAT_PROGRAM": ""}.items():  # fmt: skip
        monkeypatch.setenv(name, value)  # those that a run sets too, so that they are as before after it
    config.rig.cache_clear()
    held = json.loads(FILE.read_text())
    song = sessions.made_up(tmp_path, held["song"])
    lines = {str(step["open"]): step["lines"] for row in held["sessions"] for step in row["steps"] if "open" in step}
    for n in range(1, 6):
        one = edits.apply(song, lines.get(str(n), [f"Click.volume=-{n}dB"]))
        one.save()
        assert versions.save(one)["n"] == n
    return song, lambda: edits.apply(song, session_names.of_file(TABLE).lines(song)).save()


def test_old_sessions_run_on_a_song_with_new_names(renamed: Any, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    song, rename = renamed
    asked = ["--file", str(FILE), "--project", song.data["name"], "--names", str(TABLE), "--quiet", "0"]
    data = os.environ["ZPKT_DATA_DIR"]
    assert sessions.main(["replay", "--right", *asked]) == 2 and "still has its old names" in capsys.readouterr().out
    monkeypatch.setenv("ZPKT_DATA_DIR", data)
    config.rig.cache_clear()
    rename()
    was = (song.dir / "project.json").read_bytes()
    assert "Kick mid" in {track["name"] for track in Project.load(song.dir).tracks}
    assert sessions.main(["replay", "--right", "--only", "the hats", *asked]) == 0
    out = capsys.readouterr().out
    assert "1 of 1 messages right" in out and "Offbeat hat" in out and "perc" not in out, out
    assert (song.dir / "project.json").read_bytes() == was

    monkeypatch.setenv("ZPKT_DATA_DIR", data)
    config.rig.cache_clear()
    seen = list[Any]()
    monkeypatch.setattr(session_sizes, "one_kick", lambda _rows, names: bool(seen.append(names)) or True)
    monkeypatch.setattr("sys.argv", ["sizes", *asked, "--kick", "Fills 4,Atmosphere 1", "--sizes", "heard"])
    assert session_sizes.main() == 0 and seen == [["Kick mid", "Kick low"]]
