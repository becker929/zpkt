"""Tidying a MIDI clip (Anthony, 7 December 2026: "Build some clean up tools"): what zpkt.ableton_live.tidy finds and does,
and midi.look / midi.tidy on FakeLive, where an agent may tidy and undo takes it back."""

from __future__ import annotations

import pytest

from zpkt.app.bus import Command
from zpkt.ableton_live import steps, tidy

# MonoSaw 5's line in HW003 (7 December 2026), as Live had it: on the 16th grid, rough ends, and the phrases of
# bars 9, 11 and 12-13 a 16th late, an 8th late and a 16th early against the figure (beat 1, beat 2½)
MESSY = [
    [31, 0, 1.583, 120], [29, 1.5, 6.202, 121], [29, 8, 1.672, 120], [28, 9.5, 1.44, 126], [24, 11, 4.957, 119],
    [24, 16, 1.461, 125], [26, 17.5, 1.471, 120], [23, 19, 3.965, 119], [28, 23, 1.019, 119], [21, 24, 8.298, 120],
    [28, 32.25, 1.661, 122], [26, 33.75, 6.568, 125], [31, 40.5, 1.629, 118], [24, 42, 6.571, 117],
    [26, 47.75, 1.524, 119], [24, 49.25, 6.578, 119], [24, 56, 1.448, 122], [23, 57.5, 6.612, 127],
    [21, 64, 7.952, 124],
]  # fmt: skip


def kinds(found):
    return [f["kind"] for f in found["findings"]]


def test_look_finds_the_rough_ends_and_the_phrases_off_the_figure():
    seen = tidy.look(MESSY, 72)
    assert seen["figure"]["at"] == [0.0, 1.5]
    assert kinds(seen) == ["overlap", "gap", "shifted", "shifted", "shifted"]
    shifted = [f["words"] for f in seen["findings"] if f["kind"] == "shifted"]
    assert shifted == [
        "bar 9: 2 onsets a 16th late against the figure",
        "bar 11: 2 onsets an 8th late against the figure",
        "bars 12-13: 2 onsets a 16th early against the figure",
    ]
    assert seen["lines"][10] == "bar 9 beat 1¼  E0  1.66  v122"


def test_align_then_legato_leaves_the_figure_clean():
    after, said = tidy.apply(MESSY, [{"op": "align"}, {"op": "legato"}], 72)
    assert said[0].startswith("aligned 3 phrases") and said[1] == "legato: 11 overlaps cut, 7 gaps closed"
    assert tidy.look(after, 72)["findings"] == []
    starts = [s for _, s, _, _ in after]
    assert starts[10:16] == [32.0, 33.5, 40.0, 41.5, 48.0, 49.5]  # back on beat 1 and beat 2½
    assert [p for p, *_ in after] == [p for p, *_ in MESSY]  # no pitch changes


def test_the_other_moves():
    ns = [[60, 0.1, 0.5, 90], [60, 0.3, 0.5, 100], [62, 1.0, 0.05, 30], [64, 2.0, 1.0, 50]]
    q, _ = tidy.apply(ns, [{"op": "quantize"}], 4)
    assert [s for _, s, _, _ in q] == [0.0, 0.25, 1.0, 2.0]
    assert len(tidy.apply(ns, [{"op": "drop_short"}], 4)[0]) == 3
    merged, said = tidy.apply(ns, [{"op": "merge_doubled"}], 4)
    assert said == ["merged 1 doubled notes"] and [n for n in merged if n[0] == 60] == [(60, 0.1, 0.7, 100)]
    assert {v for *_, v in tidy.apply(ns, [{"op": "velocity", "to": 100}], 4)[0]} == {100}
    moved, _ = tidy.apply(ns, [{"op": "shift", "bars": [1, 1], "by": 0.5}], 8, bar1=1)
    assert moved[0][1] == pytest.approx(0.6)
    for bad in ([], [{"op": "explode"}], [{"op": "quantize", "grid": 0}], [{"op": "velocity"}]):
        with pytest.raises(ValueError):
            tidy.check_ops(bad)


# ---- on the bus ------------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(steps.time, "sleep", lambda s: None)


def ask(rig, kind, args=None, who="you"):
    return rig.desk.bus.submit(Command(kind, who, args or {}))


@pytest.fixture()
def line(rig):
    """A MIDI track with one 18-bar clip holding the messy line."""
    assert ask(rig, "steps.new_track", {"name": "Line", "instrument": "Operator"})[0] == 200
    steps.restore(rig.desk.conn, "Line", 1, 18, MESSY, "take")
    return rig


def notes_now(rig, name="Line"):
    clip = rig.track(name).arrangement_clips[0]
    return sorted((n.pitch, round(n.start_time, 4), round(n.duration, 4)) for n in clip._notes)


def test_an_agent_looks_previews_tidies_and_undo_puts_the_notes_back(line):
    rig = line
    was = notes_now(rig)
    code, seen = ask(rig, "midi.look", {"track": "Line"}, who="agent")
    assert code == 200 and seen["clip"] == {"track": "Line", "name": "take", "bars": [1, 18], "beats": 72.0}
    assert "shifted" in kinds(seen)
    ops = [{"op": "align"}, {"op": "legato"}]
    code, seen = ask(rig, "midi.look", {"track": "Line", "bar": 3, "ops": ops}, who="agent")
    assert code == 200 and seen["preview"]["findings"] == [] and notes_now(rig) == was  # a preview changes nothing
    code, did = ask(rig, "midi.tidy", {"track": "Line", "ops": ops, "why": "on the figure"}, who="agent")
    assert code == 200 and did["changed"] is True and did["left"] == [], did
    assert notes_now(rig) != was and (26, 48.0, 1.5) in notes_now(rig)
    row = rig.desk.history.entries[-1]
    assert (row["k"], row["what"], row["track"], row["bar"], row["bars"]) == ("steps", "tidy", "Line", 1, 18)
    assert ask(rig, "history.undo")[0] == 200 and notes_now(rig) == was
    assert ask(rig, "history.redo")[0] == 200 and (26, 48.0, 1.5) in notes_now(rig)


def test_tidy_refuses_what_undo_could_not_put_back_and_asks_for_which_clip(line):
    rig = line
    assert ask(rig, "midi.tidy", {"track": "Line", "ops": [{"op": "legato"}]}, who="agent")[0] == 200
    track = rig.track("Line")
    track.create_midi_clip(73.0, 4.0)  # a second clip, not on a bar line
    code, got = ask(rig, "midi.look", {"track": "Line"})
    assert code == 400 and "say which with 'bar'" in got["error"]
    code, got = ask(rig, "midi.tidy", {"track": "Line", "bar": 20, "ops": [{"op": "legato"}]})
    assert code == 409 and "whole bars" in got["error"]
    assert ask(rig, "midi.tidy", {"track": "Line", "ops": [{"op": "nope"}]})[0] == 400
    assert ask(rig, "midi.look", {"track": "mon kick"})[0] == 403  # never a monitor track
