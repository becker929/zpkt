"""zpkt.ableton_live.inlive.minilab: the MiniLab's rules that the app and the MiniLab link in Live share."""

from __future__ import annotations

import pytest

from zpkt.ableton_live.inlive import minilab as rules

CFG = {
    "pages": [
        {"name": "Buses"},
        {"name": "Kick", "pad": 2},
        {"name": "Kick EQ", "pad": 2},
        {"name": "Three"},
        *({"name": f"p{i}"} for i in range(4, 10)),
    ]
}


def test_pads_arm_their_pages_and_a_second_press_flips_to_the_layer():
    assert [rules.pad_of(CFG, i) for i in range(len(CFG["pages"]))] == [1, 2, 2, 4, 5, 6, 7, 8, None, None]
    assert rules.page_for_pad(CFG, 2, armed=0) == 1
    assert rules.page_for_pad(CFG, 2, armed=1) == 2 and rules.page_for_pad(CFG, 2, armed=2) == 1
    assert rules.page_for_pad(CFG, 3, armed=0) is None


def test_the_big_encoder_steps_through_every_page_and_wraps():
    assert rules.page_for_encoder(65, 0, 10) == 1 and rules.page_for_encoder(63, 0, 10) == 9
    assert rules.page_for_encoder(64, 5, 10) is None


@pytest.mark.parametrize(
    ("n", "last", "value", "picks"),
    [
        (0.51, None, 0.5, True),
        (0.6, None, 0.5, False),
        (0.6, 0.4, 0.5, True),
        (0.6, 0.55, 0.5, False),
        (0.4, 0.6, 0.5, True),
    ],
)
def test_a_fader_picks_up_near_the_value_or_once_it_passes_it(n, last, value, picks):
    assert rules.picks_up(n, last, value) is picks


COMPARE_CFG = {
    "pages": [
        {"name": "Buses"},
        {
            "name": "Kick: hotter?",
            "compare": {
                "pads": {"b7": 0, "b8": 1},
                "states": [
                    {"name": "as it is", "writes": [["Kick bus/volume", 0.5], ["Kick bus/mute", False]]},
                    {"name": "hotter", "writes": [["Kick bus/volume", 0.8], ["Kick bus/mute", False]]},
                ],
            },
        },
    ]
}


def test_a_pad_holds_a_compare_state_only_on_the_page_that_has_it():
    assert rules.compare_state(COMPARE_CFG, 1, 7) == 0 and rules.compare_state(COMPARE_CFG, 1, 8) == 1
    assert rules.compare_state(COMPARE_CFG, 1, 1) is None  # that pad arms a page, as always
    assert rules.compare_state(COMPARE_CFG, 0, 8) is None and rules.compare_state(COMPARE_CFG, 9, 8) is None


def test_the_lit_state_is_the_one_whose_every_value_holds():
    states = COMPARE_CFG["pages"][1]["compare"]["states"]

    def reader(volume, mute=False, known=("Kick bus/volume", "Kick bus/mute")):
        values = {"Kick bus/volume": (volume, 0.0, 1.0, False), "Kick bus/mute": (mute, 0.0, 1.0, True)}
        return lambda key: values[key] if key in known else None

    assert rules.lit_state(states, reader(0.5)) == 0 and rules.lit_state(states, reader(0.8)) == 1
    assert rules.lit_state(states, reader(0.8005)) == 1  # within a thousandth of the range
    assert rules.lit_state(states, reader(0.65)) is None  # a knob was turned: no pad is lit
    assert rules.lit_state(states, reader(0.8, mute=True)) is None  # every value must hold
    assert (
        rules.lit_state(states, reader(0.8, known=("Kick bus/volume",))) is None
    )  # a value the set lacks holds nothing
    assert rules.lit_state([{"name": "empty", "writes": []}], reader(0.5)) is None
    assert rules.holds(2.0, 2, 0.0, 5.0, True) and not rules.holds(3.0, 2, 0.0, 5.0, True)
    assert not rules.holds(None, 0.5, 0.0, 1.0, False)


# ---- the steps layer: the pads as the step sequencer's steps ----------------------------------------------------------

FOCUS = {
    "track": "Drums",
    "bar": 5,
    "bars": 2,
    "steps_per_bar": 16,
    "view": 0,
    "pitch": 36,
    "name": "Kick",
    "velocity": 100,
    "length": 1.0,
    "swing": 0.0,
    "steps": [100, 0, 0, 0, 90, *[0] * 11, 0, 64, *[0] * 14],
    "blocked": False,
    "rev": 7,
}


