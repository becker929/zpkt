"""The bring-your-own corpus: built from a folder, read back, and a render placed in it. Offline, no model."""

from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf
from typer.testing import CliRunner

from zpkt.audio import corpus
from zpkt.audio.cli import app
from zpkt.audio.models import AudioProfile, LoudnessFeatures, SpectralFeatures

SR = 48000


def tone(path, freq: float, amp: float, seconds: float = 2.0) -> None:
    t = np.arange(int(SR * seconds)) / SR
    x = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    sf.write(path, np.stack([x, x], axis=1), SR)


def profile(lufs: float, centroid: float, embedding=None) -> AudioProfile:
    return AudioProfile(
        loudness=LoudnessFeatures(lufs_integrated=lufs, true_peak_db=-1.0, band_energy={"sub": 0.5}),
        spectral=SpectralFeatures(spectral_centroid_mean=centroid),
        embedding=embedding,
    )


def fake_corpus(profiles: list[AudioProfile]) -> dict:
    tracks = [
        {"path": f"t{i}.wav", "seconds": 1.0, "features": corpus.features(p), "embedding": p.embedding}
        for i, p in enumerate(profiles)
    ]
    return {
        "version": corpus.VERSION,
        "built_at": 0.0,
        "root": "",
        "tracks": tracks,
        "skipped": [],
        "stats": corpus._stats(tracks),
    }


def test_distance_places_each_measure_in_the_corpus() -> None:
    c = fake_corpus([profile(-10.0 + i, 1000.0 + 100 * i) for i in range(11)])  # LUFS -10..0, median -5
    inside = corpus.distance(profile(-5.0, 1500.0), c)["measures"]
    assert inside["lufs_integrated"]["z"] == pytest.approx(0.0)
    assert inside["lufs_integrated"]["median"] == pytest.approx(-5.0)
    assert inside["lufs_integrated"]["inside"]
    outside = corpus.distance(profile(-20.0, 1500.0), c)["measures"]["lufs_integrated"]
    assert outside["z"] < -3 and not outside["inside"]
    # a measure the corpus does not vary in has no z, rather than a division by zero
    assert corpus.distance(profile(-5.0, 1500.0), c)["measures"]["true_peak_db"]["z"] is None


def test_embedding_distance_needs_vectors_on_both_sides() -> None:
    a, b = [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]
    c = fake_corpus([profile(-8.0, 1000.0, a), profile(-8.0, 1000.0, a), profile(-8.0, 1000.0, b)])
    near = corpus.distance(profile(-8.0, 1000.0, a), c)["embedding"]
    assert near["nearest"][0]["cosine"] == pytest.approx(1.0)
    assert near["nearest"][-1]["path"] == "t2.wav"
    assert near["to_centre"] > corpus.distance(profile(-8.0, 1000.0, b), c)["embedding"]["to_centre"]
    assert corpus.distance(profile(-8.0, 1000.0), c)["embedding"] is None
    assert corpus.distance(profile(-8.0, 1000.0, a), fake_corpus([profile(-8.0, 1000.0)]))["embedding"] is None


def test_build_and_distance_through_the_cli(tmp_path) -> None:
    refs = tmp_path / "refs"
    (refs / "sub").mkdir(parents=True)
    tone(refs / "a.wav", 110, 0.5)
    tone(refs / "sub" / "b.wav", 220, 0.25)
    (refs / "notes.txt").write_text("not audio")
    out = tmp_path / "corpus.json"
    runner = CliRunner()
    built = runner.invoke(app, ["corpus", "build", str(refs), "--out", str(out), "--no-embeddings"])
    assert built.exit_code == 0, built.output
    saved = json.loads(out.read_text())
    assert sorted(t["path"] for t in saved["tracks"]) == ["a.wav", "sub/b.wav"]
    assert saved["stats"]["lufs_integrated"]["n"] == 2

    mine = tmp_path / "mine.wav"
    tone(mine, 110, 0.5)
    res = runner.invoke(app, ["corpus", "distance", str(mine), "--corpus", str(out), "--no-embeddings", "--json"])
    assert res.exit_code == 0, res.output
    result = json.loads(res.output)
    assert result["corpus_tracks"] == 2 and result["embedding"] is None
    a = next(t for t in saved["tracks"] if t["path"] == "a.wav")
    assert result["measures"]["lufs_integrated"]["value"] == pytest.approx(a["features"]["lufs_integrated"], abs=0.01)


