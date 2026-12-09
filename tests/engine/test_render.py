"""Rendering a spec with an engine and measuring it as Live's bounce is measured (zpkt.engine.render), end to end with
a stand-in engine, a made-up kit and no ffmpeg."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.engine import fakes
from zpkt.app import songbuild
from zpkt.engine import kits, render

KIT = "Test Core Kit"
BEAT = {
    "bars": 1,
    "steps_per_bar": 16,
    "rows": [{"pitch": 36, "steps": [100, 0, 0, 0] * 4}, {"pitch": 42, "steps": [0, 0, 80, 0] * 4}],
}
LINE = {"bars": 1, "steps": [33, None, 36, None] * 4}
SHEET = {"seconds", "lufs", "true_peak_db", "peak_db", "rms_db", "crest_db", "bands_db", "stereo", "crush"}


def spec(**over: Any) -> dict[str, Any]:
    s: dict[str, Any] = {
        "id": "e1",
        "tempo": 150,
        "bars": 2,
        "tracks": [
            {"name": "Drums", "kit": KIT, "patterns": [{"bar": 1, "pattern": BEAT, "repeat": [2]}]},
            {"name": "Bass", "instrument": "Serum 2", "preset": "BA - Fat", "lines": [{"bar": 1, "line": LINE}]},
        ],
        "automation": [
            {"track": "Bass", "device": "Serum 2", "param": "Osc A Level", "bars": [1, 2], "points": [[0, 1]]}
        ],
        "bounce": {"bars": [1, 2], "stems": ["Bass", "Drums"]},
    }
    s.update(over)
    return s


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    return fakes.library(tmp_path / "library")


def no_ffmpeg(sample: kits.Sample, dst: Path) -> None:
    raise AssertionError(f"{sample.source.name} needed no conversion")


def test_a_render_writes_the_project_samples_files_and_a_build_json_of_the_app_s_shape(
    tmp_path: Path, lib: Path
) -> None:
    out = tmp_path / "out"
    log_file = tmp_path / "audio-log.sqlite"
    data = render.render(spec(), out, fakes.engine(tmp_path), libraries=[lib], convert=no_ffmpeg, audio_log=log_file)
    saved = json.loads((out / "build.json").read_text())
    assert saved == json.loads(json.dumps(data, default=str))
    # the app path's shape: id, song, steps of {kind, args, status, reply, seconds}, files with sheets, ok
    assert saved["ok"] is True and saved["id"] == "e1" and saved["song"] == "song_mossy_e1"
    assert [s["kind"] for s in saved["steps"]] == [
        "engine.kit", "engine.project", "engine.samples", "engine.render", "engine.measure",
    ]  # fmt: skip
    assert all(set(s) == {"kind", "args", "status", "reply", "seconds"} and s["status"] == 200 for s in saved["steps"])
    assert [f["what"] for f in saved["files"]] == ["mix", "Bass", "Drums"]
    for f in saved["files"]:
        assert set(f) >= SHEET and f["bars"] == [1, 2] and (out / f["copied"]).is_file()
        assert f["seconds"] == pytest.approx(2 * 4 * 60 / 150, abs=0.01)
        assert json.loads((out / f["copied"]).with_suffix(".json").read_text())["rendered_by"] == "engine"
    # what the engine rendered, and what it could not do
    assert saved["rendered_by"] == "engine" and saved["engine"][-1].endswith("fake_engine.py")
    assert saved["tracks"] == {"Drums": "drums", "Bass": "bass"} and saved["dropped_notes"] == 0
    assert any("preset 'BA - Fat'" in s for s in saved["skipped"]) and any("Osc A Level" in s for s in saved["skipped"])
    assert saved["ignored"][0].startswith(f"{KIT}: each pad's own processing")
    assert saved["kits"]["Drums"]["kit"] == KIT and set(saved["kits"]["Drums"]["pads"]) == {"36", "42"}
    # the samples were 48 kHz WAVs already: copied, not converted
    assert json.loads(saved["steps"][2]["reply"]) == {"kept": 0, "copied": 2, "converted": 0}
    assert len(list((out / "samples").glob("*.wav"))) == 2
    # the engine was asked for the mix and both stems by their engine names
    cmd = saved["command"]
    assert cmd[-6:-4] == [str(out / "project.txt"), str(out / saved["files"][0]["copied"])]
    assert cmd[-4] == "bass" and cmd[-2] == "drums"
    # the audio log has each file, under a set of its own
    with sqlite3.connect(log_file) as db:
        rows = db.execute("SELECT set_name, what, source FROM readings ORDER BY id").fetchall()
        blocks = db.execute("SELECT COUNT(DISTINCT bar) FROM blocks WHERE what='mix'").fetchone()[0]
    assert rows == [("engine:song_mossy_e1", w, "engine") for w in ("mix", "Bass", "Drums")] and blocks == 2


def test_a_second_render_into_the_same_folder_keeps_its_samples_and_names_new_files(tmp_path: Path, lib: Path) -> None:
    out = tmp_path / "out"
    first = render.render(spec(), out, fakes.engine(tmp_path), libraries=[lib], convert=no_ffmpeg)
    second = render.render(spec(), out, fakes.engine(tmp_path), libraries=[lib], convert=no_ffmpeg)
    assert json.loads(second["steps"][2]["reply"]) == {"kept": 2, "copied": 0, "converted": 0}
    assert {f["copied"] for f in first["files"]}.isdisjoint(f["copied"] for f in second["files"])


def test_a_silent_stem_is_refused_unless_the_spec_says_silence_is_expected(tmp_path: Path, lib: Path) -> None:
    tracks = [*spec()["tracks"], {"name": "Quiet", "instrument": "Operator"}]
    with pytest.raises(songbuild.BuildFailed, match="refused"):
        render.render(spec(tracks=tracks, bounce={"stems": ["Quiet"]}), tmp_path / "a", fakes.engine(tmp_path),
                      libraries=[lib], convert=no_ffmpeg)  # fmt: skip
    log = json.loads((tmp_path / "a" / "build.json").read_text())
    assert log["ok"] is False and log["failed_at"] == "engine.measure" and "silent" in log["error"]
    assert log["files"][-1]["what"] == "Quiet" and "refused" in log["files"][-1]
    ok = render.render(spec(tracks=tracks, bounce={"stems": ["Quiet"], "silent_ok": True}), tmp_path / "b",
                       fakes.engine(tmp_path), libraries=[lib], convert=no_ffmpeg)  # fmt: skip
    assert ok["ok"] is True and ok["files"][-1].get("silent") is True


def test_an_engine_that_fails_stops_the_build_at_its_step(tmp_path: Path, lib: Path) -> None:
    def failing(cmd: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, 1, stdout="bad project at line 7\n", stderr="")

    with pytest.raises(songbuild.BuildFailed, match="bad project at line 7"):
        render.render(spec(), tmp_path, ["engine"], libraries=[lib], convert=no_ffmpeg, run=failing)
    log = json.loads((tmp_path / "build.json").read_text())
    assert log["ok"] is False and log["failed_at"] == "engine.render" and log["steps"][-1]["status"] == 500


def test_a_kit_that_is_not_there_stops_the_build_before_anything_is_written(tmp_path: Path, lib: Path) -> None:
    bad = spec(tracks=[{"name": "D", "kit": "Nope Kit"}], automation=[], bounce={})
    with pytest.raises(songbuild.BuildFailed, match="no kit called 'Nope Kit'"):
        render.render(bad, tmp_path, ["engine"], libraries=[lib])
    log = json.loads((tmp_path / "build.json").read_text())
    assert log["failed_at"] == "engine.kit" and not (tmp_path / "project.txt").exists()


def test_a_bad_spec_is_a_spec_error_and_no_engine_is_a_build_failure(tmp_path: Path, lib: Path) -> None:
    with pytest.raises(songbuild.SpecError, match="'tempo'"):
        render.render(spec(tempo=1), tmp_path, ["engine"], libraries=[lib])
    with pytest.raises(songbuild.BuildFailed, match="no engine"):
        render.render(spec(), tmp_path, [], libraries=[lib])


def test_samples_not_ready_as_they_are_are_converted_once(tmp_path: Path) -> None:
    src44 = fakes.wav(tmp_path / "src" / "a 44k.wav", rate=44100)
    src48 = fakes.wav(tmp_path / "src" / "b.wav")
    samples = {
        "samples/a.wav": kits.Sample(src44),
        "samples/b.wav": kits.Sample(src48),
        "samples/c.wav": kits.Sample(src48, 10, 99),  # a zone's frames: cut, so converted
    }
    asked: list[kits.Sample] = []

    def convert(sample: kits.Sample, dst: Path) -> None:
        asked.append(sample)
        fakes.wav(dst)

    folder = tmp_path / "build"
    assert render.make_samples(samples, folder, convert) == {"kept": 0, "copied": 1, "converted": 2}
    assert [s.source.name for s in asked] == ["a 44k.wav", "b.wav"] and asked[1].trimmed
    assert render.make_samples(samples, folder, convert) == {"kept": 3, "copied": 0, "converted": 0}
    assert not list(folder.rglob(".*.part.wav"))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_ffmpeg_makes_a_48k_float_wav_of_the_zone_s_frames(tmp_path: Path) -> None:
    src = fakes.wav(tmp_path / "src.wav", seconds=0.5, rate=96000, channels=2)
    dst = tmp_path / "dst.wav"
    render.convert_with_ffmpeg(kits.Sample(src, 9600, 19199), dst)  # 0.1 s of it, at 96 kHz
    info = sf.info(str(dst))
    assert (info.samplerate, info.channels, info.subtype) == (48000, 2, "FLOAT")
    assert abs(info.frames - 4800) <= 2


def test_the_cli_renders_with_engine_and_touches_no_app(
    tmp_path: Path, lib: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from zpkt.app import songbuild_cli

    def no_app(*_: Any) -> None:
        raise AssertionError("the engine path asked the app")

    monkeypatch.setattr(songbuild, "run", no_app)
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps(spec(tracks=spec()["tracks"][:1], automation=[], bounce={})))
    out = tmp_path / "out"
    engine = " ".join(fakes.engine(tmp_path))
    got = CliRunner().invoke(
        songbuild_cli.app,
        ["run", str(spec_file), "--out", str(out), "--engine", engine, "--library", str(lib),
         "--audio-log", str(tmp_path / "log.sqlite")],
    )  # fmt: skip
    assert got.exit_code == 0, got.output
    said = json.loads(got.output)
    assert said["rendered_by"] == "engine" and said["song"] == "song_mossy_e1" and len(said["files"]) == 1
    assert (out / "spec.json").is_file() and (out / said["files"][0]).is_file()


def test_the_cli_without_engine_is_the_app_path_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from zpkt.app import songbuild_cli

    asked: list[tuple[Path, Path]] = []

    def app_path(spec_path: Path, out: Path) -> dict[str, Any]:
        asked.append((spec_path, out))
        return {"song": "song_mossy_e1", "files": [{"copied": "x.wav"}]}

    monkeypatch.setattr(songbuild, "run", app_path)
    got = CliRunner().invoke(songbuild_cli.app, ["run", str(tmp_path / "s.json"), "--out", str(tmp_path / "o")])
    assert got.exit_code == 0 and asked == [(tmp_path / "s.json", tmp_path / "o")]
    assert json.loads(got.output) == {"song": "song_mossy_e1", "files": ["x.wav"]}


def test_a_song_spec_renders_its_clips_groups_and_returns_with_clip_files_from_the_spec_s_folder(
    tmp_path: Path, lib: Path
) -> None:
    folder = tmp_path / "spec"
    fakes.wav(folder / "cuts" / "chop.wav", seconds=0.5)  # 48 kHz: copied
    fakes.wav(folder / "cuts" / "pad 44k.wav", seconds=0.5, rate=44100)  # converted
    s = spec(
        tracks=[
            {"name": "Drums", "group": ["Kit", "Collage"], "sends": {"space": 0.2}},
            {"name": "Kit", "kit": KIT, "patterns": [{"bar": 1, "pattern": BEAT}]},
            {"name": "Collage", "clips": [{"file": "cuts/chop.wav", "bar": 1}, {"file": "cuts/pad 44k.wav", "bar": 2}]},
        ],
        automation=[],
        main={"effects": [{"kind": "limit", "ceiling_db": -1, "release_ms": 50}]},
        bounce={"stems": ["Drums", "Collage", "space", "echo"]},
    )
    (folder / "spec.json").write_text(json.dumps(s))
    converted: list[str] = []

    def convert(sample: kits.Sample, dst: Path) -> None:
        converted.append(sample.source.name)
        fakes.wav(dst)

    data = render.run_file(folder / "spec.json", tmp_path / "out", fakes.engine(tmp_path), libraries=[lib],
                           convert=convert)  # fmt: skip
    out = tmp_path / "out"
    assert data["ok"] is True and [f["what"] for f in data["files"]] == ["mix", "Drums", "Collage", "space", "echo"]
    assert data["command"][-8::2] == ["drums", "collage", "space", "echo"]  # the returns by their own names
    assert converted == ["pad 44k.wav"]
    clips = [line.split() for line in (out / "project.txt").read_text().splitlines() if line.startswith("clip ")]
    assert [c[2] for c in clips] == ["0", "4"] and all((out / c[3]).is_file() for c in clips)
    assert json.loads((out / "spec.json").read_text())["tracks"][2]["clips"][0]["file"] == "cuts/chop.wav"
    assert "Collage: an audio track, clips: 2" in data["mapped"]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_ffmpeg_makes_a_44k_24_bit_clip_a_48k_float_wav(tmp_path: Path) -> None:
    src = tmp_path / "clip.wav"
    sf.write(str(src), np.zeros((44100, 2)) + 0.1, 44100, subtype="PCM_24")
    counts = render.make_samples({"samples/clip.wav": kits.Sample(src)}, tmp_path / "out")
    info = sf.info(str(tmp_path / "out" / "samples" / "clip.wav"))
    assert counts["converted"] == 1 and (info.samplerate, info.channels, info.subtype) == (48000, 2, "FLOAT")
    assert abs(info.frames - 48000) <= 2