def test_the_layer_is_on_for_a_focus_with_nothing_in_its_way_and_shows_the_bar_in_view():
    assert rules.steps_layer(None) is None and rules.steps_layer({**FOCUS, "blocked": True}) is None
    shown = rules.steps_layer(FOCUS)
    assert shown == {
        "lit": [True, False, False, False, True, *[False] * 11],
        "velocity": 100,
        "length": 1.0,
        "swing": 0.0,
        "total": 32,
        "track": "Drums",
    }
    assert rules.steps_layer({**FOCUS, "view": 1})["lit"] == [False, True, *[False] * 14]  # the second bar
    # what the controller does not show changes nothing: another rev, another name, a step of the bar out of view
    other = {**FOCUS, "rev": 8, "name": "Kik", "steps": [*FOCUS["steps"][:20], 80, *FOCUS["steps"][21:]]}
    assert rules.steps_layer(other) == shown
    assert rules.steps_layer({**FOCUS, "velocity": 99}) != shown


def test_the_16_pads_are_the_steps_of_the_bar_in_view():
    assert rules.pad_step(FOCUS, 0) == 0 and rules.pad_step(FOCUS, 15) == 15
    assert rules.pad_step({**FOCUS, "view": 1}, 0) == 16 and rules.pad_step({**FOCUS, "view": 1}, 15) == 31
    short = {**FOCUS, "steps_per_bar": 8, "bars": 1, "steps": [0] * 8}
    assert rules.pad_step(short, 7) == 7 and rules.pad_step(short, 8) is None  # a pad past the pattern's end
    assert rules.pad_step(FOCUS, 16) is None and rules.pad_step(FOCUS, -1) is None


def test_the_length_ladder_doubles_from_a_quarter_step_up_to_the_patterns_length():
    assert rules.length_ladder(16) == [0.25, 0.5, 1, 2, 4, 8, 16]
    assert rules.length_ladder(32) == [0.25, 0.5, 1, 2, 4, 8, 16, 32]
    assert rules.length_ladder(12) == [0.25, 0.5, 1, 2, 4, 8, 12]  # a pattern that is no power of two ends on its own


def test_the_three_knobs_values_and_where_a_knob_stands_for_one():
    assert [rules.step_knob_value("velocity", v, 16) for v in (0, 1, 64, 127)] == [1, 1, 64, 127]
    lengths = [rules.step_knob_value("length", v, 16) for v in range(128)]
    assert lengths[0] == 0.25 and lengths[-1] == 16 and sorted(set(lengths)) == rules.length_ladder(16)
    assert lengths == sorted(lengths)  # stepped, never back
    assert [rules.step_knob_value("swing", v, 16) for v in (0, 64, 127)] == [0.0, 0.38, 0.75]
    assert rules.step_knob_value("pitch", 64, 16) is None
    # a knob put where a value is gives that value back: every velocity, every length, every hundredth of swing
    for what, values in (
        ("velocity", range(1, 128)),
        ("length", rules.length_ladder(32)),
        ("swing", [k / 100 for k in range(76)]),
    ):
        for value in values:
            place = rules.step_knob_place(what, value, 32)
            assert 0 <= place <= 127 and rules.step_knob_value(what, place, 32) == value, (what, value)


def test_the_data_knob_walks_the_kits_sounds_and_wraps_or_semitones_where_there_is_no_kit():
    kit = [36, 37, 38, 39, 42, 46]
    assert (
        rules.step_sound(kit, 36, 1) == 37 and rules.step_sound(kit, 39, 1) == 42 and rules.step_sound(kit, 36, 2) == 38
    )
    assert rules.step_sound(kit, 46, 1) == 36 and rules.step_sound(kit, 36, -1) == 46  # wraps, as the pages do
    assert rules.step_sound(kit, 40, 1) == 42 and rules.step_sound(kit, 40, -1) == 39  # from a pitch that is no sound
    assert (
        rules.step_sound(kit, 50, 1) == 36
        and rules.step_sound(kit, 30, -1) == 46
        and rules.step_sound(kit, 40, 2) == 46
    )
    assert rules.step_sound(kit, 36, 0) is None
    assert (
        rules.step_sound([], 60, 1) == 61 and rules.step_sound([], 127, 1) == 127 and rules.step_sound([], 0, -3) == 0
    )
    assert [rules.sound_turn(v) for v in (64, 65, 63, 70, 50)] == [0, 1, -1, 4, -4]  # relative; a spin is capped
    assert (
        rules.is_sound(kit, 38)
        and not rules.is_sound(kit, 40)
        and rules.is_sound([], 40)
        and not rules.is_sound([], 128)
    )


def test_the_data_knob_is_relative_around_64_and_pages_wrap():
    assert rules.relative_step(65) == 1 and rules.relative_step(62) == -2 and rules.relative_step(64) == 0
    assert rules.step_page(0, -1, 12) == 11 and rules.step_page(11, 1, 12) == 0 and rules.step_page(3, 0, 12) is None


def test_the_knobs_limits_are_the_step_sequencers_own():
    from zpkt.ableton_live import steps

    assert (rules.STEP_MIN_LENGTH, rules.STEP_MAX_SWING) == (steps.MIN_LENGTH, steps.MAX_SWING)
