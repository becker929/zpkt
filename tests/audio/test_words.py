"""zpkt.audio.words without the speech model: tokens as Parakeet gives them, cuts moved onto onsets over a bed
that never goes quiet, and pieces that lose nothing."""

from __future__ import annotations

import itertools

import numpy as np
import pytest
import soundfile as sf

from zpkt.audio import words

SR = 16000


def sung(starts, length=0.3, seconds=3.0, bed_db=-12.0):
    """Tones ('words') starting at `starts`, each `length` s, over a quieter steady hum: no silence anywhere."""
    t = np.arange(int(seconds * SR)) / SR
    y = 10 ** (bed_db / 20) * 0.5 * np.sin(2 * np.pi * 220 * t)
    for i, s in enumerate(starts):
        k = (t >= s) & (t < s + length)
        y[k] += 0.5 * np.sin(2 * np.pi * (600 + 150 * i) * t[k]) * np.minimum(1.0, (t[k] - s) / 0.005)
    return y.astype("float32")


def test_tokens_join_into_words_without_punctuation():
    toks = [[" B", 0.0, 0.08], ["aby", 0.08, 0.3], [",", 0.3, 0.38], [" is", 0.4, 0.5], ["?", 0.5, 0.6]]
    assert [(w["word"], w["stt"]) for w in words.words_of(toks)] == [("Baby", [0.0, 0.3]), ("is", [0.4, 0.5])]


def test_cuts_move_onto_the_onsets_and_runs_on_to_the_next_word_when_nothing_is_quiet():
    starts = [0.5, 0.8, 1.6]  # the second follows the first with no gap; a pause before the third
    y = sung(starts)
    late = [[" one", 0.56, 0.8], [" two", 0.88, 1.1], [" three", 1.68, 1.9]]  # speech to text is 60-80 ms late
    ws = words.place(y, SR, late)
    assert [w["word"] for w in ws] == ["one", "two", "three"]
    for w, s in zip(ws, starts, strict=True):
        assert w["cut"] == pytest.approx(s, abs=0.012), w  # on the onset, not on the 80 ms grid
        assert w["how"] == "onset"
    assert ws[0]["rise_db"] > 3 and ws[2]["rise_db"] > 3  # out of the hum (the second is as loud as the first)
    assert ws[0]["end"] == ws[1]["cut"] and not ws[0]["gap"]  # legato: runs on to the next word
    assert ws[1]["gap"] and ws[1]["end"] == pytest.approx(1.1, abs=0.05)  # ends where it falls 10 dB, not at 1.6


def test_pieces_cover_the_stretch_end_to_end():
    ws = [{"word": "Is", "cut": 0.5, "end": 0.8}, {"word": "it", "cut": 0.8, "end": 1.0},
          {"word": "true", "cut": 1.6, "end": 1.61}, {"word": "Love", "cut": 2.0, "end": 2.6}]  # fmt: skip
    got = words.pieces(ws, 0.3, 2.4, 0.02)
    assert got[0] == (0.3, 0.5, words.BETWEEN) and got[-1] == (2.0, 2.4, "love")
    assert all(a[1] == b[0] for a, b in itertools.pairwise(got))  # end to end
    assert [n for *_, n in got] == ["…", "is", "it", "…", "…", "love"]  # 'true' (10 ms) went to the piece before
    assert words.pieces(ws, 2.1, 2.3, 0.02) == [(2.1, 2.3, "love")]  # inside one word


def test_find_keeps_its_answer_per_file(tmp_path, monkeypatch):
    path = tmp_path / "v.wav"
    sf.write(str(path), sung([0.5]), SR)
    calls = []
    monkeypatch.setattr(
        words, "transcribe", lambda p: calls.append(p) or {"text": "one", "tokens": [[" one", 0.5, 0.8]]}
    )
    first, again = words.find(path, tmp_path / "kept"), words.find(path, tmp_path / "kept")
    assert first["fresh"] and not again["fresh"] and len(calls) == 1
    assert again["words"] == first["words"] and again["text"] == "one"
