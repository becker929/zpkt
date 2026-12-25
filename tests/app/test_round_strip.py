"""zpkt.app.round_strip without Live: where the copies go, and the cut."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.app import round_strip, rounds
from zpkt.app.bus import BadRequest, Command


def got(*tracks: Any, end: float = 212.0) -> dict[str, Any]:
    return {"bar": 4.0, "tempo": 153.0, "end": end, "tracks": [list(t) for t in tracks]}


def test_plan_lays_whole_bars_past_the_last_clip() -> None:
    strip, rows = round_strip.plan(
        got(
            ["Saw", False, [[0, 32], [40, 48]]], ["Bass", False, [[2.4, 4.4], [31.4, 32.1]]], ["Mute", True, [[0, 32]]]
        ),
        [1, 8],
        ["A", "B"],
        None,
    )
    assert rows == [["Saw", [0]], ["Bass", [2.4, 31.4]]]  # the muted track is not copied, nor what is outside the bars
    assert (strip["start"], strip["length"]) == (0, 32)  # a tenth of a beat over does not add a bar
    assert strip["first"] == 216 and strip["at"] == {"A": 216, "B": 252} and strip["last"] == 288


def test_plan_takes_a_clip_whole_when_the_round_is_part_of_it() -> None:
    strip, _ = round_strip.plan(got(["Saw", False, [[0, 32]]]), [3, 4], ["A"], None)
    assert (strip["start"], strip["length"]) == (0, 32)


def test_plan_refuses() -> None:
    with pytest.raises(BadRequest):
        round_strip.plan(got(["Saw", True, [[0, 32]]]), [1, 8], ["A"], None)
    with pytest.raises(BadRequest):
        round_strip.plan(got(["Saw", False, [[0, 32]]]), [1, 8], ["A"], ["Sow"])


def test_cut_gives_each_version_its_own_bars(tmp_path: Path) -> None:
    strip, _ = round_strip.plan(got(["Saw", False, [[0, 32]]]), [3, 4], ["A", "B"], None)
    rate = 8000
    per_beat = 60 / 153 * rate
    y = np.zeros((round(72 * per_beat), 2))
    for i, key in enumerate("AB"):  # beat 8 of each copy, where the round's bars begin
        y[round((strip["at"][key] - strip["first"] + 8) * per_beat)] = 0.25 * (i + 1)
    sf.write(str(tmp_path / "all.wav"), y, rate, subtype="FLOAT")
    outs = {k: tmp_path / k / "mix.wav" for k in "AB"}
    assert round_strip.cut(tmp_path / "all.wav", outs, strip, 8, 16) == pytest.approx(8 * 60 / 153, abs=0.001)
    for i, key in enumerate("AB"):
        x, _ = sf.read(str(outs[key]))
        assert x[0, 0] == pytest.approx(0.25 * (i + 1), abs=1e-3) and np.abs(x[1:]).max() == 0
        assert outs[key].with_suffix(".flac").is_file()


def test_take_all_needs_a_strip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rounds.projects, "step_dir", lambda name: tmp_path / name)
    desk: Any = SimpleNamespace(settings=SimpleNamespace(set_name="song_test"))
    rounds.new(desk, Command(kind="x", args={"question": "q", "bars": [1, 1], "versions": {"A": {"reveal": "x"}}}))
    with pytest.raises(BadRequest, match="spread"):
        round_strip.take_all(desk, Command(kind="x", args={"n": 0}))


def test_a_clip_may_go_in_the_strip_only_while_it_is_laid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rounds.projects, "step_dir", lambda name: tmp_path / name)
    assert not round_strip.holds("song_test", 220)
    f = rounds.folder("song_test", 0) / "round.json"
    rounds.write_json(f, {"n": 0, "strip": {"first": 216.0, "last": 540.0}})
    assert round_strip.holds("song_test", 216) and not round_strip.holds("song_test", 540)
    rounds.write_json(f, {"n": 0})
    assert not round_strip.holds("song_test", 220)
