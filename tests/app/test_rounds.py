"""zpkt.app.rounds without Live: a round's files, the hidden reveal, the pick."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from zpkt.app import rounds
from zpkt.app.bus import BadRequest, Command


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(rounds.projects, "step_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(rounds, "notify", lambda *a, **k: None)
    return SimpleNamespace(settings=SimpleNamespace(set_name="song_test"))


def run(fn: Any, desk: Any, **args: Any) -> dict[str, Any]:
    code, body = fn(desk, Command(kind="x", args=args))
    assert code == 200, body
    return body


VERSIONS = {"A": {"reveal": "as it was"}, "B": {"reveal": "warped to the bar", "changed": "warp"}}


def test_new_read_pick(desk: Any) -> None:
    made = run(rounds.new, desk, question="Which voice sits?", bars=[1, 4], versions=VERSIONS, focus=["Voices 1"])
    assert made["n"] == 0
    shown = run(rounds.read, desk)["round"]
    assert shown["state"] == "building" and "reveal" not in shown["versions"]["B"]
    with pytest.raises(BadRequest):
        run(rounds.ready, desk, n=0)  # no takes yet
    for k in "AB":
        (rounds.folder("song_test", 0) / k).mkdir(parents=True)
        (rounds.folder("song_test", 0) / k / "take.json").write_text("{}")
    run(rounds.ready, desk, n=0)
    with pytest.raises(BadRequest):
        run(rounds.verdict, desk, n=0, pick="C")
    run(rounds.verdict, desk, n=0, pick="B", why="on the grid")
    after = run(rounds.read, desk)
    assert after["round"]["versions"]["B"]["reveal"] == "warped to the bar"
    assert after["rounds"][0] == {
        "n": 0,
        "question": "Which voice sits?",
        "state": "picked",
        "pick": "B",
        "why": "on the grid",
        "reveal": "warped to the bar",
    }
    assert run(rounds.new, desk, question="next", bars=[1, 1], versions=VERSIONS)["n"] == 1


def test_bad_rounds(desk: Any) -> None:
    for bad in (
        {"question": "", "bars": [1, 2], "versions": VERSIONS},
        {"question": "q", "bars": [0, 2], "versions": VERSIONS},
        {"question": "q", "bars": [1, 2], "versions": {"B": {"reveal": "x"}, "A": {"reveal": "y"}}},
        {"question": "q", "bars": [1, 2], "versions": {}},
        {"question": "q", "bars": [1, 2], "versions": VERSIONS, "focus": ["../x"]},
    ):
        with pytest.raises(BadRequest):
            run(rounds.new, desk, **bad)


def test_audio_file_stays_in_its_round(desk: Any) -> None:
    f = rounds.folder("song_test", 3) / "A" / "mix.wav"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"RIFF")
    assert rounds.audio_file("song_test", "003/A/mix.wav") == f
    last = rounds.folder("song_test", 3) / rounds.KEYS[-1] / "mix.wav"
    last.parent.mkdir(parents=True)
    last.write_bytes(b"RIFF")
    assert rounds.audio_file("song_test", f"003/{rounds.KEYS[-1]}/mix.wav") == last  # every key a round may have
    for bad in ("003/A/../A/mix.wav", "3/A/mix.wav", "003/J/mix.wav", "003/A/take.json"):
        assert rounds.audio_file("song_test", bad) is None


def test_the_phone_hears_what_a_round_asks_and_what_to_do(desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[tuple[Any, ...]] = []
    monkeypatch.setattr(rounds, "notify", lambda *a: said.append(a))
    n = rounds.create("song_test", {"question": "Which kick?", "bars": [1, 4], "versions": VERSIONS})["n"]
    for key in "AB":
        (rounds.folder("song_test", n) / key).mkdir(parents=True, exist_ok=True)
        (rounds.folder("song_test", n) / key / "take.json").write_text("{}")
    rounds.make_ready("song_test", n, "https://example.test/rounds/")
    rounds.make_ready("song_test", n)
    assert said[0][:2] == (f"zpkt: round {n} is ready to hear", "Which kick?\nTap to listen and pick one.")
    assert "Tap" not in said[1][1]  # no link, nothing to tap


def test_a_round_of_files_rendered_elsewhere_plays_and_is_picked_like_any_other(desk: Any, tmp_path: Path) -> None:
    import numpy as np
    import soundfile as sf

    made = rounds.create("song_test", {"question": "Which kick?", "bars": [1, 4], "versions": VERSIONS})
    for i, key in enumerate("AB"):
        src = tmp_path / f"{key}.wav"
        sf.write(src, np.full((4410, 2), 0.1 * (i + 1), dtype=np.float32), 44100, subtype="FLOAT")
        took = rounds.take_file("song_test", made["n"], key, {"mix": src}, {"substitute": ["D"]})
        assert took["files"]["mix"]["seconds"] == 0.1
    with pytest.raises(BadRequest):
        rounds.take_file("song_test", made["n"], "C", {"mix": src})  # not one of its versions
    with pytest.raises(BadRequest):
        rounds.take_file("song_test", made["n"], "A", {})  # the mix is what a version is
    rounds.make_ready("song_test", made["n"])
    assert rounds.audio_file("song_test", "000/B/mix.wav") is not None
    assert rounds.audio_file("song_test", "000/B/mix.flac") is not None
    assert rounds.read_json(rounds.folder("song_test", 0) / "B" / "take.json")["substitute"] == ["D"]
    assert run(rounds.verdict, desk, n=0, pick="B")["round"]["versions"]["B"]["reveal"] == "warped to the bar"
    with pytest.raises(BadRequest):
        run(rounds.restore, desk, n=0, key="B")  # no set of Live's was saved for it
