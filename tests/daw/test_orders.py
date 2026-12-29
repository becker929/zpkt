"""zpkt.daw.orders: a message taken apart into every edit that it asks for."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from scripts.score_plain_edits import ASKS, made_up

from zpkt.daw import orders, say, words
from zpkt.daw.model import Project

GIVEN = json.loads(ASKS.read_text())
ORDERS = [a for a in [*GIVEN["asks"], *GIVEN["unseen"]] if isinstance(a["want"], list)]


@pytest.fixture
def song(tmp_path: Path) -> Project:
    return orders.song_of(say.mix_of(made_up(GIVEN["song"], tmp_path / "asks")))


def edits(song: Project, message: str) -> list[str]:
    return [orders.plain(edit) for row in orders.taken(song, message) for edit in row["edits"]]


def test_the_right_edit_is_among_the_readings_of_nearly_every_order(song: Project) -> None:
    """So that an approved edit is found in its words. The asks are the ones that `zpkt daw say` is scored on."""
    there = 0
    for ask in ORDERS:
        rows = orders.readings(song, words.read(song, ask["say"]))
        there += any(orders.same(song, row["lines"], ask["want"]) for row in rows)
    assert there >= 110, (there, len(ORDERS))


def test_nearly_every_order_is_read_right_and_whole(song: Project) -> None:
    right = 0
    for ask in ORDERS:
        made = orders.lines(song, [edit for row in orders.taken(song, ask["say"]) for edit in row["edits"]])
        right += made is not None and orders.same(song, made, ask["want"])
    assert right >= 112, (right, len(ORDERS))


@pytest.mark.parametrize(
    ("message", "plain"),
    [
        ("mute the hats and pan them left 20%", ["Hats muted", "Hats panned 20% left"]),
        ("hats up 2 dB in bars 9 to 16 and down 3 dB in bars 17 to 24",
         ["Hats 2 dB louder in bars 9 to 16", "Hats 3 dB quieter in bars 17 to 24"]),
        ("lower the kick 2 dB, pan the ride left 20%, mute the clap and high-pass the pad at 200 Hz",
         ["Kick 2 dB quieter", "Ride panned 20% left", "Clap muted", "Pad high-pass at 200 Hz"]),
        ("In bars 9 to 16 lower the kick 2 dB, mute the clap and take out the pad",
         ["Kick 2 dB quieter in bars 9 to 16", "Clap muted in bars 9 to 16", "Pad muted in bars 9 to 16"]),
        ("drop the hats in bars 17 to 24, raise the clap 1 dB", ["Hats muted in bars 17 to 24", "Clap 1 dB louder"]),
        ("drop the hats 3 dB, and the clap", ["Hats 3 dB quieter", "Clap 3 dB quieter"]),
        ("kick and bass up 1 dB, hats down 2, clap down 3 dB",
         ["Kick 1 dB louder", "Bass 1 dB louder", "Hats 2 dB quieter", "Clap 3 dB quieter"]),
        ("less reverb on the clap by 2 dB, ride up 1", ["Clap into A-Reverb: 2 dB less", "Ride 1 dB louder"]),
        ("can you turn the hats down a bit, like 2 dB", ["Hats 2 dB quieter"]),
        ("set the tempo to 128 and drop the bass 1 dB", ["Tempo to 128 BPM", "Bass 1 dB quieter"]),
        ("The ride is too loud. Take it down 2 dB", ["Ride 2 dB quieter"]),
        ("Hats and clap are great. Set them to -6 dB!", ["Hats level at -6 dB", "Clap level at -6 dB"]),
        ("This is a lot of work. Move on to the next one", []),
        ("Pan the hats in hats.py 20% left", []),
        ("Why did you mute the kick? The pad is panned hard left, center it", ["Pad panned to the middle"]),
        ("drop the hats 3 dB\n- mute the clap\n- hats: -1dB, ride: mute",
         ["Hats 3 dB quieter", "Clap muted", "Hats 1 dB quieter", "Ride muted"]),
    ],
)  # fmt: skip
def test_a_message_gives_every_edit_in_it(song: Project, message: str, plain: list[str]) -> None:
    assert edits(song, message) == plain
    assert all(row["edits"] for row in orders.taken(song, message))


@pytest.mark.parametrize(
    ("message", "open_"),
    [
        ("hats 3 dB down and brighter", "Hats brighter"),
        ("make the hats quieter, and mute the clap", "make the hats quieter"),
        ("drop the kick and raise the bass 2 dB", "drop the kick"),  # by how much? The 2 dB are the bass's
        ("kick 2 dB louder than the bass, mute the clap", "kick 2 dB louder than the bass"),
        ("The pad needs less reverb and the bass is too quiet, up 2 dB", "The pad needs less reverb"),
    ],
)
def test_what_is_left_open_is_named(song: Project, message: str, open_: str) -> None:
    rows = orders.taken(song, message)
    assert [row["text"] for row in rows if not row["edits"]] == [open_] and len(edits(song, message)) == 1


@pytest.mark.parametrize(
    ("line", "plain"),
    [
        ("Hats.volume=-7.5dB", "Hats level at -7.5 dB"),
        ("Hats.volume@ 0:-4.5dB 64:-4.5dB 64:-7.5dB 96:-7.5dB 96:-4.5dB", "Hats level at -7.5 dB in bars 17 to 24"),
        ("Clap.on@ 0:off 64:on", "Clap muted in bars 1 to 16"),
        ("Vox chop.pan=0", "Vox chop panned to the middle"),
        ("Clap.send1=-12dB", "Clap into A-Reverb at -12 dB"),
        ("Riser: move 288 320 to 256", "Riser moved in bars 73 to 80 to bar 65"),
        ("Pad/+device eq bell=300,-3", "Pad EQ at 300 Hz, -3 dB"),
        ("Pad/+device eq bell=300,-3 beats=64-96", "Pad EQ at 300 Hz, -3 dB in bars 17 to 24"),
        ("Pad/+device eq hp=300 beats=65-96", "EQ Eight added to Pad"),
        ("Ride.volume@ 0:-12dB 128:-12dB 160:-6dB", "Ride: level drawn over time in bars 1 to 40"),
        ("Bass/0:Synth.Cutoff=0.4", "Cutoff of 0:Synth on Bass at 0.4"),
    ],
)
def test_an_edit_line_is_told_in_plain_words(song: Project, line: str, plain: str) -> None:
    (edit,) = orders.of_lines(song, [line], say.mix_of(song))
    assert orders.plain(edit) == plain


@pytest.mark.parametrize(
    "edit",
    [
        {"do": "level", "track": "Hats", "by": -3, "bars": [17, 24]}, {"do": "level", "track": "Main", "by": 1},
        {"do": "level", "track": "Vox chop", "to": -9.5}, {"do": "pan", "track": "Hats", "side": "left", "far": 20, "unit": "%"},
        {"do": "pan", "track": "Hats", "side": "right", "far": 0.3}, {"do": "pan", "track": "Hats", "side": "left"},
        {"do": "pan", "track": "Vox chop", "side": "center"}, {"do": "send", "track": "Clap", "return": "A-Reverb", "to": -12, "unit": "db"},
        {"do": "send", "track": "Clap", "return": "A-Reverb", "by": 3, "unit": "db", "bars": [9, 16]},
        {"do": "send_off", "track": "Kick", "return": "A-Reverb"}, {"do": "eq", "track": "Pad", "band": "hp", "hz": 200},
        {"do": "eq", "track": "Pad", "band": "bell", "hz": 300, "db": -3}, {"do": "eq", "track": "Ride", "band": "hs", "hz": 8000, "db": 2},
        {"do": "fade_out", "track": "Pad", "bars": [25, 32]}, {"do": "fade_in", "track": "Pad", "bars": [25, 32]},
        {"do": "fade", "track": "Pad", "from": -12, "to": -6, "bars": [25, 32]}, {"do": "mute", "track": "Hats", "bars": [9, 9]},
        {"do": "unmute", "track": "Hats"}, {"do": "cut", "track": "Hats", "bars": [9, 16]},
        {"do": "copy", "track": "Clap", "bars": [9, 16], "goal": 25}, {"do": "move", "track": "Riser", "bars": [73, 80], "goal": 65},
        {"do": "tempo", "to": 128},
    ],
)  # fmt: skip
def test_an_edit_is_said_so_that_it_is_read_back_the_same(song: Project, edit: orders.Edit) -> None:
    text = orders.sentence(edit)
    read = [e for row in orders.taken(song, text, all_of_it=True) for e in row["edits"]]
    assert [orders.key(e) for e in read] == [orders.key(edit)], (text, read)


def test_a_part_for_an_agent_has_no_track_and_stays_as_it_is(song: Project) -> None:
    part: orders.Edit = {"do": "agent", "part": "a fill"}
    mute: orders.Edit = {"do": "mute", "track": "Hats"}
    said = words.read(song, "mute the hats in bars 9 to 16")
    assert orders.explicit([part, mute], said) == [part, {**mute, "bars": [9, 16]}]
