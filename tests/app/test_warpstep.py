"""The `warp` step of live.propose: its shape and its card."""

from __future__ import annotations

from zpkt.app import propose, warpstep


def test_a_warp_step_reads_with_defaults_and_says_itself_plainly():
    s = propose.read_step(1, {"warp": "Fills 1", "bar": 9})
    assert s.op == "warp" and s.track == "Fills 1"
    assert s.args == {"bar": 9, "mode": "quantize", "engine": "complex", "take_bpm": None, "check": True, "tune": False}
    assert propose.line(s) == "Warp the clip on Fills 1 at bar 9: note starts onto sixteenths"
    s.args["_why"] = "its length and its beats agree: 153 BPM"
    assert propose.line(s).endswith("(its length and its beats agree: 153 BPM)")
    said = propose.read_step(2, {"warp": "Voices", "mode": "tempo", "take_bpm": 110})
    assert propose.line(said) == "Warp the clip on Voices: its beats onto the song's beats, at your 110 BPM"


def test_faults_are_named():
    assert "lane" in warpstep.read_step(1, {"warp": ""})
    assert "whole bar" in warpstep.read_step(1, {"warp": "x", "bar": 0})
    assert "quantize" in warpstep.read_step(1, {"warp": "x", "mode": "swing"})
    assert "40 to 300" in warpstep.read_step(1, {"warp": "x", "take_bpm": 5})


def test_the_source_span_is_seconds_of_the_file_and_never_past_its_end():
    c = {"src": [0.0, 16.0], "samples": 44100 * 30, "sr": 44100.0}
    assert warpstep.source_span(c) == (0.0, 16.0)
    assert warpstep.source_span({**c, "src": [1.0, 99.0]}) == (1.0, 30.0)


def test_tune_is_on_the_card():
    s = propose.read_step(1, {"warp": "Synths", "take_bpm": 153, "tune": True})
    assert propose.line(s).endswith(", and tune it")
    s.args["_tune"] = "it sits -17 cents off the semitones (notes and spectrum agree)"
    assert propose.line(s).endswith("and tune it (it sits -17 cents off the semitones (notes and spectrum agree))")


def test_a_warped_clips_tempo_is_read_off_its_markers():
    c = {"warping": True, "samples": 44100 * 32, "sr": 44100.0, "markers": [[0.0, 0.0], [32.0, 64.0], [32.01, 64.03]]}
    assert warpstep.warped_bpm(c) == 120.0
    assert warpstep.warped_bpm({**c, "warping": False}) is None
