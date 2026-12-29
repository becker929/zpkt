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
    assert [orders.plain(e) for e in edits] == [
        "Kick bus level at -2 dB", "Drive of Saturator on Kick bus at 6", "Pad panned 0.5 right", "Saturator added to Kick bus",
        "Hats muted",
    ]  # fmt: skip
    assert not left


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
        ("song.tracks[2].create_midi_clip(0, 16)", "a track by its number"),
        ("song.create_midi_track(-1)", "a new track"),
        ("browser.load_item(item)", "a new device or sound"),
        ("def write(t):\n    t.clip_slots[0].clip.add_new_notes(notes)", "notes, in code that is not read"),
    ],
)
def test_what_has_no_edit_is_counted(code: str, left: str) -> None:
    edits, counts = from_live.read(code)
    assert edits == [] and counts[left] >= 1


def test_code_that_was_cut_short_is_read_as_far_as_it_goes() -> None:
    assert told('track("Hats").mute = True\nfor t in song.tracks:\n    if t.name ==') == ["Hats muted"]
    assert told("no code at all (") == []


@pytest.mark.parametrize(
    ("code", "plain"),
    [
        ('t = find_track("Bass")\nclip = t.create_midi_clip(16.0, 32.0)\nclip.add_new_notes(notes)', ["New notes on Bass in bars 5 to 12"]),
        ('for at in (0, 16, 32):\n    find_track("Bass").create_midi_clip(at, 16)', ["New notes on Bass in bars 1 to 12"]),
        ('t = find_track("Hats")\nfor c in t.arrangement_clips:\n    c.gain = 0.4', ["Audio of Hats changed"]),
        ('song.create_midi_track(-1)\nt = song.tracks[-1]\nt.name = "Riser"\nt.create_midi_clip(0, 4)',
         ["A new track, Riser", "New notes on Riser in bar 1"]),
        ('load_to(find_track("Kick"), browser.audio_effects, "Saturator")', ["Saturator added to Kick"]),
        ('song.view.selected_track = find_track("Kick")\nitem = find_item(browser.audio_effects, "Compressor")\nbrowser.load_item(item)',
         ["Compressor added to Kick"]),
        ('t = find_track("Kick")\nd = next(d for d in t.devices if d.name == "Comp")\nfor p in d.parameters:\n    if p.name == "Threshold":\n'
         "        p.value = -18", ["Threshold of Comp on Kick at -18"]),
        ('d = find_track("Kick").devices[1]\nps = {p.name: p for p in d.parameters}\nps["Drive"].value += 0.1',
         ["Drive of device 2 on Kick up by 0.1"]),
        ('find_track("Kick").devices[0].parameters[0].value = 0', ["device 1 on Kick switched off"]),
        ('d = find_track("Lead").devices[0]\np = next(p for p in d.parameters if p.name == "Cutoff")\n'
         'env = find_track("Lead").create_midi_clip(0, 32).create_automation_envelope(p)\nenv.insert_step(0, 0, 0.2)',
         ["New notes on Lead in bars 1 to 8", "Lead: Cutoff of device 1 drawn over time in bars 1 to 8"]),
        ('def track(name):\n    for t in song.tracks:\n        if t.name == name:\n            return t\ndef turn(name, by):\n'
         '    track(name).mixer_device.volume.value += by\nturn("Hats", -0.05)\nturn("Clap", 0.025)',
         ["Hats 2 dB quieter", "Clap 1 dB louder"]),
        ('for t in song.tracks:\n    if t.name == "Hats":\n        hats = t\nhats.mute = True', ["Hats muted"]),
    ],
)  # fmt: skip
def test_what_only_an_agent_can_make_is_told_too(code: str, plain: list[str]) -> None:
    edits, left = from_live.read("exec " + shlex.quote(code))
    assert [orders.plain(edit) for edit in edits] == plain and not left


@pytest.mark.parametrize(
    ("command", "plain"),
    [
        ("device load Kick Saturator --category audio_effects", ["Saturator added to Kick"]),
        ("device set Kick --device Comp --param Threshold=-18 --param Ratio=4",
         ["Threshold of Comp on Kick at -18", "Ratio of Comp on Kick at 4"]),
        ("clip create Bass --chords Dm9 --start 16 --beats 16", ["New notes on Bass in bars 5 to 8"]),
    ],
)  # fmt: skip
def test_commands_are_told_as_edits(command: str, plain: list[str]) -> None:
    edits, left = from_live.read(command)
    assert [orders.plain(edit) for edit in edits] == plain and not left


def test_a_knob_by_its_number_tells_a_person_nothing() -> None:
    assert from_live.read('find_track("Hats").devices[1].parameters[3].value = 0.4') == ([], {"a device's knob": 1})


def test_code_that_goes_round_and_round_comes_to_an_end() -> None:
    code = (
        "def f(x):\n" + "    for a in range_of:\n        f(a)\n" * 3 + "    f(x)\nf(1)\nfind_track('Hats').mute = True"
    )
    assert told(code) == ["Hats muted"]


def test_a_track_by_its_number_has_a_name_where_live_told_it() -> None:
    code = "for i in range(2):\n    song.tracks[i].mute = True\nsong.tracks[5].create_midi_clip(0, 16)"
    edits, left = from_live.read(code, {"0": "Kick", "1": "Hats"})
    assert [orders.plain(e) for e in edits] == ["Kick muted", "Hats muted"] and left == {"a track by its number": 1}
    edits, left = from_live.read("device load 1 Saturator", {"0": "Kick", "1": "Hats"})
    assert [orders.plain(e) for e in edits] == ["Saturator added to Hats"] and not left
    made = "song.create_midi_track(3)\nsong.tracks[3].name = 'Riser'"
    assert told(made) == ["A new track, Riser"]


def test_a_list_that_nobody_knows_gives_no_numbers() -> None:
    assert told("for i, t in enumerate(song.tracks):\n    song.tracks[i].mute = True") == []
