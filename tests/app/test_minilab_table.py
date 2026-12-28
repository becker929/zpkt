"""zpkt.app.minilab.table: what every MiniLab control does in each layer, and the small decisions it needs."""

from __future__ import annotations

import pytest

from zpkt.app.minilab import table


def test_every_control_of_the_design_has_a_row_in_base_and_the_map_has_no_two_rows_for_one_place():
    places = [(c, layer) for c, layer, *_ in table.MINILAB_MAP]
    assert len(places) == len(set(places))
    base = {c for c, layer, *_ in table.MINILAB_MAP if layer == "base"}
    assert base >= {f"k{i}" for i in range(1, 9)} | {f"f{i}" for i in range(1, 5)}
    assert base >= {f"a{i}" for i in range(1, 9)} | {f"b{i}" for i in range(1, 9)}
    assert base >= {"data_turn", "data_push", "octave_down", "octave_up", "mod", "bend", "hold", "keys"}
    assert {layer for _, layer, *_ in table.MINILAB_MAP} <= set(table.LAYERS)


def test_every_named_action_in_the_map_is_known():
    named = {arg for _, _, role, arg in table.MINILAB_MAP if role == "action"}
    assert named <= set(table.ACTIONS)
    assert set(table.ACTIONS) <= named | {"transport.stop", "pin.set", "pin.drop", "choice.mark"}  # on the screen


def test_a_control_does_what_its_layer_says_and_shift_falls_back_to_base():
    assert table.row_for("k1", shift=False, tempo=False)[2] == "knob"
    assert table.row_for("k1", shift=True, tempo=False)[2] == "knob_fine"
    assert table.row_for("f1", shift=True, tempo=False)[2] == "fader"  # unchanged with Shift
    assert table.row_for("a3", shift=True, tempo=False) == ("a3", "shift", "action", "hear.pin")
    assert table.row_for("a3", shift=False, tempo=False)[2] == "page_pad"
    assert table.row_for("nothing", shift=False, tempo=False) is None


def test_the_tempo_layer_takes_fader_4_and_pads_7_and_8_as_zpkt_minilab_tempo_did():
    assert table.row_for("f4", False, tempo=True) == ("f4", "tempo", "tempo_fader", None)
    assert table.row_for("a7", False, tempo=True)[3] == 0.5 and table.row_for("a8", False, tempo=True)[3] == 2.0
    assert table.row_for("f3", False, tempo=True)[2] == "fader"  # the other controls are as they were
    assert (
        table.tempo_from_fader(0) == 60 and table.tempo_from_fader(127) == 200 and table.tempo_from_fader(64) == 131
    )  # the script's own formula
    assert (
        table.tempo_scaled(160, 0.5) == 80 and table.tempo_scaled(600, 2) == 999 and table.tempo_scaled(30, 0.5) == 20
    )


@pytest.mark.parametrize(
    ("mode", "driving", "on"), [("auto", True, False), ("auto", False, True), ("on", True, True), ("off", False, False)]
)
def test_the_tempo_layer_is_on_when_the_desk_is_not_driving_unless_told(mode, driving, on):
    assert table.tempo_layer_on(mode, driving) is on


def test_focus_walks_knobs_then_faders_then_switches_and_wraps():
    order = table.focus_order(["b2", "f1", "k10", "k2", "k1", "f3"])
    assert order == ["k1", "k2", "k10", "f1", "f3", "b2"]
    assert table.step_focus(order, "k1", 1) == "k2" and table.step_focus(order, "b2", 1) == "k1"
    assert table.step_focus(order, "k1", -1) == "b2" and table.step_focus(order, None, 1) == "k1"
    assert table.step_focus(order, None, -1) == "b2" and table.step_focus([], None, 1) is None
    assert table.next_group_focus(order, "k2") == "f1" and table.next_group_focus(order, "b2") == "k1"
    assert table.next_group_focus(order, None) == "k1" and table.next_group_focus([], None) is None


def test_pitch_bend_holds_past_a_third_of_its_throw_and_lets_go_near_the_middle():
    assert (
        table.bend_amount(8192) == 0
        and table.bend_amount(16383) == pytest.approx(1, abs=1e-3)
        and table.bend_amount(0) == -1
    )
    assert table.bend_hold(0.5, None) == "pin" and table.bend_hold(-0.5, None) == "ref"
    assert table.bend_hold(0.2, None) is None  # not enough to engage
    assert table.bend_hold(0.2, "pin") == "pin"  # holding: only the middle lets go
    assert table.bend_hold(0.1, "pin") is None
    assert table.bend_hold(0.5, None, "a", "b") == "a"


def test_keys_are_a_25_step_selector_and_the_ends_hold():
    assert table.key_position(48) == 0 and table.key_position(72) == 1 and table.key_position(60) == 0.5
    assert table.key_position(10) == 0 and table.key_position(100) == 1


def test_fine_steps_move_a_tenth_as_far_and_the_first_report_moves_nothing():
    assert table.fine_value(0.5, None, 100) == 0.5
    assert table.fine_value(0.5, 50, 100) == pytest.approx(0.5 + 50 / 127 * 0.1)
    assert table.fine_value(0.99, 0, 127) == 1.0 and table.fine_value(0.01, 127, 0) == 0.0


def test_the_loop_window_cycles():
    assert (
        table.loop_window("off", 1) == "build"
        and table.loop_window("drop", 1) == "off"
        and table.loop_window("off", -1) == "drop"
    )
    assert table.loop_window("on", 1) == "build"  # a loop the desk did not set counts as the first window


def test_the_steps_layer_of_the_full_map_comes_first_for_the_controls_it_names():
    assert table.row_for("a3", False, False, steps=True) == ("a3", "steps", "step_pad", 2)
    assert table.row_for("b3", True, True, steps=True) == ("b3", "steps", "step_pad", 10)  # whatever else is held
    assert table.row_for("a7", False, True, steps=True)[2] == "step_pad"  # not the tempo layer's pad
    assert [table.row_for(k, False, False, steps=True)[2:] for k in ("k1", "k2", "k3")] == [
        ("step_knob", "velocity"),
        ("step_knob", "length"),
        ("step_knob", "swing"),
    ]
    assert table.row_for("k1", True, False, steps=True)[2] == "step_knob"  # Shift's fine step is the page's: not here
    assert (
        table.row_for("k4", False, False, steps=True)[2] == "knob"
        and table.row_for("f1", False, False, steps=True)[2] == "fader"
    )
    assert table.row_for("data_turn", False, False, steps=True)[2] == "sound_step"
    assert table.row_for("data_push", False, False, steps=True)[2] == "focus_reset"  # a push does what it did
    assert table.row_for("keys", False, False, steps=True)[2] == "sound_key"
    assert (
        table.row_for("a3", False, False)[2] == "page_pad" and table.row_for("keys", False, False)[2] == "focus_select"
    )


def test_a_pads_name_says_which_step_pad_it_is():
    names = ("a1", "a8", "b1", "b8", "k1", "a9", "keys")
    assert [table.step_pad_slot(s) for s in names] == [0, 7, 8, 15, None, None, None]
