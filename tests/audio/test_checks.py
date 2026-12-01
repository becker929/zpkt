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


def test_one_channel_limited_shows_on_that_channel():
    """zpkt#233: a limiter's flat tops on one side are filled in on the mid by the other side."""
    got = checks.crush(siggen.one_side_clipped(SR, side=1), SR)
    assert got["by_channel"]["mid"]["flat_tops_per_s"] < checks.FLAT_TOPS_PER_S
    assert got["by_channel"]["right"]["flat_tops_per_s"] > checks.FLAT_TOPS_PER_S
    assert got["flat_tops_per_s"] == got["by_channel"]["right"]["flat_tops_per_s"] and got["worst"] == "right"
    assert "right channel" in (checks.crush_note(got) or "")
    assert checks.crush(siggen.one_side_clipped(SR, side=0), SR)["worst"] == "left"


def test_mono_reads_the_mid_only():
    got = checks.crush(siggen.one_side_clipped(SR)[:, 1], SR)
    assert set(got["by_channel"]) == {"mid"} and got["worst"] == "mid"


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
    assert checks.kick(fuzzy, SR)["count"] == 16


def _kick_with(top: np.ndarray) -> np.ndarray:
    """16 hits of a sine kick body with `top` added on each hit."""
    beat, n = int(0.375 * SR), int(0.3 * SR)
    t = np.arange(n) / SR
    body = np.sin(2 * np.pi * np.cumsum(50 + 150 * np.exp(-t / 0.02)) / SR) * np.exp(-t / 0.12)
    fade = np.minimum(1.0, (n - np.arange(n)) / (0.02 * SR))  # no step at the end of each hit
    y = np.zeros(16 * beat + n)
    for i in range(16):
        y[i * beat : i * beat + n] += (body + top[:n]) * fade
    return y[:, None]


def test_noisy_fuzz_passes_and_a_tonal_click_does_not():
    t = np.arange(int(0.3 * SR)) / SR
    noise = np.random.default_rng(2).standard_normal(len(t))  # the same noise each hit, as a sample would play it
    fuzz = 0.3 * noise * np.exp(-t / 0.03)
    good = checks.kick(_kick_with(fuzz), SR)
    tonal = checks.kick(_kick_with(0.3 * np.sin(2 * np.pi * 2200 * t) * np.exp(-t / 0.01)), SR)
    assert good["fuzz_flatness"] > checks.FUZZ_FLATNESS > tonal["fuzz_flatness"]
    assert good["fuzz_jaggedness_db"] > 0 and checks.kick_note(good) is None
    assert "tonal" in checks.kick_note(tonal)


def test_the_timeline_finds_a_restart_a_skip_and_a_silence_and_ignores_a_master_chain(clean):
    bar = int(1.5 * SR)  # 160 BPM
    x = clean[: 8 * bar]
    restart = np.r_[x[: 2 * bar], x[: 6 * bar]]  # bars 1-2, then from the top again
    skip = np.r_[x[: 4 * bar], x[5 * bar :], np.zeros((bar, 2))]
    gone = np.r_[x[: 5 * bar], np.zeros((3 * bar, 2))]
    mastered = np.tanh(2.0 * x) * 0.8
    got_clean = checks.timeline(x, x, SR, 1.5)
    assert got_clean == {
        "block_bars": 0.5,
        "jumps": [],
        "silent_blocks": 0,
        "typical_match": 1.0,
        "worst_match": 1.0,
        "worst_match_bar": got_clean["worst_match_bar"],
    }
    got = checks.timeline(x, restart, SR, 1.5, first_bar=9)
    assert got["jumps"][0] == {"bar": 11.0, "by_bars": -2.0} and "restart" in got["notes"][0]
    assert checks.timeline(x, skip, SR, 1.5)["jumps"][0] == {"bar": 5.0, "by_bars": 1.0}
    got = checks.timeline(x, gone, SR, 1.5)
    assert got["silent_from_bar"] in (6.0, 6.5) and got["silent_blocks"] >= 5 and got["jumps"] == []  # the tail rings
    assert "notes" not in checks.timeline(x, mastered, SR, 1.5)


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
