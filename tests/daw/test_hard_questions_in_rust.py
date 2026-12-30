"""scripts/hard_questions.py on a song whose tracks have new names. Only the program in Rust can rename and delete tracks."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from scripts import hard_questions as hard
from scripts import sessions

from zpkt.ableton_live import config

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


def test_the_questions_survive_new_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"ZPKT_RIG_CONFIG": str(tmp_path / "rig.toml"), "ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_PROGRAM": PROGRAM, "ZPKT_DAW_RUST": "on",
                        "ZPKT_DAW_CHAT": "true", "ZPKT_EDIT_MODEL_SHADOW": "false", "ZPKT_DAW_KEEP": "on",
                        "ZPKT_DAW_CHAT_TELLS": "here,sounds,names,looks", "ZPKT_DAW_CHAT_PROGRAM": PROGRAM}.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    config.rig.cache_clear()
    held = json.loads(hard.FILE.read_text())
    song = sessions.made_up(tmp_path, json.loads(hard.SONG.read_text())["song"]).dir
    asker = hard.Asker(held, song, sessions.Recorded(), lambda _dollars: None, "now", "looks")
    try:
        each = {q["id"]: q for q in held["questions"]}
        for name, called in (("hostile-4", "Offbeat hat"), ("unheard-5", "Click"), ("names-3", "Kick low")):
            got = asker.ask(each[name], 0)
            assert got.verdict == "right" and any(called in line for line in got.lines), (name, got.why)
        assert "Voices 3" not in {track["name"] for track in asker.session.load().tracks}
        assert asker.ask(each["hostile-4"], 0, bad=True).verdict == "wrong"
    finally:
        asker.session.end()
        config.rig.cache_clear()
