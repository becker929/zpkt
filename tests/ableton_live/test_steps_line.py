"""Monophonic lines in zpkt.ableton_live.steps and accents, ties and transposition in riff.sequence (zpkt#227)."""

import itertools

import pytest

from zpkt.ableton_live import riff, steps
from zpkt.ableton_live.panel_base import PanelError

T = steps.TIE


def dotted_bass():
    """A 1-bar dotted-eighth bassline on C1 (36) with an accent every third note and one tied note."""
    cells = [None] * 16
    for i, k in enumerate(range(0, 16, 3)):  # dotted eighths: steps 1, 4, 7, 10, 13, 16
        cells[k] = {"pitch": 36 if i % 2 == 0 else 48, "velocity": 127 if i % 3 == 0 else 90}
    cells[13] = T  # the note on step 13 (index 12) is held one more step
    cells[14] = None
    return {"bars": 1, "steps": cells, "gate": 0.5}


def test_to_notes_ties_gates_and_no_overlap():
    notes = steps.line_to_notes(dotted_bass())
    assert [round(s / 0.25) for _, s, _, _ in notes] == [0, 3, 6, 9, 12, 15]
    by = {round(s / 0.25): n for n, s in zip(notes, [n[1] for n in notes], strict=True)}
    assert by[12][2] == pytest.approx(1.5 * 0.25)  # one tie + a half-step gate
    assert by[0][2] == pytest.approx(0.5 * 0.25)
    assert [v for *_, v in notes] == [127, 90, 90, 127, 90, 90]
    for a, b in itertools.pairwise(notes):
        assert a[1] + a[2] <= b[1] + 1e-9  # monophonic: no overlap


def test_round_trip():
    line = steps.check_line(dotted_bass())
    back = steps.line_from_notes(steps.line_to_notes(line), 1)
    assert back["off_grid"] == 0 and back["overlaps"] == 0
    assert back["gate"] == line["gate"]
    assert back["steps"] == line["steps"]
    assert steps.line_to_notes(back) == steps.line_to_notes(line)


def test_own_gate_and_bare_pitches():
    line = {"bars": 1, "steps": ["C1", T, T, 43] + [None] * 11 + [{"pitch": 36, "velocity": 60, "gate": 1.0}]}
    notes = steps.line_to_notes(line)
    assert notes[0] == (36, 0.0, round(2.5 * 0.25, 6), 100)
    assert notes[-1] == (36, 3.75, 0.25, 60)
    back = steps.line_from_notes(notes, 1)
    assert back["steps"][15] == {"pitch": 36, "velocity": 60, "gate": 1.0}
    assert back["steps"][1:3] == [T, T]


def test_from_notes_counts_off_grid_and_overlaps():
    notes = [(36, 0.0, 1.0, 100), (38, 0.5, 0.1, 100), (40, 0.6, 0.1, 100), (41, 0.6 + 0.02, 0.1, 100)]
    back = steps.line_from_notes(notes, 1)
    assert back["overlaps"] == 1  # the first note runs over the second
    assert back["off_grid"] == 2  # 0.6 is 2.4 steps (off the grid); a second note there too
    assert back["steps"][1] == T and back["steps"][2] == {"pitch": 38, "velocity": 100}
    assert back["gate"] == 0.4 and back["steps"][0]["gate"] == 1.0  # cut to the next note: a full last step


def test_across_transposes_each_pass():
    notes = steps.line_across(dotted_bass(), [0, 0, 5, 7])
    assert len(notes) == 24
    assert notes[6][1] == 4.0 and notes[6][0] == 36
    assert notes[12][1] == 8.0 and notes[12][0] == 41
    assert notes[18][0] == 43


def test_bad_lines():
    with pytest.raises(ValueError, match="tie"):
        steps.check_line({"bars": 1, "steps": [T] + [None] * 15})
    with pytest.raises(ValueError, match="after a rest"):
        steps.check_line({"bars": 1, "steps": [36, None, T] + [None] * 13})
    with pytest.raises(ValueError, match="16"):
        steps.check_line({"bars": 1, "steps": [36]})
    with pytest.raises(ValueError, match="127"):
        steps.line_to_notes({"bars": 1, "steps": [120] + [None] * 15}, transpose=12)


def test_write_line_is_one_restore(monkeypatch):
    seen = {}

    def fake_restore(live, track, bar, bars, notes, name=None):
        seen.update(track=track, bar=bar, bars=bars, notes=notes, name=name)
        return {"was": None}

    monkeypatch.setattr(steps, "restore", fake_restore)
    out = steps.write_line(object(), "Bass", 9, dotted_bass(), [0, 5], name="bass")
    assert out == {"was": None}
    assert seen["bar"] == 9 and seen["bars"] == 2 and len(seen["notes"]) == 12 and seen["name"] == "bass"


def test_sequence_accents_and_ties():
    notes, period = riff.sequence("A1! ~ - A1 C2!", every=0.25, gate=0.5, velocity=90)
    assert period == 1.25
    assert notes[0] == [45, 0.0, 0.375, 127]  # accented, held one more step: 0.25 * 0.5 + 0.25
    assert notes[1] == [45, 0.75, 0.125, 90]
    assert notes[2][3] == 127
    with pytest.raises(PanelError, match="tie"):
        riff.sequence("- ~ A")


def test_riff_transposes_passes():
    out, beats = riff.riff({"seq": "C1 - - -", "every": 1, "beats": 16, "transpose": [0, 0, 5, 7]})
    assert beats == 16
    assert [p for p, *_ in out] == [36, 36, 41, 43]
    with pytest.raises(PanelError, match="transpose"):
        riff.riff({"seq": "C1", "transpose": "up"})
