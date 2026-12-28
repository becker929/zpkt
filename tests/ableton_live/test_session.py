"""zpkt.ableton_live.session against a fake GUI (ui) and a mock LOM; nothing here touches Live."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime

import pytest

from zpkt.ableton_live import session, ui
from zpkt.ableton_live.session import Guard
from zpkt.ableton_live.transport import McpResult, MockTransport, Transport

DOWN = McpResult(status="error", error="Cannot reach Ableton: refused")


class Down(Transport):
    def execute(self, code):
        return DOWN


class FakeGui:
    """What ui would say: a front window (or None while loading) and the open dialogs."""

    def __init__(self, monkeypatch, fronts, dialogs=0, save_enabled=True, on_save=None):
        self.fronts, self.n_dialogs, self.save_enabled, self.on_save = list(fronts), dialogs, save_enabled, on_save
        self.clicks, self.opened = [], []
        monkeypatch.setattr(ui, "front_title", self.front_title)
        monkeypatch.setattr(ui, "dialogs", lambda: self.n_dialogs)
        monkeypatch.setattr(ui, "menu_enabled", lambda menu, item: self.save_enabled)
        monkeypatch.setattr(ui, "menu", self.menu)
        monkeypatch.setattr(session.subprocess, "run", self.run)
        monkeypatch.setattr(session.time, "sleep", lambda s: None)

    def front_title(self):
        front = self.fronts[0] if len(self.fronts) == 1 else self.fronts.pop(0)
        if front is None:
            raise ui.UiError("Can't get window 1 (-1728)")
        return front

    def menu(self, menu, item, tries=6):
        self.clicks.append(f"{menu} > {item}")
        if self.on_save:
            self.on_save()
        return True

    def run(self, argv, **kw):
        self.opened.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")


def test_check_passes_and_returns_the_front_set(monkeypatch):
    FakeGui(monkeypatch, ["test_kit_c8x4"])
    lom = MockTransport()
    assert session.check(lom, "render:start", expect_front="test_kit_c8x4") == "test_kit_c8x4"
    assert lom.calls == ["result = 1"]


@pytest.mark.parametrize(
    "fronts, dialogs, kw, message",
    [
        (["test_a"], 1, {}, "1 dialog"),
        (["test_a"], 0, {"expect_front": "test_b"}, "expected 'test_b'"),
        (["Anthony's mix"], 0, {}, "not one of ours"),
        ([None], 0, {}, "cannot read Live's windows"),
    ],
)
def test_check_stops_on_surprises(monkeypatch, fronts, dialogs, kw, message):
    FakeGui(monkeypatch, fronts, dialogs=dialogs)
    with pytest.raises(Guard, match=message):
        session.check(MockTransport(), "step", **kw)


def test_check_stops_cleanly_when_osascript_hangs(monkeypatch):
    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(ui.subprocess, "run", hang)
    with pytest.raises(Guard, match="cannot read Live's windows .*did not finish"):
        session.check(MockTransport(), "render:start")


def test_check_needs_the_lom(monkeypatch):
    FakeGui(monkeypatch, ["Anthony's mix"])
    assert session.check(MockTransport(), "desk", ours=False) == "Anthony's mix"
    with pytest.raises(Guard, match="does not answer LOM"):
        session.check(MockTransport([DOWN]), "desk", ours=False)


def test_open_set_waits_for_the_window_then_the_lom(monkeypatch, rig):
    for name in ("test_old", "test_new"):
        rig.set_path(name).write_bytes(b"als")
    path = rig.set_path("test_old")
    gui = FakeGui(
        monkeypatch,
        ["test_old", "test_old", None, None, "test_new"],
        on_save=lambda: os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9)),
    )
    lom = MockTransport([DOWN, DOWN])
    assert session.open_set(lom, "test_new") >= 0.0
    assert gui.clicks == ["File > Save Live Set"]  # the old set was saved first
    assert gui.opened == [["open", "-a", rig.live_app, str(rig.set_path("test_new"))]]
    assert lom.calls == ["result = 1"] * 3  # polled until it answered


def test_open_set_does_not_save_live_over_a_set_rewritten_on_disk(monkeypatch, rig):
    for name in ("test_batch", "test_next"):
        rig.set_path(name).write_bytes(b"als")
    gui = FakeGui(monkeypatch, ["test_batch", "test_batch", "test_next"], save_enabled=False)
    session._remember("test_batch")  # Live loaded this version
    path = rig.set_path("test_batch")
    path.write_bytes(b"new batch, written offline")
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9))
    assert session.rewritten_on_disk("test_batch")
    session.open_set(MockTransport(), "test_next")
    assert gui.clicks == [] and path.read_bytes() == b"new batch, written offline"
    assert not session.rewritten_on_disk("test_next")  # remembered as loaded


def test_open_set_stops_when_both_the_file_and_live_changed(monkeypatch, rig):
    for name in ("test_batch", "test_next"):
        rig.set_path(name).write_bytes(b"als")
    gui = FakeGui(monkeypatch, ["test_batch"], save_enabled=True)
    session._remember("test_batch")
    path = rig.set_path("test_batch")
    os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9))
    with pytest.raises(Guard, match="changed on disk since Live loaded it and Live has unsaved changes"):
        session.open_set(MockTransport(), "test_next")
    assert gui.clicks == [] and gui.opened == []


def test_an_unknown_set_is_saved_as_before(monkeypatch, rig):
    rig.set_path("test_mine").write_bytes(b"als")
    assert not session.rewritten_on_disk("test_mine")


def test_open_set_refuses_to_reopen_the_front_set(monkeypatch, rig):
    rig.set_path("test_batch").write_bytes(b"als")
    gui = FakeGui(monkeypatch, ["test_batch"])
    with pytest.raises(Guard, match="would not reload"):
        session.open_set(MockTransport(), "test_batch")
    assert gui.opened == []
    with pytest.raises(Guard, match="no set"):
        session.open_set(MockTransport(), "test_missing")


def test_open_set_stops_if_the_lom_never_answers(monkeypatch, rig):
    rig.set_path("test_new").write_bytes(b"als")
    FakeGui(monkeypatch, [None, "test_new"])
    with pytest.raises(Guard, match="LOM did not answer"):
        session.open_set(Down(), "test_new", save_current=False, timeout_s=0.01)


def test_save(monkeypatch, rig):
    path = rig.set_path("test_kit")
    path.write_bytes(b"als")
    FakeGui(monkeypatch, ["test_kit"], save_enabled=False)
    assert session.save() is False  # nothing to save
    FakeGui(monkeypatch, ["test_kit"], on_save=lambda: os.utime(path, ns=(0, 1)))
    assert session.save("test_kit") is True
    FakeGui(monkeypatch, ["test_kit"])  # clicked, file never changes
    with pytest.raises(Guard, match="not rewritten"):
        session.save(timeout_s=0.01)
    FakeGui(monkeypatch, ["test_other"])
    with pytest.raises(Guard, match="not the front set"):
        session.save("test_kit")
    gui = FakeGui(monkeypatch, ["test_kit"])  # the click raised a prompt: the menu greys out, but nothing was saved
    monkeypatch.setattr(ui, "menu", lambda menu, item, tries=6: setattr(gui, "n_dialogs", 1) or True)
    monkeypatch.setattr(ui, "menu_enabled", lambda menu, item: gui.n_dialogs == 0)
    with pytest.raises(Guard, match="1 dialog.s. instead of saving test_kit.als"):
        session.save(timeout_s=0.01)


def test_copy_set(rig):
    rig.set_path("test_src").write_bytes(b"als data")
    assert session.copy_set("test_src", "test_dst").read_bytes() == b"als data"


def test_audio_clock_compares_positions():
    assert session.audio_clock_ok(MockTransport([McpResult("ok", 4.0), McpResult("ok", 7.2)]), wait_s=0)
    assert not session.audio_clock_ok(MockTransport([McpResult("ok", 0.0), McpResult("ok", 0.0)]), wait_s=0)


def test_other_agent_active_reads_the_live_log(rig):
    log = rig.live_log
    log.write_text(
        "2026-10-10T07:00:00.000001: info: RemoteScriptMessage: (AbletonLiveMCP) AbletonLiveMCP: connected: 127.0.0.1:5\n"
        "2026-10-10T07:15:11.464529: info: MemoryUsage: V: 508 GB\n"
    )
    assert session.last_lom_connection() == datetime(2026, 10, 10, 7, 0, 0, 1)
    assert session.other_agent_active(now=datetime(2026, 10, 10, 7, 4))
    assert not session.other_agent_active(now=datetime(2026, 10, 10, 7, 6))
    log.write_text("2026-10-10T07:15:11.464529: info: MemoryUsage: V: 508 GB\n")
    assert not session.other_agent_active()


def test_top_values():
    assert [session._gb(v) for v in ("1536M", "2G+", "512K", "0B")] == [1.5, 2.0, 0.0, 0.0]


def test_reopen_swaps_in_an_empty_set_answers_dont_save_then_opens_the_file(monkeypatch, rig):
    rig.set_path("test_batch").write_bytes(b"als")
    # In front, then the prompt (no title while a dialog is in front), then Untitled, then the set again.
    gui = FakeGui(monkeypatch, ["test_batch", "test_batch", "", "Untitled", "Untitled", "test_batch"])
    prompts = iter([1, 0, 0, 0, 0, 0, 0, 0])
    monkeypatch.setattr(ui, "dialogs", lambda: next(prompts, 0))
    keys = []
    monkeypatch.setattr(ui, "osa", lambda script, timeout=None: keys.append(script) or "")
    assert session.reopen(MockTransport(), None) >= 0.0
    assert gui.clicks == ["File > New Live Set"]  # never Save
    assert len(keys) == 1 and 'keystroke "d" using command down' in keys[0]  # Don't Save
    assert gui.opened == [["open", "-a", rig.live_app, str(rig.set_path("test_batch"))]]


def test_reopen_of_another_set_discards_the_front_one_without_saving(monkeypatch, rig):
    for name in ("test_a", "test_b"):
        rig.set_path(name).write_bytes(b"als")
    gui = FakeGui(monkeypatch, ["test_a", "test_a", "", "test_b"])
    prompts = iter([1, 0])
    monkeypatch.setattr(ui, "dialogs", lambda: next(prompts, 0))
    monkeypatch.setattr(ui, "osa", lambda script, timeout=None: "")
    session.reopen(MockTransport(), "test_b")
    assert gui.clicks == [] and len(gui.opened) == 1


def test_open_set_will_not_open_over_unsaved_changes_it_cannot_save(monkeypatch, rig):
    """8 Dec 2026: opening over a set Live would ask about left Live's prompt holding Live for hours."""
    rig.set_path("test_new").write_bytes(b"als")
    gui = FakeGui(monkeypatch, ["Untitled"], save_enabled=True)  # not a file the rig has: cannot be saved here
    with pytest.raises(session.Unsaved, match="unsaved changes") as got:
        session.open_set(MockTransport(), "test_new")
    assert got.value.front == "Untitled" and gui.opened == [] and gui.clicks == []
    gui = FakeGui(monkeypatch, ["Untitled", "Untitled", "test_new"], save_enabled=True, dialogs=1)
    session.open_set(MockTransport(), "test_new", save_current=False)  # the person chose: drop them
    assert gui.opened[0][:2] == ["open", "-a"] and 'keystroke "d" using command down' in gui.opened[1][-1]  # Don't Save


