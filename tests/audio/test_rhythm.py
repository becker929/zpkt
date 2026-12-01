"""The madmom-free groove meter (zpkt#224) on siggen.groove_track's known answers."""

import pytest

from zpkt.audio.meters import rhythm as RH
from zpkt.audio.meters import siggen

SR = 44100


@pytest.mark.parametrize("bpm", [95.0, 128.0, 160.0])
def test_r4_and_r16(bpm):
    beat = RH.analyze(siggen.groove_track(SR, bpm, low="beat"), SR, bpm)
    assert beat["r4"] == pytest.approx(1.0, abs=0.05) and beat["r16"] == pytest.approx(1.0, abs=0.05)
    fig = RH.analyze(siggen.groove_track(SR, bpm, low="bar"), SR, bpm)
    assert fig["r4"] < 0.2 and fig["r16"] == pytest.approx(1.0, abs=0.05)
    rnd = RH.analyze(siggen.groove_track(SR, bpm, low="random"), SR, bpm)
    assert rnd["r16"] < 0.3


@pytest.mark.parametrize("swing", [0.0, 20.0, -8.0])
def test_grid_offset(swing):
    x = siggen.groove_track(SR, 128.0, swing_ms=swing, lead_s=0.31)
    got = RH.analyze(x, SR, 128.0)
    assert got["grid_offset_ms"] == pytest.approx(swing, abs=2.5)
    assert got["phase_s"] == pytest.approx(0.31, abs=0.02)


def test_no_sixteenths_no_offset():
    assert RH.analyze(siggen.groove_track(SR, 128.0, swing_ms=None), SR, 128.0)["grid_offset_ms"] is None


def test_too_short():
    got = RH.analyze(siggen.groove_track(SR, 128.0, bars=2), SR, 128.0)
    assert got["r4"] is None and got["bars_kept"] < 4


@pytest.mark.parametrize("lead_ms", [8.0, 15.0])
def test_a_kick_click_ahead_of_the_grid_is_not_swing(lead_ms):
    """zpkt#233: the 0.00 peak followed the kick's click, so straight 16ths read +4 to +8 ms late."""
    got = RH.analyze(siggen.groove_track(SR, 128.0, lead_s=0.31, click_lead_ms=lead_ms), SR, 128.0)
    assert got["grid_offset_ms"] == pytest.approx(0.0, abs=1.0)
    assert got["click_lead_ms"] == pytest.approx(lead_ms, abs=3.0)
    swung = RH.analyze(siggen.groove_track(SR, 128.0, swing_ms=20.0, lead_s=0.31, click_lead_ms=lead_ms), SR, 128.0)
    assert swung["grid_offset_ms"] == pytest.approx(20.0, abs=2.5)


def test_a_peak_on_the_window_edge_gives_no_offset():
    """16ths 45 ms late at 128 BPM are past the +-0.09-beat window (42 ms): the peak pegs its edge."""
    got = RH.analyze(siggen.groove_track(SR, 128.0, swing_ms=45.0, lead_s=0.31), SR, 128.0)
    assert got["edge"] and got["grid_offset_ms"] is None
    assert not RH.analyze(siggen.groove_track(SR, 128.0, swing_ms=20.0), SR, 128.0)["edge"]


def test_a_drone_has_no_grid():
    got = RH.analyze(siggen.drone(SR, 30.0), SR)
    assert not got["has_pulse"]
    assert got["r4"] is None and got["r16"] is None and got["grid_offset_ms"] is None
