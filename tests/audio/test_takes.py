"""zpkt.audio.takes: a take's tempo by two sources, the plan onto the grid, Live's markers, and the judge."""

from __future__ import annotations

import numpy as np

from zpkt.audio import takes

SR = takes.SR


def plucks(times: list[float], seconds: float, hz: float = 440.0) -> np.ndarray:
    """A decaying tone at each time: notes with clear starts."""
    y = np.zeros(int(seconds * SR), np.float32)
    n = int(0.15 * SR)
    t = np.arange(n) / SR
    note = (np.sin(2 * np.pi * hz * t) * np.exp(-t * 25)).astype(np.float32)
    for s in times:
        a = int(s * SR)
        y[a : a + n] += note[: len(y) - a]
    return y


def played(bpm: float, bars: int, jitter_ms: float, seed: int = 1) -> tuple[np.ndarray, list[float]]:
    """Eighth notes at `bpm`, each up to `jitter_ms` early or late: a take played live, cut on bar lines."""
    rng = np.random.default_rng(seed)
    spb = 60 / bpm
    grid = [k * spb / 2 for k in range(bars * 8)]
    times = [max(0.0, g + rng.uniform(-jitter_ms, jitter_ms) / 1000) for g in grid]
    times[0] = 0.0
    return plucks(times, bars * 4 * spb), times


def test_a_take_cut_on_bars_at_the_song_tempo_gets_its_tempo_from_its_length_and_its_beats():
    y, _ = played(120, 4, 15)
    got = takes.tempo_of(y, SR, 120.0, 4.0)
    assert got.bpm == 120.0 and got.source == "length", got


def test_two_sources_that_disagree_leave_the_tempo_to_the_producer():
    y, _ = played(120, 4, 15)
    got = takes.tempo_of(y, SR, 150.0, 4.0)  # 8 s: five whole bars at 150, but its beats are at 120
    assert got.bpm is None and "150" in got.why and "120" in got.why
    assert takes.tempo_of(y, SR, 150.0, 4.0, said=120).bpm == 120


def test_the_plan_puts_every_start_on_a_sixteenth_and_the_markers_play_it_there():
    y, _ = played(120, 4, 20)
    tempo = takes.tempo_of(y, SR, 120.0, 4.0)
    beats = takes.take_beats(y, SR, tempo)
    starts = takes.note_starts(y, SR).tolist()
    anchors = takes.plan(starts, beats, 120.0, start_time=32.0)
    assert len(anchors) >= 20
    assert all(abs(b * 4 - round(b * 4)) < 1e-9 for _, b in anchors)
    assert all(abs(b - (32 + s * 2)) < 0.25 for s, b in anchors)  # each start keeps its own eighth
    markers = takes.warp_markers(anchors, start_time=32.0, start_marker=0.0, src_start=0.0)
    assert markers[0][0] == 0.0
    clip = dict(markers)
    for s, b in anchors[1:]:
        assert (
            abs(32.0 + clip[round(s, 6)] - 0.0 - b) < 1e-6
        )  # arrangement beat = start_time + clip beat - start_marker
    sample = [m[0] for m in markers]
    beat = [m[1] for m in markers]
    assert sample == sorted(sample) and beat == sorted(beat)


def test_the_judge_passes_the_same_music_and_catches_a_pitch_change():
    y, times = played(120, 2, 0)
    same = takes.judge(takes.measure(y, SR), takes.measure(y, SR), y, y, SR, times[:8], times[:8])
    assert all(v is not False for v in same["pass"].values()), same
    up = plucks(times, len(y) / SR, hz=440.0 * 2 ** (3 / 12))
    moved = takes.judge(takes.measure(y, SR), takes.measure(up, SR), y, up, SR, times[:8], times[:8])
    assert not moved["pass"]["notes_kept"], moved


def test_a_warp_the_clip_has_is_kept_when_its_beats_agree_and_asked_about_when_not():
    y, _ = played(120, 3, 10)
    y = y[: int(len(y) * 0.97)]  # not a whole number of bars: the length says nothing
    assert takes.tempo_of(y, SR, 150.0, 4.0, warped=120.0).source == "warped"
    wrong = takes.tempo_of(y, SR, 150.0, 4.0, warped=95.0)
    assert wrong.bpm is None and "warped as a sound of 95" in wrong.why