def test_missing_corpus_and_empty_folder_say_what_to_do(tmp_path) -> None:
    runner = CliRunner()
    wav = tmp_path / "x.wav"
    tone(wav, 110, 0.5)
    res = runner.invoke(app, ["corpus", "distance", str(wav), "--corpus", str(tmp_path / "none.json")])
    assert res.exit_code == 1 and "zpkt audio corpus build" in " ".join(res.output.split())
    (tmp_path / "empty").mkdir()
    res = runner.invoke(app, ["corpus", "build", str(tmp_path / "empty"), "--out", str(tmp_path / "c.json")])
    assert res.exit_code == 1 and "no audio files" in " ".join(res.output.split())


def test_lossy_tracks_leave_the_peak_statistics_but_keep_the_rest() -> None:
    tracks = [
        {
            "path": f"w{i}.wav",
            "features": {"true_peak_db": -1.0, "lufs_integrated": -9.0 + i},
            "provenance": {"lossless": True},
        }
        for i in range(4)
    ] + [
        {
            "path": "c.mp3",
            "features": {"true_peak_db": 0.8, "lufs_integrated": -20.0},
            "provenance": {"lossless": False},
        }
    ]
    s = corpus._stats(tracks)
    assert s["true_peak_db"]["n"] == 4 and s["true_peak_db"]["lossy_left_out"] == 1
    assert s["true_peak_db"]["p90"] == pytest.approx(-1.0)
    assert s["lufs_integrated"]["n"] == 5 and s["lufs_integrated"]["lossy_left_out"] == 0
    assert corpus._stats(tracks, include_lossy=True)["true_peak_db"]["n"] == 5


def test_beatless_tracks_leave_the_rhythm_statistics_but_keep_the_rest() -> None:
    """zpkt#233: drones read 174 BPM and a 14 ms grid offset and sat in the corpus's tempo statistics."""
    beat = [{"path": f"b{i}.wav", "pulse": True, "features": {"bpm": 128.0, "lufs_integrated": -9.0}} for i in range(3)]
    drone = {"path": "d.wav", "pulse": False, "features": {"bpm": 174.2, "lufs_integrated": -20.0}}
    old = {"path": "o.wav", "features": {"bpm": 128.0}}  # a corpus written before the flag: counted
    s = corpus._stats([*beat, drone, old])
    assert s["bpm"]["n"] == 4 and s["bpm"]["no_pulse_left_out"] == 1 and s["bpm"]["p90"] == pytest.approx(128.0)
    assert s["lufs_integrated"]["n"] == 4 and s["lufs_integrated"]["no_pulse_left_out"] == 0
    assert corpus.has_pulse({"pulse_confidence": 0.002}) is False and corpus.has_pulse({}) is None
    c = {"tracks": beat, "stats": s}
    placed = corpus.distance(profile(-9.0, 1000.0), c, calibrated={"bpm": 175.0, "pulse_confidence": 0.01})
    assert "bpm" not in placed["measures"] and "lufs_integrated" in placed["measures"]
    placed = corpus.distance(profile(-9.0, 1000.0), c, calibrated={"bpm": 128.0, "pulse_confidence": 0.8})
    assert placed["measures"]["bpm"]["no_pulse_left_out"] == 1


def test_build_keeps_calibrated_measures_and_provenance(tmp_path) -> None:
    refs = tmp_path / "refs" / "album"
    refs.mkdir(parents=True)
    tone(refs / "a.wav", 110, 0.5)

    def fake_craft(path, url):
        return {"lufs_integrated": -8.5, "r4": 0.9}, {"codec": "pcm_16", "lossless": True, "url": url}

    built = corpus.build(
        tmp_path / "refs",
        embeddings=False,
        analyze=lambda p, run_embeddings: profile(-30.0, 500.0),
        urls={"album": "https://example.invalid/album"},
        measure_craft=fake_craft,
    )
    t = built["tracks"][0]
    assert t["features"]["lufs_integrated"] == -8.5  # the calibrated value, not the analyzer's -30
    assert t["features"]["r4"] == 0.9 and t["provenance"]["url"] == "https://example.invalid/album"
    assert t["pulse"] is None  # pulse not measured: counted as before
    d = corpus.distance(profile(-30.0, 500.0), built, calibrated={"lufs_integrated": -8.5})
    assert d["measures"]["lufs_integrated"]["value"] == -8.5


def test_craft_on_a_real_file(tmp_path) -> None:
    tone(tmp_path / "t.wav", 110, 0.5, seconds=4.0)
    m, p = corpus.craft(tmp_path / "t.wav")
    assert m["true_peak_db"] == pytest.approx(-6.02, abs=0.2) and m["stereo_corr_20_120"] == pytest.approx(1.0)
    assert 0.0 <= m["pulse_confidence"] <= 1.0
    assert p == {"codec": "pcm_16", "sample_rate": SR, "bit_depth": 16, "lossless": True, "url": None}
