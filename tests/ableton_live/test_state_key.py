"""A state key taken apart (zpkt.ableton_live.inlive.keys.StateKey): the one reading of "Kick bus/desk EQ/1 Gain A"."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from zpkt.ableton_live import inlive
from zpkt.ableton_live.inlive import find, keys
from zpkt.ableton_live.inlive.keys import StateKey


@pytest.mark.parametrize(
    ("text", "track", "device", "param", "send"),
    [
        ("Kick bus/volume", "Kick bus", None, "volume", None),
        ("Main/pan", "Main", None, "pan", None),
        ("Kick bus/send Space", "Kick bus", None, "send Space", "Space"),
        ("Kick bus/send Dry/Wet", "Kick bus", None, "send Dry/Wet", "Dry/Wet"),  # a return may hold a slash
        ("Kick bus/desk EQ/1 Gain A", "Kick bus", "desk EQ", "1 Gain A", None),
        ("Kick bus/desk Glue/Dry/Wet", "Kick bus", "desk Glue", "Dry/Wet", None),  # and so may a parameter
        ("Kick bus/EQ Eight#2/send A", "Kick bus", "EQ Eight#2", "send A", None),  # a device's, so no send
        ("Main/zpkt desk meter", "Main", None, "zpkt desk meter", None),  # History's key for a device being there
    ],
)
def test_a_key_is_read_and_spelled_back(text, track, device, param, send):
    key = StateKey.parse(text)
    assert key == (track, device, param) and key.send == send
    assert str(key) == text


@pytest.mark.parametrize("text", ["", "Kick bus", "/volume", "Kick bus/"])
def test_a_text_that_is_no_key_says_what_one_looks_like(text):
    with pytest.raises(ValueError, match="is not a state key: it is TRACK/VALUE"):
        StateKey.parse(text)


NAME = st.text(st.characters(exclude_characters="/", codec="utf-8"), min_size=1, max_size=12)


@given(NAME, NAME, st.text(min_size=1, max_size=12))
def test_whatever_the_names_the_spellings_read_back(track, device, param):
    if not device.startswith(keys.SEND_IN_KEY):
        assert StateKey.parse(keys.device_key(track, device, param)) == (track, device, param)
    assert StateKey.parse(keys.send_key(track, param)).send == param
    for what in keys.MIXER:
        assert StateKey.parse(keys.mixer_key(track, what)) == (track, None, what)


@given(st.text(min_size=1, max_size=12), st.integers(1, 40))
def test_a_label_reads_back(name, nth):
    if keys.split_label(name) == (name, 1):  # else the name itself ends in "#2"
        assert keys.split_label(keys.device_label(name, nth)) == (name, nth)
    assert keys.split_label("Saturator#0") == ("Saturator#0", 1) and keys.split_label("X#²") == ("X#²", 1)


@given(st.text("aB#2/ sendvolum", max_size=16))
def test_the_reader_inside_live_splits_a_key_at_the_same_place(text):
    """`find` is sent to Live without `keys`, so it splits by itself. It must agree on what is a key and its track."""
    try:
        key = StateKey.parse(text)
    except ValueError:
        with pytest.raises(ValueError):
            find.split_key(text)
        return
    track, rest = find.split_key(text)
    assert track == key.track and str(key) == f"{track}/{rest}"


def test_it_also_works_as_source_inside_live():
    scope: dict = {}
    code = inlive.with_source('result = str(StateKey.parse("Kick bus/desk Glue/Dry/Wet"))', "shown", "keys")
    exec(code, scope)  # as Live runs it: one text, one scope
    assert scope["result"] == "Kick bus/desk Glue/Dry/Wet"
