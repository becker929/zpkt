"""zpkt.daw.plan: what a render of the song asks for."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import cli, plan, render, runs, substitute
from zpkt.daw.model import MAIN_ID, Project

RATE = 44100


def track(number: int, name: str, sound: Path | None = None, **more: Any) -> dict[str, Any]:
    clip = {"kind": "audio", "file": str(sound), "gain": 1 / number, "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True,
            "warped": False, "loop": False, "from_s": 0.0, "to_s": 1.0, "start": 0.0, "end": 2.0}  # fmt: skip
    return {
        "id": number, "name": name, "kind": "audio", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True,
        "sends": [], "flags": [], "clips": [clip] if sound else [], "devices": [live()], "xml": name, **more,
    }  # fmt: skip


def live(**more: Any) -> dict[str, Any]:
    return {"index": 0, "kind": "live", "name": "Reverb", "tag": "Reverb", "on": True, "automated": False, "xml": "r",
            **more}  # fmt: skip


@pytest.fixture
def song(tmp_path: Path) -> Project:
    sound = tmp_path / "noise.wav"
    sf.write(sound, np.zeros((RATE, 2)), RATE, subtype="FLOAT")
    project = Project.new(tmp_path / "song", "song", 120.0)
    project.data["tracks"] = [
        track(1, "drums", kind="group"),
        track(2, "kick", sound, out="group", group=1),
        track(3, "old kick", sound, out="group", group=1, on=False),
        track(4, "down", sound, volume=0.0),
        track(5, "drawn up", sound, volume=0.0, moves={"volume": [[0.0, 0.0], [1.0, 1.0]]}),
        track(6, "empty group", kind="group"),
        track(7, "nowhere", sound, out="none"),
        track(8, "to a silent bus", sound, out="track:9"),
        track(9, "silent bus", on=False),
        track(10, "trigger", sound, out="none"),
        track(11, "sender", sound, volume=0.0, sends=[1.0, 0.0]),
        track(12, "pumped", sound, devices=[live(key={"track": 10, "tap": "Post FX"})]),
        track(13, "A", kind="return", pre=True),
        track(14, "B", kind="return"),
        track(MAIN_ID, "Main", kind="main", out="none"),
    ]
    return project


def test_only_what_is_heard_counts(song: Project) -> None:
    needed = {t["name"] for t in song.tracks if t["id"] in plan.heard(song)}
    assert needed == {"drums", "kick", "drawn up", "trigger", "sender", "pumped", "A", "Main"}

    one = render.Render(song, rate=RATE)  # and those are the tracks that a render has jobs for
    goal = one.post(song.track("Main"))
    assert goal is not None
    assert {one.jobs[fp]["track_name"] for fp in one.needed([goal])} == needed

    cover = plan.coverage(song)
    assert (cover["totals"]["sounding"], cover["totals"]["tracks"], cover["totals"]["live_stages"]) == (8, 15, 8)
    assert cover["live_devices"] == {"Reverb": 8}
    assert [row["name"] for row in cover["tracks"] if not row["heard"]][:2] == ["old kick", "down"]


def test_the_plan_says_what_is_left_with_the_stand_ins(
    song: Project, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(runs, "find", lambda _name: song)

    def plan_says(*asked: str) -> str:
        with pytest.raises(SystemExit) as end:
            cli.main(["plan", *asked])
        assert not end.value.code
        return capsys.readouterr().out

    said = plan_says("song")
    assert "heard: 8 of 15 tracks. 0 of their 8 devices are ours; 8 stages are missing" in said
    assert "not counted: 7 tracks (7 stages missing there): old kick, down, empty group, nowhere" in said
    assert "need a stand-in: Reverb x8" in said and "stand-ins are in place" not in said  # it has none

    def stood_in(project: Project) -> Project:
        for one in project.data["tracks"]:
            one["devices"] = []  # nothing listens to the trigger any more
        return project

    monkeypatch.setattr(
        substitute, "applied", lambda project, _log: stood_in(Project(project.dir, copy.deepcopy(project.data)))
    )
    for asked in ([], ["--substitutes"]):  # the older word for what is the default now
        said = plan_says("song", *asked)
        assert "0 stages are missing; 7 of the tracks are whole" in said and "need a stand-in: none" in said
        assert "stand-ins are in place" in said
    assert "8 stages are missing" in plan_says("song", "--no-substitutes")
