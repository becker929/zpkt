"""The bus's gate: the checks before every move that touches Live, made inside the lock."""

from __future__ import annotations

import contextlib
from typing import Any

import pytest

from zpkt.app.bus import OK, Bus, Command, Gate, Refused, SetGuard, Spec


def _bus(gate: Gate | None = None, guard: SetGuard | None = None, held: list[str] | None = None) -> Bus:
    import contextlib

    @contextlib.contextmanager
    def lock() -> Any:
        if held is not None:
            held.append("in")
        yield
        if held is not None:
            held.append("out")

    bus = Bus(guard=guard, lock=lock, gate=gate)
    bus.register("mix.set", Spec(handler=lambda cmd: OK, effect="move", touches_live=True))
    bus.register("live.read", Spec(handler=lambda cmd: OK, effect="read", touches_live=True))
    return bus


def test_a_dialog_refuses_a_move_and_a_read_goes_through(tmp_path: Any) -> None:
    gate = Gate(dialogs=lambda: 1, music_flag=str(tmp_path / "flag"))
    bus = _bus(gate)
    code, body = bus.submit(Command("mix.set", "you", {}))
    assert code == 423 and "dialog" in body["error"]
    assert bus.submit(Command("live.read", "you", {}))[0] == 200


def test_an_open_without_saving_gets_past_a_dialog(tmp_path: Any) -> None:
    """It exists to answer Live's "Save changes?" prompt (Don't Save), so the prompt must not stop it: a person's
    song.open or project.open, and an agent's project.open (8 December 2026); an agent's song.open never."""
    bus = _bus(Gate(dialogs=lambda: 1, music_flag=str(tmp_path / "flag")))
    bus.register("song.open", Spec(handler=lambda cmd: OK, effect="move", touches_live=True))
    bus.register("project.open", Spec(handler=lambda cmd: OK, effect="move", touches_live=True, agent_may=True))
    assert bus.submit(Command("song.open", "you", {"name": "x", "unsaved": "discard"}))[0] == 200
    assert bus.submit(Command("song.open", "you", {"name": "x"}))[0] == 423
    assert bus.submit(Command("song.open", "agent", {"name": "x", "unsaved": "discard"}))[0] != 200
    assert bus.submit(Command("project.open", "agent", {"id": "x", "step": "y", "unsaved": "discard"}))[0] == 200
    assert bus.submit(Command("project.open", "agent", {"id": "x", "step": "y"}))[0] == 423


def test_cannot_look_means_no_move(tmp_path: Any) -> None:
    def broken() -> int:
        raise RuntimeError("System Events did not answer")

    code, body = _bus(Gate(dialogs=broken, music_flag=str(tmp_path / "flag"))).submit(Command("mix.set", "you", {}))
    assert code == 503 and "System Events" in body["error"]


def test_a_clear_look_is_kept_briefly_a_dialog_never(tmp_path: Any) -> None:
    looks: list[int] = []
    answers = iter([0, 1, 1])
    now = [0.0]

    def dialogs() -> int:
        n = next(answers)
        looks.append(n)
        return n

    gate = Gate(dialogs=dialogs, music_flag=str(tmp_path / "flag"), ttl_s=2.0, clock=lambda: now[0])
    bus = _bus(gate)
    assert bus.submit(Command("mix.set", "you", {}))[0] == 200
    assert bus.submit(Command("mix.set", "you", {}))[0] == 200  # kept: no second look
    assert looks == [0]
    now[0] = 3.0
    assert bus.submit(Command("mix.set", "you", {}))[0] == 423
    assert bus.submit(Command("mix.set", "you", {}))[0] == 423  # a dialog is looked at again every time
    assert looks == [0, 1, 1]


def test_music_flag_stops_everyone_but_the_person(tmp_path: Any) -> None:
    flag = tmp_path / "working-on-music"
    flag.write_text("")
    bus = _bus(Gate(dialogs=lambda: 0, music_flag=str(flag)))
    assert bus.submit(Command("mix.set", "you", {}))[0] == 200
    assert bus.submit(Command("mix.set", "minilab", {}))[0] == 200
    code, body = bus.submit(Command("mix.set", "cli", {}))
    assert code == 423 and "working on music" in body["error"]
    flag.unlink()
    assert bus.submit(Command("mix.set", "cli", {}))[0] == 200


def test_the_set_check_runs_inside_the_lock(tmp_path: Any) -> None:
    held: list[str] = []

    def open_set() -> str:
        held.append("asked")
        return "HW002"

    bus = _bus(guard=SetGuard("HW002", open_set), held=held)
    assert bus.submit(Command("mix.set", "you", {}))[0] == 200
    assert held == ["in", "asked", "out"]


def test_an_untitled_set_is_never_the_pages() -> None:
    guard = SetGuard("HW002", lambda: "", refuse_untitled=True)
    with pytest.raises(Refused) as exc:
        guard.check()
    assert exc.value.code == 409 and "no name" in str(exc.value)


def test_a_fake_live_without_a_path_is_let_through_when_not_refusing_untitled() -> None:
    SetGuard("HW002", lambda: "").check()


def test_a_command_that_finds_live_held_is_told_what_holds_it(tmp_path: Any) -> None:
    """The monkey test: Save while an open ran said "busy with another job (a render?)"."""
    import threading

    from zpkt.app.connections import LiveBusy

    held = threading.Lock()

    @contextlib.contextmanager
    def lock() -> Any:
        if not held.acquire(timeout=0.05):
            raise LiveBusy("Live is busy with another job (a render?). Try again in a moment.")
        try:
            yield
        finally:
            held.release()

    bus = Bus(lock=lock)
    inside, go = threading.Event(), threading.Event()

    def opening(cmd: Command) -> Any:
        inside.set()
        go.wait(5)
        return OK

    bus.register("song.open", Spec(handler=opening, effect="move", touches_live=True))
    bus.register("song.save", Spec(handler=lambda cmd: OK, effect="move", touches_live=True))
    t = threading.Thread(target=bus.submit, args=(Command("song.open", "you", {}),))
    t.start()
    inside.wait(5)
    code, body = bus.submit(Command("song.save", "you", {}))
    go.set()
    t.join(5)
    assert code == 503 and body["error"] == "Live is busy opening a song. Try again in a moment."
    assert bus.submit(Command("song.save", "you", {}))[0] == 200
