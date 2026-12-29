"""zpkt.daw.from_live: what an agent did in Live, as edits of zpkt daw."""

from __future__ import annotations

import json
import shlex

import pytest

from zpkt.daw import from_live, orders


def told(text: str) -> list[str]:
    return [orders.plain(edit) for edit in from_live.read(text)[0]]


@pytest.mark.parametrize(
    ("code", "plain"),
    [
        ('find_track("Hats").mixer_device.volume.value = 0.85', ["Hats level at 0 dB"]),
        ('t = next(t for t in song.tracks if t.name == "Hats")\nt.mixer_device.volume.value -= 0.05', ["Hats 2 dB quieter"]),
        ('hats = [t for t in song.tracks if t.name == "Hats"][0]\nv = hats.mixer_device.volume\nv.value = max(0.0, v.value - 0.075)',
         ["Hats 3 dB quieter"]),
        ('for t in song.tracks:\n    if t.name in ("Hats", "Clap"):\n        t.mixer_device.panning.value = -0.2\n    elif t.name == "Ride":\n'
         "        t.mute = True", ["Hats panned 0.2 left", "Clap panned 0.2 left", "Ride muted"]),
        ('by = {t.name: t for t in song.tracks}\nfor name, way in {"Kick": 0.8, "Bass": 0.75}.items():\n    by[name].mixer_device.volume.value = way',
         ["Kick level at -2 dB", "Bass level at -4 dB"]),
        ('by["Pad"].mixer_device.volume.value = db_to_fader(-9)\nsong.master_track.mixer_device.volume.value = 0.825',
         ["Pad level at -9 dB", "Main level at -1 dB"]),
        ("song.tempo = 128", ["Tempo to 128 BPM"]),
    ],
)  # fmt: skip
def test_code_for_live_is_told_as_edits(code: str, plain: list[str]) -> None:
    assert told("exec " + shlex.quote(code)) == plain
    assert (
        told(
            f"cd x && python3 - <<'EOF'\nfrom zpkt.live import LiveConnection\nLiveConnection().execute('''{code}''')\nEOF"
        )
        == plain
    )


def test_the_steps_of_the_app_are_told_as_edits() -> None:
    steps = [
        {"set": "Kick bus/volume", "to": 0.8}, {"set": "Kick bus/Saturator/Drive", "to": 6.0}, {"set": "Pad/pan", "to": 0.5},
        {"add": "Saturator", "track": "Kick bus"}, {"code": "find_track('Hats').mute = True", "does": "mutes the hats"},
    ]  # fmt: skip
    edits, left = from_live.read(json.dumps({"why": "x", "steps": steps}))
    assert [orders.plain(e) for e in edits] == ["Kick bus level at -2 dB", "Pad panned 0.5 right", "Hats muted"]
    assert left == {"a device's knob": 1, "a new device or sound": 1}


def test_what_is_written_twice_counts_once() -> None:
    assert told('t = track("Hats")\nt.mixer_device.volume.value = 0.8\nt.mixer_device.volume.value = 0.75') == [
        "Hats level at -4 dB"
    ]


@pytest.mark.parametrize(
    ("code", "left"),
    [
        ("song.tracks[3].mixer_device.volume.value = 0.7", "a track by its number"),
        ('t = track("Hats")\nt.mixer_device.volume.value = worked_out(t)', "a value that the code works out"),
        ('track("Hats").devices[1].parameters[3].value = 0.4', "a device's knob"),
        ('track("Hats").create_midi_clip(0, 16)', "notes"),
    ],
)
def test_what_has_no_edit_is_counted(code: str, left: str) -> None:
    edits, counts = from_live.read(code)
    assert edits == [] and counts[left] >= 1


def test_code_that_was_cut_short_is_read_as_far_as_it_goes() -> None:
    assert told('track("Hats").mute = True\nfor t in song.tracks:\n    if t.name ==') == ["Hats muted"]
    assert told("no code at all (") == []
