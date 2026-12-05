"""zpkt.audio.shape: bars that sound the same share a letter; a bar heard before is a repeat."""

from __future__ import annotations

import numpy as np

from zpkt.audio import shape

SR = 22050
BPM = 120.0  # a bar is 2 s


def bar(freqs: list[float], level: float, seed: int) -> np.ndarray:
    t = np.arange(int(2.0 * SR)) / SR
    x = sum(np.sin(2 * np.pi * f * t) for f in freqs) / len(freqs)
    env = np.repeat((np.arange(16) % 4 == 0) * 0.7 + 0.3, len(t) // 16 + 1)[: len(t)]  # a pulse on the beats
    noise = np.random.default_rng(seed).normal(0, 0.002, len(t))
    return (x * env * level + noise).astype(np.float64)


def test_a_two_bar_loop_repeats_and_a_new_sound_is_new():
    a, b, c = [220.0, 330.0], [262.0, 392.0, 523.0], [1500.0, 3100.0]
    piece = [
        bar(a, 0.3, 0),
        bar(b, 0.3, 1),
        bar(a, 0.3, 2),
        bar(b, 0.3, 3),
        bar(a, 0.3, 4),
        bar(b, 0.3, 5),
        bar(c, 0.5, 6),
    ]
    piece += [bar(a, 0.3, 7), bar(b, 0.3, 8), np.zeros(int(2.0 * SR))]
    got = shape.shape(np.concatenate(piece), SR, BPM, same_pct=30)  # 36 pairs, 12 of them the same
    bars = got["bars"]
    assert [b["type"] for b in bars[:6]] == ["A", "B", "A", "B", "A", "B"]
    assert bars[2]["kind"] == "repeat" and bars[2]["like"] == 1
    assert bars[6]["kind"] == "new" and bars[6]["type"] not in ("A", "B")
    assert bars[9]["kind"] == "silent" and bars[9]["type"] is None
    s = got["summary"]
    assert s["bars"] == 10 and s["heard_bars"] == 9 and s["types"] == 3
    assert s["lag"]["2"] < s["lag"]["1"]  # a two-bar loop: bars two apart are nearer than neighbours
