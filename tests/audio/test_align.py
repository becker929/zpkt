"""zpkt.audio.align without the model: the CTC path over made-up frames, and where the cuts go."""

from __future__ import annotations

import numpy as np
import pytest

from zpkt.audio import align


def frames(seq: list[int], n_sym: int = 5) -> np.ndarray:
    """Log chances that put each frame almost surely on the symbol given."""
    p = np.full((len(seq), n_sym), 1e-4)
    for f, s in enumerate(seq):
        p[f, s] = 1.0
    return np.log(p / p.sum(axis=1, keepdims=True))


def test_path_follows_the_frames():
    # symbols: 0 blank, 1 A, 2 B, 3 |  — "AB | A" over 10 frames
    seq = [0, 1, 1, 0, 2, 0, 3, 0, 0, 1]
    path = align.ctc_path(frames(seq), [1, 2, 3, 1], blank=0)
    assert path == [(1, 0), (2, 0), (4, 1), (6, 2), (9, 3)]
    assert align.word_frames(path, ["A", "B", "|", "A"]) == [(1, 4), (9, 9)]


def test_letters_and_cuts():
    assert align.letters(["Baby", "I'm"]) == ["B", "A", "B", "Y", "|", "I", "'", "M"]
    with pytest.raises(ValueError):
        align.letters(["…"])
    found = [{"word": "got", "first": 3.8, "last": 3.95}, {"word": "me", "first": 4.01, "last": 4.07}]
    c = align.cuts(found, lead_s=0.04, tail_s=0.06)
    assert [(x["start"], x["end"]) for x in c] == [(3.76, 3.98), (3.98, 4.13)]


def test_together_takes_the_middle_and_reports_the_spread() -> None:
    got = align.together(
        "me", [{"first": 1.0, "last": 1.2}, {"first": 1.04, "last": 1.3}, {"first": 1.3, "last": 1.25}]
    )
    assert got == {"word": "me", "first": 1.04, "last": 1.25, "spread": 0.3}


def test_sound_ends_stop_when_the_voice_stops_or_the_next_word_starts() -> None:
    sr = 16000
    x = np.zeros(sr * 2)
    x[: int(0.5 * sr)] = 0.3  # a word that stops at 0.5 s, then quiet
    x[sr : int(1.4 * sr)] = 0.3  # two words run together from 1.0 s
    found = [
        {"word": "a", "first": 0.0, "last": 0.3},
        {"word": "b", "first": 1.0, "last": 1.1},
        {"word": "c", "first": 1.2, "last": 1.3},
    ]
    ends = align.sound_ends(x, sr, found)
    assert abs(ends[0] - 0.5) < 0.03
    assert ends[1] == 1.2
    assert abs(ends[2] - 1.4) < 0.03
