"""Building a song from a spec, step by step through the bus (zpkt.app.songbuild, becker929/zpkt#234)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from zpkt.app import effects, songbuild, songs

PATTERN = {"bars": 1, "steps_per_bar": 16, "rows": [{"pitch": 36, "name": "Kick", "steps": [100, 0, 0, 0] * 4}]}
LINE = {"bars": 1, "steps": [41] + [None] * 15}


def spec(**over: Any) -> dict[str, Any]:
    s = {
        "id": "r1-s01",
        "tempo": 124,
        "bars": 8,
        "tracks": [
            {"name": "Drums", "kit": "909 Core Kit", "patterns": [{"bar": 1, "pattern": PATTERN, "repeat": [2, 3]}]},
            {
                "name": "Bass",
                "instrument": "Serum 2",
                "preset": "BA - 303 Punchier",
                "lines": [{"bar": 1, "line": LINE, "transpose": [0, 0, 0, 1]}],
            },
        ],
        "automation": [{"track": "Bass", "device": "Serum 2", "param": "x", "bars": [5, 8], "points": [[0, 0.5]]}],
        "bounce": {"stems": ["Bass"]},
    }
    s.update(over)
    return s


def test_a_good_spec_has_no_problems_and_names_its_song() -> None:
    assert songbuild.check(spec()) == []
    assert songbuild.song_name(spec()) == "song_mossy_r1_s01"


@pytest.mark.parametrize("ident", ["r1-s01", "a", "a--b-", "7", "x" * 32, "a-" * 16])
def test_the_spec_names_the_song_as_the_app_does(ident: str) -> None:
    """The engine names a song without the app (zpkt.engine.spec), and the app names the set it makes for the title
    the builder sends. The two must agree, or the builder edits and bounces a set that is not there."""
    assert songbuild.check(spec(id=ident)) == []
    assert songbuild.song_name(spec(id=ident)) == songs.file_name(f"mossy {ident}")
    assert songbuild.song_name(spec(id=ident)).startswith(effects.OWN_SONG_PREFIX)


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"id": "R1 S01"}, "'id'"),
        ({"tempo": 10}, "'tempo'"),
        ({"bars": 0}, "'bars'"),
        ({"tracks": []}, "'tracks'"),
        ({"tracks": [{"name": "mon A", "kit": "x"}]}, "mon "),
        ({"tracks": [{"name": "A", "kit": "x", "instrument": "y"}]}, "one of them"),
        ({"tracks": [{"name": "A", "kit": "x", "preset": "p"}]}, "Serum 2"),
        ({"bounce": {"stems": ["Nobody"]}}, "stems"),
        ({"automation": [{"track": "Nobody"}]}, "automation 1"),
    ],
)
def test_a_bad_spec_says_what_is_wrong(change: dict[str, Any], says: str) -> None:
    assert any(says in p for p in songbuild.check(spec(**change)))


def test_the_build_asks_the_bus_step_by_step_edits_the_file_reloads_and_bounces(tmp_path: Path) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []
    wav = tmp_path / "bounce.wav"
    wav.write_bytes(b"RIFF")

    def submit(kind: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        asked.append((kind, args))
        if kind == "render.bounce":
            return 200, {"ok": True, "files": [{"what": "mix", "file": str(wav)}]}
        return 200, {"ok": True}

    edited: list[str] = []
    out = tmp_path / "out"
    out.mkdir()
    data = songbuild.build(spec(), submit, out, edit_file=lambda name, s: edited.append(name) or ["edited"])
    kinds = [k for k, _ in asked]
    assert kinds == [
        "song.new",
        "tempo.set",
        "steps.new_track",
        "steps.write",
        "steps.paint",
        "steps.new_track",
        "steps.line",
        "song.save",
        "song.reload",
        "render.bounce",
        "render.bounce",
    ]
    assert asked[0][1] == {"title": "mossy r1-s01"} and edited == ["song_mossy_r1_s01"]
    assert asked[4][1] == {"track": "Drums", "from_bar": 1, "bars": 1, "to": [2, 3]}
    assert asked[-1][1]["what"] == "Bass" and asked[-2][1]["what"] == "mix"
    assert data["ok"] is True and (out / "bounce.wav").exists()
    log = json.loads((out / "build.json").read_text())
    assert len(log["steps"]) == 11 and log["file_edits"] == ["edited"]


def test_the_build_stops_at_the_first_refusal_and_says_where(tmp_path: Path) -> None:
    def submit(kind: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return (423, {"error": "Live has 1 dialog(s) open"}) if kind == "steps.new_track" else (200, {"ok": True})

    with pytest.raises(songbuild.BuildFailed, match=r"steps\.new_track answered 423"):
        songbuild.build(spec(), submit, tmp_path)
    log = json.loads((tmp_path / "build.json").read_text())
    assert log["ok"] is False and log["failed_at"] == "steps.new_track" and "dialog" in log["error"]
    assert [s["kind"] for s in log["steps"]] == ["song.new", "tempo.set", "steps.new_track"]
