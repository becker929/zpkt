"""Serum 2 state codec: round trip, preset conversion, mod slots (no plug-in needed)."""

import pytest

cbor2 = pytest.importorskip("cbor2")
pytest.importorskip("zstandard")

from zpkt.ableton_live.serum2 import state as st  # noqa: E402


def _blob(data, **header):
    return st.encode(st.XferBlob({"component": "processor", "product": "Serum2", **header}, 2, data))


def test_round_trip_and_hash():
    raw = _blob({"Global0": {"plainParams": {"kParamMasterVolume": 0.5}}})
    b = st.decode(raw)
    assert b.data["Global0"]["plainParams"]["kParamMasterVolume"] == 0.5
    assert st.encode(b) == raw  # same data -> same bytes, hash recomputed identically
    import hashlib

    comp_start = raw.index(b"\x28\xb5\x2f\xfd")
    assert b.header["hash"] == hashlib.md5(raw[comp_start:]).hexdigest()


def test_preset_to_processor_drops_preset_fields():
    preset = _blob({"Osc": [1], "presetName": "X", "tags": ["a"], "version": 9.0}, fileType="SerumPreset")
    template = _blob({"version": 11.0, "product": "Serum2"})
    out = st.decode(st.preset_to_processor(preset, template))
    assert "presetName" not in out.data and "tags" not in out.data
    assert out.data["version"] == 11.0 and out.data["Osc"] == [1]
    assert "fileType" not in out.header


def test_mod_slot_shape():
    s = st.mod_slot("env2", "Oscillator", "kParamCoarsePit", 7, 24)
    assert s["source"] == [3, 0] and s["plainParams"] == {"kParamAmount": 24.0}
    assert st.MOD_SOURCES["lfo1"] == 6 and st.MOD_SOURCES["macro1"] == 25


def test_line_seconds_tempo_transpose_and_velocity():
    from zpkt.ableton_live.serum2.cli import _find_line, line_seconds

    line = {
        "bars": 1,
        "steps": [{"pitch": 41, "velocity": 120, "gate": 0.5}, "~"]
        + [None] * 2
        + [{"pitch": 41, "velocity": 70}]
        + [None] * 11,
    }
    notes = line_seconds(_find_line({"lines": {"bass": line}}, "bass"), 120.0, [0, 2])
    # 120 BPM: a beat is 0.5 s, a 16th 0.125 s; the first note holds one step and half the next.
    assert notes[0] == (41, 0.0, 0.1875, 120)
    assert notes[1][0] == 41 and notes[1][1] == 0.5 and notes[1][3] == 70
    assert notes[2][0] == 43 and notes[2][1] == 2.0  # second pass a whole tone up, one bar later
    assert len(notes) == 4
    with pytest.raises(ValueError):
        line_seconds(line, 5.0, [0])


def test_find_line_needs_a_name_when_not_a_line():
    import typer

    from zpkt.ableton_live.serum2.cli import _find_line

    with pytest.raises(typer.BadParameter):
        _find_line({"tempo": 124}, None)
    with pytest.raises(typer.BadParameter):
        _find_line({"a": {"b": 1}}, "bass")
