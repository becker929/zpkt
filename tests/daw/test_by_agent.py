"""zpkt.daw.by_agent: the edits that an agent can make and the small model cannot."""

from __future__ import annotations

import pytest

from zpkt.daw import by_agent, orders

MIX = orders.stand_in("the bass and the kick")


@pytest.mark.parametrize(
    ("line", "do", "plain"),
    [
        ("Bass: notes 32 36 36@0+0.5 43@1+0.25v90", "notes", "New notes on Bass in bar 9"),
        ("Hats: audio 32 /music/hit.wav gain=-3dB", "clips", "Audio of Hats changed"),
        ("+track Hats2 audio after=Hats", "track", "A new track, Hats2"),
        ("Lead/+device from=Bass/2", "device", "Bass's 2 added to Lead"),
        ("Lead/+device utility gain=-6dB", "device", "Utility added to Lead"),
        ("Kick/+device comp threshold=-18dB ratio=4", "device", "Compressor added to Kick"),
        ("Kick/+device drive drive=9dB", "device", "Saturator added to Kick"),
        ("Kick bus/desk Sat.on=false", "device_off", "desk Sat on Kick bus switched off"),
        ("Kick bus/Compressor.Threshold=-18dB", "knob", "Threshold of Compressor on Kick bus at -18"),
        ("Verb/Supermassive.param0@ 0:0 16:1", "draw", "Verb: param0 of Supermassive drawn over time in bars 1 to 4"),
        ("Hats.on@ 0:on 16:off 24:on 40:off", "draw", "Hats: mute drawn over time in bars 1 to 10"),
    ],
)
def test_a_line_that_only_an_agent_writes_is_told_and_kept(line: str, do: str, plain: str) -> None:
    edit = orders.of_line(line, MIX)
    assert edit["do"] == do and edit["line"] == line and by_agent.who(edit) == "agent"
    assert orders.plain(edit) == plain
    assert orders.checked(edit, MIX) == edit  # it may be an answer on the page


def test_who_can_make_an_edit() -> None:
    assert by_agent.who({"do": "level", "track": "Hats", "by": -3}) == "model"
    assert by_agent.who({"do": "ask", "for": "amount"}) == "model"
    assert by_agent.who({"do": "notes", "track": "Bass"}) == "agent"
    assert by_agent.who({"do": "remove", "track": "Bass"}) == by_agent.who({"do": "cannot"}) == "nobody"


def test_a_step_without_a_line_makes_no_song() -> None:
    song = orders.song_of(MIX)
    assert orders.lines(song, [{"do": "notes", "track": "Bass"}]) is None
    assert orders.lines(song, [{"do": "track", "track": "New", "line": "+track New midi"}]) == ["+track New midi"]
