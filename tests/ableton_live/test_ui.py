"""zpkt.ableton_live.ui without running osascript: subprocess is replaced by a script of answers."""

from __future__ import annotations

import subprocess

import pytest

from zpkt.ableton_live import ui


class FakeOsascript:
    """Stands in for subprocess.run: answers each call from a list of (returncode, stdout, stderr)."""

    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        code, out, err = self.answers.pop(0)
        return subprocess.CompletedProcess(argv, code, out, err)


@pytest.fixture
def fake(monkeypatch):
    def install(*answers, hs=True):
        f = FakeOsascript(answers)
        monkeypatch.setattr(ui.subprocess, "run", f)
        monkeypatch.setattr(ui.shutil, "which", lambda name: "/usr/local/bin/hs" if hs else None)
        monkeypatch.setattr(ui, "_direct_works", False)
        monkeypatch.setattr(ui.time, "sleep", lambda s: None)
        return f

    return install


def test_osa_returns_stripped_output(fake):
    f = fake((0, "HW002_121_pp_kit_c8x4|AXStandardWindow|false|1064|992\n", ""))
    assert ui.front_title() == "HW002_121_pp_kit_c8x4"
    assert f.calls[0][:2] == ["osascript", "-e"] and "every window" in f.calls[0][2]


def test_a_plug_in_window_in_front_is_not_the_set(fake):
    """Serum 2 opens its window when it is loaded: floating, in front, titled "Serum 2/Bass" (6 Dec 2026)."""
    fake((0, "Serum 2/Bass|AXFloatingWindow\nsong_x|AXStandardWindow\n", ""))
    assert ui.front_title() == "song_x"
    fake((0, "|AXFloatingWindow\n|AXDialog\nsong_x|AXStandardWindow\n", ""))
    assert ui.front_title() == ""  # a dialog is open: not a set in front
    fake((0, "song_x|AXStandardWindow\n", ""))
    assert ui.front_title() == "song_x"
    fake((0, "A | B|AXStandardWindow\n", ""))
    assert ui.front_title() == "A | B"


def test_no_accessibility_reruns_through_hammerspoon(fake):
    f = fake(
        (1, "", "execution error: osascript is not allowed assistive access. (-1719)"),
        (0, "-- Loading extension: osascript\ntrue\n", ""),
    )
    assert ui.menu_enabled("File", "Save Live Set") is True
    assert f.calls[1][:2] == ["hs", "-c"]


def test_hammerspoon_failure_is_an_error(fake):
    fake(
        (1, "", "System Events got an error: Can't get window 1 (-1728)"),
        (0, "System Events got an error (-1728)\n__OSA_FAIL__\n", ""),
    )
    with pytest.raises(ui.UiError, match="-1728"):
        ui.front_title()


def test_once_direct_calls_work_a_1728_is_a_real_error(fake):
    f = fake((0, "x|AXStandardWindow", ""), (1, "", 'Can\'t get window 1 of process "Live". (-1728)'))
    ui.front_title()
    with pytest.raises(ui.UiError, match="-1728"):
        ui.front_title()
    assert len(f.calls) == 2  # no detour through Hammerspoon


def test_without_hammerspoon_the_error_stands(fake):
    fake((1, "", "not allowed assistive access"), hs=False)
    with pytest.raises(ui.UiError, match="assistive"):
        ui.dialogs()


def test_windows_and_dialogs(fake):
    listing = "HW002_121_pp_kit_c8x4|AXStandardWindow\nExport Audio/Video|AXDialog\nSave|AXDialog\n"
    fake((0, listing, ""), (0, listing, ""))
    assert ui.windows()[1] == ("Export Audio/Video", "AXDialog")
    assert ui.dialogs() == 2


def test_a_small_popup_that_is_not_modal_is_no_dialog(fake):
    """8 Dec 2026: a 66 x 20 "Window" Live left behind refused every move until it was not counted."""
    listing = (
        "HW002_121_pp_finish|AXStandardWindow|false|1064|992\nWindow|AXDialog|false|66|20\n"
        "Keep timing?|AXDialog|true|400|160\nExport Audio/Video|AXDialog|false|700|500\nTip|AXDialog|true|66|20\n"
    )
    fake((0, listing, ""), (0, listing, ""))
    assert [w[0] for w in ui.windows()] == [
        "HW002_121_pp_finish",
        "Window",
        "Keep timing?",
        "Export Audio/Video",
        "Tip",
    ]
    assert ui.dialogs() == 3  # the modal ones, small or not, and the big one; not the empty popup


def test_the_popup_live_leaves_after_a_load_is_not_the_set(fake):
    """7-8 Dec 2026: an empty 66 x 20 "Window" in front was taken for the set, so an open skipped the real save."""
    fake((0, "Window|AXDialog|false|66|20\nsong_HW003_collage|AXStandardWindow|false|1064|992\n", ""))
    assert ui.front_title() == "song_HW003_collage"
    fake((0, "Window|AXDialog|false|66|20\n|AXDialog|true|593|170\nHW002|AXStandardWindow|false|1064|992\n", ""))
    assert ui.front_title() == ""  # Live's own prompt is open: no set in front
    fake((0, "", ""))
    with pytest.raises(ui.UiError, match="no window"):
        ui.front_title()


def test_menu_waits_until_the_item_is_enabled(fake):
    f = fake((0, "false", ""), (0, "false", ""), (0, "true", ""), (0, "", ""))
    assert ui.menu("Edit", "Delete Time", tries=3) is True
    assert 'click menu item "Delete Time" of menu "Edit"' in f.calls[-1][2]
    fake((0, "false", ""), (0, "false", ""))
    assert ui.menu("Edit", "Delete Time", tries=2) is False


def test_menu_names_are_quoted(fake):
    f = fake((0, "true", ""))
    ui.menu_enabled("Edit", 'Say "hi"')
    assert 'menu item "Say \\"hi\\""' in f.calls[0][2]


def test_reap_modals_runs_the_packaged_script(fake):
    f = fake((0, "CLEAN\n", ""))
    assert ui.reap_modals() == "CLEAN"
    assert f.calls[0][1] == str(ui.REAP_SCRIPT) and f.calls[0][2] == "check"
    assert ui.REAP_SCRIPT.exists()


def test_a_hung_script_is_a_ui_error(monkeypatch):
    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(ui.subprocess, "run", hang)
    with pytest.raises(ui.UiError, match="did not finish in 30 s"):
        ui.front_title()


def test_a_hung_hammerspoon_rerun_is_a_ui_error(fake, monkeypatch):
    fake((1, "", "not allowed assistive access. (-1719)"))

    def hang(argv, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(ui, "_via_hammerspoon", hang)
    with pytest.raises(ui.UiError, match="did not finish"):
        ui.dialogs()


def test_custom_ui_timeout_is_honored(monkeypatch):
    monkeypatch.setenv("ZPKT_UI_TIMEOUT", "2.5")

    def check_timeout(argv, **kw):
        assert kw["timeout"] == 2.5
        return subprocess.CompletedProcess(argv, 0, "SetTitle|AXStandardWindow\n", "")

    monkeypatch.setattr(ui.subprocess, "run", check_timeout)
    assert ui.front_title() == "SetTitle"


def test_ui_timeout_is_read_at_call_time(monkeypatch):
    monkeypatch.setenv("ZPKT_UI_TIMEOUT", "7")
    assert ui.default_timeout() == 7.0
    monkeypatch.delenv("ZPKT_UI_TIMEOUT")
    assert ui.default_timeout() == 30.0
