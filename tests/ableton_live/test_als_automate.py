"""Arrangement automation over a bounded bar range, read back and undone (zpkt.ableton_live.als.automate, zpkt#226)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest
from planted import FIXTURE, TRACK, planted_tree

from zpkt.ableton_live import als
from zpkt.ableton_live.als import automate as A

DECAP = ("plugin", "Decapitator")
EQ_ON = "Bands.0/ParameterA/IsOn"


def xml(tree) -> bytes:
    return ET.tostring(tree.getroot())


def test_a_ramp_over_8_bars_leaves_the_rest_alone(tmp_path):
    tree = planted_tree()
    was = als.current_value(tree, TRACK, DECAP, "Drive")
    got = A.write(tree, TRACK, DECAP, "Drive", 9, 16, [(0, 0.1), (32, 0.9)])
    assert got["before"] is None and got["range_beats"] == (32.0, 64.0)
    r = A.read(tree, TRACK, DECAP, "Drive", 32, 64)
    assert r["automated"] and r["points"][0] == (32.0, pytest.approx(was)) and (32.0, 0.1) in r["points"]
    evs = A.events(tree, TRACK, DECAP, "Drive")
    assert A.value_at(evs, "0", 0) == pytest.approx(was)  # before the range: as it was
    assert A.value_at(evs, "0", 48) == pytest.approx(0.5)  # halfway up the ramp
    assert A.value_at(evs, "0", 63.99) == pytest.approx(0.9, abs=0.001)
    assert A.value_at(evs, "0", 64) == pytest.approx(was) and A.value_at(evs, "0", 200) == pytest.approx(was)
    out = als.save(tree, tmp_path / "ramp.als")
    assert als.check(out, against=FIXTURE).problems == []


def test_a_second_write_keeps_the_first_and_undo_takes_each_back():
    tree = planted_tree()
    clean = xml(tree)
    one = A.write(tree, TRACK, DECAP, "Drive", 1, 4, [(0, 0.2), (16, 0.6)])
    after_one = xml(tree)
    two = A.write(tree, TRACK, DECAP, "Drive", 9, 9, [(0, 0.9), (2, 0.3)], shape="steps")
    evs = A.events(tree, TRACK, DECAP, "Drive")
    assert A.value_at(evs, "0", 8) == pytest.approx(0.4)  # bars 1-4's ramp is still there
    assert A.value_at(evs, "0", 15.99) == pytest.approx(0.6, abs=0.001)
    assert A.value_at(evs, "0", 33) == pytest.approx(0.9) and A.value_at(evs, "0", 35) == pytest.approx(0.3)
    assert two["before"] == one["after"]
    A.restore(tree, TRACK, DECAP, "Drive", two["before"])
    assert xml(tree) == after_one
    A.restore(tree, TRACK, DECAP, "Drive", one["before"])
    assert xml(tree) == clean  # no envelope again: byte for byte the set we started from


@pytest.mark.parametrize("shape", ["ramp", "steps"])
@pytest.mark.parametrize("first", [0.0, 4.0])
def test_a_write_that_starts_on_a_jump_leaves_the_ramp_up_to_it_alone(shape, first):
    tree = planted_tree()
    A.write(tree, TRACK, DECAP, "Drive", 5, 8, [(0, 0.2), (16, 0.8)])  # up to 0.8 on beat 32 ...
    A.write(tree, TRACK, DECAP, "Drive", 9, 12, [(0, 0.1), (16, 0.1)])  # ... and a jump down to 0.1 there
    before = A.events(tree, TRACK, DECAP, "Drive")
    A.write(tree, TRACK, DECAP, "Drive", 9, 9, [(first, 0.5)], shape=shape)
    evs = A.events(tree, TRACK, DECAP, "Drive")
    for beat in (15.0, 16.0, 20.0, 24.0, 31.0, 31.99, 36.0, 40.0, 47.0):  # outside the range: as it was
        assert A.value_at(evs, "0", beat) == pytest.approx(A.value_at(before, "0", beat)), beat
    assert A.value_at(evs, "0", 31.99) == pytest.approx(0.8, abs=0.001)
    beats = [t for t, _ in evs]
    assert max(beats.count(t) for t in beats) <= 2  # Live's own envelopes hold a jump as two events


def test_a_switch_steps_but_does_not_ramp():
    tree = planted_tree()
    eq = ("Eq8", 0)
    with pytest.raises(ValueError, match="cannot ramp"):
        A.write(tree, TRACK, eq, EQ_ON, 37, 37, [(0, 0)])
    A.write(tree, TRACK, eq, EQ_ON, 37, 37, [(0, 1)], shape="steps")
    evs = A.events(tree, TRACK, eq, EQ_ON)
    on = als.current_value(tree, TRACK, eq, EQ_ON)
    assert A.value_at(evs, "x", 140) == float(on) and A.value_at(evs, "x", 144) == 1.0
    assert A.value_at(evs, "x", 148) == float(on)


def test_mixer_volume_in_db():
    tree = planted_tree()
    A.write(tree, TRACK, "Mixer", "Volume", 1, 2, [(0, -6.0), (8, 0.0)], units="shown")
    r = A.read(tree, TRACK, "Mixer", "Volume", 0, 8)
    assert (0.0, pytest.approx(10 ** (-6 / 20))) in r["points"]
    with pytest.raises(ValueError, match="no shown units"):
        A.write(tree, TRACK, DECAP, "Drive", 1, 1, [(0, 0.5)], units="shown")


def test_bad_writes_change_nothing():
    tree = planted_tree()
    clean = xml(tree)
    for args, kw, msg in [
        ((3, 2, [(0, 0.5)]), {}, "bars"),
        ((1, 1, [(5, 0.5)]), {}, "points are beats"),
        ((1, 2, [(4, 0.5), (2, 0.5)]), {}, "non-decreasing"),
        ((1, 1, [(0, 9.0)]), {}, "outside"),
        ((1, 1, []), {}, "points"),
        ((1, 1, [(0, 0.5)]), {"shape": "smooth"}, "shape"),
    ]:
        with pytest.raises(ValueError, match=msg):
            A.write(tree, TRACK, DECAP, "Drive", *args, **kw)
    assert xml(tree) == clean


def test_cli_writes_a_checked_copy_and_its_undo(tmp_path):
    import json

    from planted import planted_set
    from typer.testing import CliRunner

    from zpkt.ableton_live.cli import app

    src = planted_set(tmp_path / "src.als")
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            [
                {
                    "track": TRACK,
                    "device": ["plugin", "Decapitator"],
                    "param": "Drive",
                    "bars": [9, 16],
                    "points": [[0, 0.1], [32, 0.9]],
                },
                {
                    "track": TRACK,
                    "device": "Mixer",
                    "param": "Volume",
                    "bars": [37, 37],
                    "points": [[0, -12]],
                    "shape": "steps",
                    "units": "shown",
                },
            ]
        )
    )
    runner = CliRunner()
    got = runner.invoke(
        app,
        [
            "als",
            "automate",
            str(src),
            str(tmp_path / "out.als"),
            "--spec",
            str(spec),
            "--undo",
            str(tmp_path / "undo.json"),
        ],
    )
    assert got.exit_code == 0, got.output
    tree = als.load(tmp_path / "out.als")
    assert A.read(tree, TRACK, DECAP, "Drive", 32, 64)["automated"]
    back = runner.invoke(
        app,
        [
            "als",
            "automate",
            str(tmp_path / "out.als"),
            str(tmp_path / "back.als"),
            "--spec",
            str(tmp_path / "undo.json"),
        ],
    )
    assert back.exit_code == 0, back.output
    assert als.xml_hash(tmp_path / "back.als") == als.xml_hash(src)
