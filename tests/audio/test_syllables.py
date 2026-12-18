"""zpkt.audio.syllables: syllables between dips, breath left out, words laid over them."""

from __future__ import annotations

import numpy as np
import pytest

from zpkt.audio import syllables

SR = 16000


def take() -> np.ndarray:
    """0.2 s of breath (quiet noise), then three sung syllables of 0.25 s at 220 Hz with 60 ms gaps between them."""
    rng = np.random.default_rng(1)
    parts = [0.01 * rng.standard_normal(int(0.2 * SR))]
    t = np.arange(int(0.25 * SR)) / SR
    for f in (220.0, 247.0, 262.0):
        tone = 0.5 * np.sin(2 * np.pi * f * t) + 0.25 * np.sin(2 * np.pi * 2 * f * t) + 0.1 * np.sin(6 * np.pi * f * t)
        parts += [tone * np.hanning(len(t)) ** 0.3, np.zeros(int(0.06 * SR))]
    return np.concatenate(parts)


def test_three_syllables_after_breath():
    segs = syllables.find(take(), SR, 0.0, 1.1)
    assert len(segs) == 3
    assert segs[0]["start"] == pytest.approx(0.2, abs=0.06)  # the breath is left out
    words = syllables.fit(["baby", "you"], segs)
    assert [w for w, _, _ in words] == ["baby", "you"]
    assert words[0][2] == segs[1]["end"] and words[1][1] == segs[2]["start"]
    with pytest.raises(ValueError):
        syllables.fit(["baby", "baby"], segs)


def test_count():
    assert [syllables.count(w) for w in ("baby", "yeah", "you", "thinking", "myself", "love", "fucked")] == [
        2, 1, 1, 2, 2, 1, 1,
    ]  # fmt: skip


def test_align_follows_the_hints_where_counting_alone_would_slip():
    x = take()
    segs = syllables.find(x, SR, 0.0, 1.1)
    # "baby" over the first two syllables, "you" over the third; the hints sit early (breath), as speech to text's do
    out = syllables.align(x, SR, 0.0, 1.1, ["baby", "you"], [0.1, segs[2]["start"] - 0.05])
    assert [w for w, _, _ in out] == ["baby", "you"]
    assert out[0][1] == segs[0]["start"] and out[1][1] == segs[2]["start"]


def test_split_cuts_a_word_where_its_sung_syllables_start():
    assert syllables.split("baby") == ["ba", "by"]
    assert syllables.split("thinking") == ["thin", "king"]
    assert syllables.split("about") == ["a", "bout"]
    assert syllables.split("myself") == ["my", "self"]
    assert syllables.split("fucked") == ["fucked"]
    assert syllables.split("i'm") == ["i'm"]
    assert syllables.split("love") == ["love"]
