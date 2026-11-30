"""Tempo, beat 1 and the per-bar band table (zpkt#223), on tracks with known answers (siggen.tempo_track)."""

import numpy as np
import pytest

from zpkt.audio.meters import sections as SE
from zpkt.audio.meters import siggen

SR = 22050  # half rate keeps these quick; the method does not depend on it


@pytest.mark.parametrize(
    ("bpm", "kw"),
    [
        (80.0, {}),
        (105.0, {}),
        (122.0, {"bass": "dotted"}),
        (140.0, {"bass": "eighths"}),
        (160.0, {"lead_beats": 1.5}),
        (90.0, {"kick_every": 2}),
    ],
)
def test_tempo_across_the_ebm_range(bpm, kw):
    x = siggen.tempo_track(SR, bpm, bars=16, **kw)
    assert SE.tempo(x, SR) == pytest.approx(bpm, abs=0.1)


def test_sub_120_tracks_do_not_alias_upward():
    for bpm in (80.0, 95.0, 110.0):
        assert SE.tempo(siggen.tempo_track(SR, bpm, bars=16), SR) < 120


def test_tempo_detail_reports_its_evidence():
    d = SE.tempo_detail(siggen.tempo_track(SR, 160.0, bars=16), SR)
    assert d["bpm"] == pytest.approx(160.0, abs=0.1)
    assert [round(b) for b, _ in d["relatives"]] == [80.0, 120.0, 128.0]  # 1/2, 3/4, 4/5 within 70-180
    assert d["half_beat"] and d["half_beat"][0][1] >= SE.HALF_BEAT_RATIO  # reached 160 by doubling 80
    assert d["kick_ioi_modes_s"]


def test_anchor_after_a_lead_in():
    x = siggen.tempo_track(SR, 160.0, bars=8, lead_beats=1.5)
    assert SE.anchor(x, SR) == pytest.approx(1.5 * 60 / 160, abs=0.015)
    assert SE.anchor(np.zeros((SR, 2)), SR) == 0.0


def test_bar_table_bands_and_grid():
    bpm, lead = 120.0, 2.0
    x = siggen.tempo_track(SR, bpm, bars=8, lead_beats=lead, bass="eighths")
    at = SE.anchor(x, SR)
    t = SE.bar_table(x, SR, bpm, at)
    assert set(t["bands"]) == set(SE.BAR_BANDS)
    assert t["bar_s"] == pytest.approx(2.0)
    assert all(len(v) == 8 for v in t["bands"].values())
    sub, bite = np.array(t["bands"]["sub_20_120"]), np.array(t["bands"]["bite_1k_3k2"])
    assert (sub > bite).all()  # kick and 55 Hz bass, no mids to speak of
    assert np.ptp(sub) < 1.0  # the same every bar once the grid starts on beat 1


def test_bars_default_grid_unchanged():
    sr = 44100  # bars() has a 2-16 kHz band
    x = siggen.tempo_track(sr, 120.0, bars=4)
    lo0, hi0 = SE.bars(x, sr, 120.0)
    lo1, hi1 = SE.bars(x, sr, 120.0, anchor_s=0.0)
    assert np.array_equal(lo0, lo1) and np.array_equal(hi0, hi1)
