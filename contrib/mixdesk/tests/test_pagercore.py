"""pagercore.py: the MiniLab link's own decisions, without Live (pager.py loads the same file inside Live)."""

from __future__ import annotations

import pytest

import pagercore as C


def test_loops_seeks_and_the_end_of_the_arrangement():
    assert C.loop_mode(False, 0.0, 64.0) == "off"
    assert C.loop_mode(True, 0.0, 64.0) == "build" and C.loop_mode(True, 64.0, 96.0) == "drop"
    assert C.loop_mode(True, 8.0, 16.0) == "on"
    assert C.seek_position(-3) == 0.0 and C.seek_position(500) == pytest.approx(159.99)
    assert C.play_from(160.0) == 0.0 and C.play_from(32.0) == 32.0
    assert C.ran_past_end(True, False, 160.0) and not C.ran_past_end(True, True, 170.0)
    # a longer set, or a loop far behind the song, ends where it ends: not at HW002's bar 40
    assert C.song_end(120.0, False, 0.0, 16.0) == 160.0 and C.song_end(404.0, False, 0.0, 16.0) == 404.0
    assert C.song_end(160.0, True, 400.0, 16.0) == 416.0 and C.song_end(160.0, False, 400.0, 16.0) == 160.0
    assert C.seek_position(400.0, end=C.song_end(404.0, True, 400.0, 4.0)) == 400.0


def test_a_reloaded_pager_maps_a_v1_b_slot_to_the_working_mix():
    assert C.carried_slot({"slot": "B", "v": 1}) == "W"
    assert C.carried_slot({"slot": "B", "v": 2}) == "B"
    assert C.carried_slot({}) == "W"


def test_control_values():
    assert C.norm(0.5, 0.0, 2.0) == 0.25 and C.norm(1.0, 1.0, 1.0) == 0.0
    assert C.value_at(1.5, 0.0, 10.0, False) == 10.0 and C.value_at(0.26, 0.0, 10.0, True) == 3.0
    assert C.toggled(1.0, 0.0, 1.0, True) == 0.0 and C.toggled(0.0, 0.0, 1.0, True) == 1.0
    assert C.toggled(2.0, 0.0, 3.0, True) == 3.0 and C.toggled(3.0, 0.0, 3.0, True) == 0.0
    assert C.macro_position(0.75, 0.5, 1.0) == 0.5 and C.macro_position(0.0, 0.5, 1.0) == 0.0
    assert C.macro_position(0.3, 0.5, 0.5) == 0.0
    assert C.macro_value(0.5, 1.0, 0.0, 0.0, 1.0, False) == 0.5 and C.macro_value(0.5, 0.0, 3.0, 0.0, 3.0, True) == 2


class FakeControl:
    def __init__(self, error=None):
        self.error, self.key = error, "Kick bus/volume"

    def norm(self):
        return 0.5

    def text(self):
        return "-6.0 dB"

    def quantized(self):
        return False

    def raw(self):
        return 0.5


def test_reports_of_a_control():
    assert C.value_report(FakeControl()) == {
        "n": 0.5,
        "s": "-6.0 dB",
        "q": False,
        "err": None,
        "r": 0.5,
        "key": "Kick bus/volume",
    }
    assert C.value_report(FakeControl("not in the set")) == {
        "n": None,
        "s": "",
        "q": False,
        "err": "not in the set",
        "r": None,
        "key": "Kick bus/volume",
    }
    assert C.value_message(0, "f1", FakeControl(), True) == {
        "t": "v",
        "page": 0,
        "slot": "f1",
        "n": 0.5,
        "s": "-6.0 dB",
        "r": 0.5,
        "key": "Kick bus/volume",
        "sys": True,
    }
    assert C.inventory_line("Kick bus", "", "mute", "off", "off", "on", True) == "Kick bus\t\tmute\toff\toff\ton\tQ"


def test_pagercore_imports_nothing():
    import ast
    from pathlib import Path

    tree = ast.parse(Path(C.__file__).read_text())
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom)]


def test_the_hardware_table_says_which_minilab_control_does_what():
    import surfaces

    assert len(C.HARDWARE) == 29 and {row[2] for row in C.HARDWARE} == set(C.ROLES) - {"toggle_pad"}
    slots = [row[3] for row in C.HARDWARE if row[2] in ("knob", "fader")]
    switches = [s for s in surfaces.SLOTS if s.startswith("b")]  # flipped on the screen, not on a pad
    assert sorted(slots + switches) == sorted(surfaces.SLOTS)
    assert [row[0] for row in C.hardware_rows("fader")] == list(C.FADER_ELEMENTS)
    pads = C.hardware_rows("page_pad")
    assert [row[3] for row in pads] == list(range(1, 9)) * 2  # bank A and bank B arm the same pages
    assert [row[0] for row in pads] == ["pad_bank_a_raw"] * 8 + ["pad_bank_b_raw"] * 8
    assert C.hardware_rows("knob")[0] == ("encoders_raw", 0, "knob", "k1")
    assert C.hardware_rows("page_encoder") == [("display_encoder", None, "page_encoder", None)]


def test_another_timeline_is_passed_in():
    loops = {"build": (0.0, 32.0), "drop": (32.0, 32.0)}
    assert C.loop_mode(True, 32.0, 32.0, loops) == "drop" and C.loop_mode(True, 64.0, 96.0, loops) == "on"
    assert C.seek_position(500, end=64.0) == pytest.approx(63.99)
    assert C.play_from(64.0, end=64.0) == 0.0 and C.ran_past_end(True, False, 64.0, end=64.0)


def test_the_pager_still_reads_the_old_table_and_it_is_unchanged():
    assert len(C.HARDWARE) == 29 and C.ROLES == ("knob", "fader", "toggle_pad", "page_pad", "page_encoder")


def test_the_factory_scripts_pads_are_the_16_step_pads():
    assert [C.step_pad("pad_bank_a_raw", k) for k in range(8)] == list(range(8))
    assert [C.step_pad("pad_bank_b_raw", k) for k in range(8)] == list(range(8, 16))
    assert C.step_pad("encoders_raw", 0) is None and C.step_pad("display_encoder", None) is None


def test_a_bank_has_as_many_pads_as_in_the_shared_rules():
    from zpkt.ableton_live.inlive import minilab

    assert C.PAGE_PADS == minilab.PAGE_PADS
