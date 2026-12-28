"""zpkt.ableton_live.chop: words set on the grid, never stretched, never overlapping."""

from __future__ import annotations

import itertools

import pytest

from zpkt.ableton_live import chop

TEMPO = 120.0  # a beat is half a second


def w(name, at, a, b, src="v.wav"):
    return {"source": src, "name": name, "at": at, "in": a, "out": b, "bpm": None, "gain_db": 0.0}


WORDS = [w("baby", 0.1, 0.0, 0.3), w("head", 0.9, 0.3, 0.5), w("head", 1.3, 0.5, 0.6), w("…", 1.5, 0.6, 0.9),
         w("true", 2.2, 0.9, 1.4), w("love", 3.1, 1.4, 1.6)]  # fmt: skip


def test_words_join_pieces_and_drop_gaps():
    ws = chop.words(WORDS)
    assert [(x["name"], x["in"], x["out"]) for x in ws] == [
        ("baby", 0.0, 0.3), ("head", 0.3, 0.6), ("true", 0.9, 1.4), ("love", 1.4, 1.6),
    ]  # fmt: skip


def test_on_grid_keeps_order_and_never_overlaps():
    placed = chop.on_grid(chop.words(WORDS), grid=0.5, at=0.0, tempo=TEMPO)
    assert [x["at"] for x in placed] == [0.0, 1.0, 2.0, 3.0]
    for a, b in itertools.pairwise(placed):
        assert a["at"] + (a["out"] - a["in"]) * TEMPO / 60 <= b["at"] + 1e-9
    assert all(x["bpm"] is None for x in placed)  # chopped, not stretched
    crowded = chop.on_grid([w("a", 0.0, 0, 0.1), w("b", 0.1, 0.1, 0.2)], grid=1.0, at=0.0, tempo=TEMPO)
    assert [x["at"] for x in crowded] == [0.0, 1.0]


def test_in_steps_cuts_a_long_word_to_its_step():
    placed = chop.in_steps(chop.words(WORDS), every=0.5, at=4.0, tempo=TEMPO)
    assert [x["at"] for x in placed] == [4.0, 4.5, 5.0, 5.5]
    true = placed[2]
    assert true["out"] - true["in"] == pytest.approx(0.25 - chop.SPACE_S) and true["fade_out"] > 0


def test_pattern_places_words_by_name_and_repeats():
    steps = ["true", None, "love", None]
    placed = chop.pattern(chop.words(WORDS), steps, grid=0.5, at=8.0, tempo=TEMPO, repeat=2)
    assert [(x["name"], x["at"]) for x in placed] == [("true", 8.0), ("love", 9.0), ("true", 10.0), ("love", 11.0)]
    assert placed[0]["out"] - placed[0]["in"] == pytest.approx(0.5 - chop.SPACE_S)  # rang through the rest
    with pytest.raises(ValueError, match="nope"):
        chop.pattern(chop.words(WORDS), ["nope"], grid=0.5, at=0.0, tempo=TEMPO)


def test_phrases_stay_whole_and_start_on_the_grid():
    rs = [w("baby", 0.1, 0.0, 0.3), w("yeah", 0.4, 0.3, 0.6), w("…", 0.7, 0.6, 1.0), w("true", 1.3, 1.0, 1.4),
          w("love", 2.1, 1.4, 1.6)]  # fmt: skip
    ph = chop.phrases(rs)
    assert [[x["name"] for x in p] for p in ph] == [["baby", "yeah"], ["true", "love"]]
    placed = chop.phrases_on_grid(rs, grid=1.0, at=0.0, tempo=TEMPO)
    assert [(x["name"], x["at"], x["in"]) for x in placed] == [("baby yeah", 0.0, 0.0), ("true love", 1.0, 1.0)]
    assert placed[0]["out"] == pytest.approx(0.5 - chop.SPACE_S)  # 0.6 s is longer than its beat: cut before the next
    assert placed[1]["out"] == 1.6  # the last phrase rings out
    assert all(x["bpm"] is None for x in placed)
    roomy = chop.phrases_on_grid(rs, grid=2.0, at=0.0, tempo=TEMPO)  # two beats each: nothing cut
    assert [x["out"] for x in roomy] == [0.6, 1.6]