def test_open_set_stops_at_once_when_live_asks_instead_of_opening(monkeypatch, rig):
    for name in ("test_old", "test_new"):
        rig.set_path(name).write_bytes(b"als")
    path = rig.set_path("test_old")
    gui = FakeGui(monkeypatch, ["test_old"], on_save=lambda: os.utime(path, ns=(0, path.stat().st_mtime_ns + 10**9)))
    clock = iter(range(0, 1000))
    monkeypatch.setattr(session.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(session, "_save_front", lambda front, where: gui.__setattr__("n_dialogs", 1))
    with pytest.raises(session.Unsaved, match="asking something instead of opening test_new") as got:
        session.open_set(MockTransport(), "test_new")  # a 120 s wait before; now about PROMPT_S
    assert got.value.front == "test_old" and len(gui.opened) == 1


def test_a_finished_projects_set_is_never_saved_for_you(monkeypatch, rig):
    """8 Dec 2026: HW002 is released; opening another set from it saved the monitor's new track into its file. A set
    `keep_as_is` holds back is treated as one the rig cannot save: its unsaved changes refuse the open."""
    for name in ("test_done", "test_new"):
        rig.set_path(name).write_bytes(b"als")
    monkeypatch.setattr(session, "keep_as_is", lambda name: name == "test_done")
    saved = []
    monkeypatch.setattr(session, "_save_front", lambda front, where: saved.append(front))
    gui = FakeGui(monkeypatch, ["test_done"], save_enabled=True)
    with pytest.raises(session.Unsaved, match="finished project") as got:
        session.open_set(MockTransport(), "test_new")
    assert got.value.front == "test_done" and saved == [] and gui.opened == []
    assert not session.savable("test_done") and session.savable("test_new")
