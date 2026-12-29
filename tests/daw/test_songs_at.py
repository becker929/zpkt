"""zpkt.daw.songs_at: which song was worked on at a time, from files that are made up here."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import pytest

from zpkt.ableton_live import config
from zpkt.daw import songs_at


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("sets", "prefs", "rig-data"):
        (tmp_path / name).mkdir(exist_ok=True)
    monkeypatch.setenv("ZPKT_SETS_DIR", str(tmp_path / "sets"))
    monkeypatch.setenv("ZPKT_LIVE_PREFS_DIR", str(tmp_path / "prefs"))
    config.rig.cache_clear()
    return tmp_path


def at(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def test_every_kind_of_file_says_its_song_and_time(machine: Path) -> None:
    sets = machine / "sets"
    (sets / "changes").mkdir()
    (sets / "changes/AB001.jsonl").write_text('{"n": 1, "at": "2026-11-01 10:00:00", "key": "x"}\nbroken\n')
    (sets / "Backup").mkdir()
    (sets / "Backup/AB002 v1 [2026-11-02 101500].als").touch()
    (sets / "Backup/odd.als").touch()
    (sets / "AB003.als").touch()
    os.utime(sets / "AB003.als", (at("2026-11-03T10:00:00"),) * 2)
    (sets / "tmp_try.als").touch()
    with sqlite3.connect(machine / "rig-data/audio-log.sqlite") as db:
        db.execute("CREATE TABLE readings (at REAL, set_name TEXT)")
        db.execute("INSERT INTO readings VALUES (?, 'AB004')", (at("2026-11-04T10:00:00"),))
    (machine / "p/runs").mkdir(parents=True)
    (machine / "p/project.json").write_text("{}")
    (machine / "p/runs/1.json").write_text(json.dumps({"began": at("2026-11-05T10:00:00")}))
    (machine / "p/runs/2.json").write_text("[")
    (machine / "rig-data/daw").mkdir(exist_ok=True)
    (machine / "rig-data/daw/projects.json").write_text(json.dumps({"song_AB005_drums": str(machine / "p")}))
    (machine / "prefs/Log.txt").write_text(
        '2026-11-06T10:00:00.123: info: Loading "/Users/me/sets/AB006 final.als"\n2026-11-06T10:00:01: info: ready\n'
    )
    known = songs_at.all_of_them()
    assert [song for _t, song, _how in known] == ["ab001", "ab002", "ab003", "ab004", "ab005", "ab006"]
    assert songs_at.near(known, at("2026-11-02T10:40:00")) == ("ab002", "a save in Live near that time")
    assert songs_at.near(known, at("2026-11-02T09:00:00")) == ("", "") == songs_at.near(known, 0)


def test_two_songs_at_once_are_none(machine: Path) -> None:
    now = time.time()
    known = [(now - 60, "ab001", "a render"), (now - 30, "ab002", "a render")]
    assert songs_at.near(known, now) == ("", "")
    assert songs_at.near(known[:1], now)[0] == "ab001"
