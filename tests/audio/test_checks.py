"""zpkt.audio.checks on planted faults: each check moves for its fault, and stays quiet on the clean signal."""

from __future__ import annotations

import numpy as np
import pytest

from zpkt.audio import checks
from zpkt.audio.meters import dsp, siggen

SR = 44100


@pytest.fixture(scope="module")
def clean() -> np.ndarray:
    """Eight bars of a 160 BPM kick over a quiet pink bed, peaking near -6 dBFS."""
    kick = siggen.kick_loop(SR, bpm=160, bars=8)
    bed = siggen.pink(len(kick) / SR, SR, ch=2, seed=3, rms_dbfs=-30)
    return kick[: len(bed)] + bed[: len(kick)]


def test_the_clean_signal_has_no_notes(clean):
    got = checks.listen(clean, SR)
    assert "notes" not in got, got.get("notes")
    assert got["kick"]["count"] == 32  # 8 bars of four
    assert got["holes"] == {"dropouts": 0, "clicks": 0}


def test_saturation_piles_samples_at_the_ceiling(clean):
    saturated = dsp.clip(clean * 8.0, ceiling_db=-1.0, mode="soft")
    before, after = checks.crush(clean, SR), checks.crush(saturated, SR)
    assert after["near_ceiling_pct"] > 1.0 > before["near_ceiling_pct"]
    assert after["crest_400ms_db"] < before["crest_400ms_db"] - 3
    assert checks.crush_note(after) and not checks.crush_note(before)


def test_a_clean_limiter_lowers_the_crest_without_reshaping_the_waveform(clean):
    limited = dsp.limiter(clean * 10 ** (12 / 20), SR, ceiling_db=-1.0, release_ms=30.0)
    got = checks.crush(limited, SR)
    assert got["crest_400ms_db"] < checks.crush(clean, SR)["crest_400ms_db"] - 3 and not checks.crush_note(got)
    assert checks.added(clean, limited, SR)["distortion_ratio_db"] > checks.DISTORTION_RATIO_DB


def test_a_steady_tone_near_its_peak_is_not_clipping():
    t = np.arange(4 * SR) / SR
    tone = 0.5 * np.sin(2 * np.pi * 100 * t)[:, None]
    got = checks.crush(tone, SR)
    assert got["near_ceiling_pct"] > 10 and checks.crush_note(got) is None


def test_hard_clipping_is_flat_tops(clean):
    clipped = dsp.clip(clean * 4.0, ceiling_db=-1.0, mode="hard")
    got = checks.crush(clipped, SR)
    assert got["flat_tops_per_s"] > checks.FLAT_TOPS_PER_S and checks.crush_note(got)


def test_level_and_eq_add_nothing_but_clipping_does(clean):
    eqd = dsp.eq(clean, SR, [{"type": "highshelf", "f": 4000, "gain_db": 4.0, "q": 0.707}]) * 0.5
    linear = checks.added(clean, eqd, SR)
    assert linear["distortion_ratio_db"] > 30 and "notes" not in linear
    assert abs(linear["hit_crest_lost_db"]) < 0.5
    soft = checks.added(clean, dsp.clip(clean * 8.0, -1.0, mode="soft"), SR)
    hard = checks.added(clean, dsp.clip(clean * 6.0, -1.0, mode="hard"), SR)
    assert soft["distortion_ratio_db"] < checks.DISTORTION_RATIO_DB and soft["notes"]
    # a hard clip of the kick's tops leaves most frames alone: it shows at the hits
    assert hard["distortion_ratio_db"] > 60 and hard["distortion_ratio_at_hits_db"] < checks.DISTORTION_RATIO_DB
    assert "at the kick hits" in hard["notes"][0]


def test_the_ratio_falls_as_the_drive_rises(clean):
    ratios = [
        checks.added(clean, dsp.clip(clean * g, -1.0, mode="soft"), SR)["distortion_ratio_db"] for g in (1, 2, 4, 8)
    ]
    assert ratios == sorted(ratios, reverse=True)


def test_a_late_copy_is_lined_up(clean):
    late = np.vstack([np.zeros((441, 2)), clean])  # 10 ms late
    got = checks.added(clean, late, SR)
    assert got["lag_ms"] == pytest.approx(10.0, abs=0.1) and got["distortion_ratio_db"] > 40


def test_a_dropout_and_a_click_are_found_where_they_are(clean):
    x = clean.copy()
    x[int(2.0 * SR) : int(2.05 * SR)] = 0.0
    x[int(4.3 * SR)] += 0.6
    got = checks.holes(x, SR)
    assert got["dropouts"] == 1 and got["dropout_at_s"][0] == pytest.approx(2.0, abs=0.01)
    assert got["clicks"] >= 1 and any(abs(t - 4.3) < 0.01 for t in got["click_at_s"])
    assert len(checks.listen(x, SR)["notes"]) == 2


def test_a_bell_ringing_through_is_noted(clean):
    t = np.arange(len(clean)) / SR
    bell = 0.05 * np.sin(2 * np.pi * 6200 * t)
    got = checks.bells(clean + bell[:, None], SR)
    assert got["tone_persistence"] > checks.BELL_PERSISTENCE
    assert got["tone_over_neighbours_db"] > checks.BELL_PROMINENCE_DB
    assert checks.bells(clean, SR)["tone_persistence"] < checks.BELL_PERSISTENCE


def test_a_distorted_kick_body_shows_in_the_ratio_at_the_hits_and_in_its_fuzz():
    beat, n = int(0.375 * SR), int(0.3 * SR)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * np.cumsum(50 + 150 * np.exp(-t / 0.02)) / SR) * np.exp(-t / 0.12)

    def loop(hit: np.ndarray) -> np.ndarray:
        y = np.zeros(16 * beat + n)
        for i in range(16):
            y[i * beat : i * beat + n] += hit
        return y[:, None]

    clean, fuzzy = loop(body), loop(np.tanh(6 * body))
    got = checks.added(clean, fuzzy, SR)
    assert got["distortion_ratio_at_hits_db"] < 10 and got["hit_highs_added_db"] > 20
    texture = checks.kick(fuzzy, SR)  # descriptive, not yet calibrated: present and in range
    assert texture["count"] == 16 and 0 < texture["fuzz_length_vs_body"] < 5
    assert -1 <= texture["fuzz_follows_body"] <= 1 and abs(texture["fuzz_peak_lag_ms"]) < 150


def test_a_loud_part_in_the_kick_body_masks_it(clean):
    t = np.arange(len(clean)) / SR
    horns = 0.4 * np.sin(2 * np.pi * 140 * t)[:, None]
    loud = checks.masking(clean, horns, SR)
    quiet = checks.masking(clean, horns * 0.01, SR)
    assert loud["notes"] and "notes" not in quiet
    assert "122-161 Hz" in loud["worst_bands"] or "92-122 Hz" in loud["worst_bands"]
    assert loud["masker_vs_target_db"] > quiet["masker_vs_target_db"] + 35


def test_silence_and_short_files_answer_without_failing():
    zero = np.zeros((SR, 2))
    assert checks.listen(zero, SR)["crush"] == {"ceiling_db": None}
    assert "error" in checks.added(zero, zero, SR)
    assert "error" in checks.masking(zero, zero, SR)
    short = np.random.default_rng(0).standard_normal((300, 2)) * 0.1
    assert checks.listen(short, SR)["holes"] == {"dropouts": 0, "clicks": 0}