def test_lines_of_a_legato_take_start_where_told():
    rs = [w("baby", 0.0, 0.0, 0.3), w("yeah", 0.6, 0.3, 0.6), w("baby", 1.2, 0.6, 0.9), w("love", 1.8, 0.9, 1.2)]
    assert len(chop.phrases(rs)) == 1  # no pause anywhere
    ph = chop.phrases(rs, starts=[0.6])
    assert [[x["name"] for x in p] for p in ph] == [["baby", "yeah"], ["baby", "love"]]
    placed = chop.phrases_on_grid(rs, grid=4.0, at=0.0, tempo=TEMPO, starts=[0.6])
    assert [(x["at"], x["in"], x["out"]) for x in placed] == [(0.0, 0.0, 0.6), (4.0, 0.6, 1.2)]


def test_words_from_the_take_come_whole():
    found = {"words": [{"word": "joy", "cut": 2.347, "end": 2.848}, {"word": "Baby", "cut": 2.848, "end": 3.2},
                       {"word": "yeah", "cut": 3.245, "end": 3.57}, {"word": "you", "cut": 3.575, "end": 3.78}]}  # fmt: skip
    sound = w("baby", 0.0, 2.953, 3.245)  # a slice that cut the word
    ws = chop.words_from(found, sound, 2.8, 3.6, pre_s=0.02)
    assert [(x["name"], x["in"], x["out"]) for x in ws] == [
        ("baby", pytest.approx(2.828), 3.245), ("yeah", pytest.approx(3.225), 3.575), ("you", pytest.approx(3.555), 3.78)
    ]  # fmt: skip
    placed = chop.in_steps(ws, every=2.0, at=0.0, tempo=TEMPO)
    assert [x["at"] for x in placed] == [0.0, 2.0, 4.0]


def test_after_each_starts_on_the_next_beat_after_the_word_before_ends():
    w = {"source": "/a.wav", "name": "w", "at": 0.0, "bpm": 120.0}
    ws = [
        {**w, "in": 0.0, "out": 0.3},
        {**w, "in": 1.0, "out": 1.7},
        {**w, "in": 2.0, "out": 2.5},
        {**w, "in": 3.0, "out": 3.1},
    ]
    got = chop.after_each(ws, at=4.0, tempo=120.0)  # a beat is 0.5 s
    assert [r["at"] for r in got] == [4.0, 5.0, 7.0, 8.0]
    assert [round(r["out"] - r["in"], 3) for r in got] == [0.3, 0.7, 0.5, 0.1]


def test_after_each_pads_both_sides_of_every_word():
    w = {"source": "/a.wav", "name": "w", "at": 0.0, "bpm": 120.0}
    got = chop.after_each(
        [{**w, "in": 0.005, "out": 0.3}, {**w, "in": 1.0, "out": 1.2}], at=0.0, tempo=120.0, pad_s=0.01
    )
    assert [round(r["in"], 3) for r in got] == [0.0, 0.99]
    assert [round(r["out"], 3) for r in got] == [0.31, 1.21]


def test_sung_grid_finds_the_sung_tempo_and_keeps_the_rhythm() -> None:
    beat = 60 / 157
    starts = [
        2.0 + b * beat + j
        for b, j in ((0, 0.01), (0.5, -0.01), (1, 0.0), (2, 0.012), (2.5, -0.008), (4, 0.0), (4.1, 0.0))
    ]
    tempo, beats = chop.sung_grid(starts)
    assert abs(tempo - 157) < 3
    assert beats == [0.0, 0.5, 1.0, 2.0, 2.5, 4.0, None]
