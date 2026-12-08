"""The monkey test's strip (zpkt.app.monkey): running, stopping, stopped, and silent when it goes quiet."""

from __future__ import annotations

import pytest

from zpkt.app.bus import Bus, Command
from zpkt.app.monkey import SHOW_STOPPED_S, SILENT_S, Monkey


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_nothing_shows_until_a_monkey_says_something():
    assert Monkey().view() is None


def test_a_run_goes_running_stopping_stopped_and_the_stopped_strip_goes_after_a_while():
    clock = Clock()
    m = Monkey(clock)
    assert m.say("running", "Songs sheet", run="r1", page_port=8932)["state"] == "running"
    clock.t += 60
    seen = m.say("running", "Lane editor", run="r1")
    assert seen["since"] == 1000.0 and seen["what"] == "Lane editor" and seen["page_port"] == 8932
    m.say("stopping", "undoing", run="r1")
    clock.t += 30
    seen = m.say("stopped", "He came back", run="r1")
    assert seen["state"] == "stopped" and seen["since"] == clock.t
    clock.t += SHOW_STOPPED_S + 1
    assert m.view() is None


def test_he_comes_back_stopping_holds_against_a_late_running_from_the_same_run():
    m = Monkey(Clock())
    m.say("running", "Undo storm", run="r1")
    assert m.person_back() is True
    assert m.say("running", "Undo storm, step 2", run="r1")["state"] == "stopping"
    assert m.person_back() is False  # already stopping
    assert m.say("running", "Fresh run", run="r2")["state"] == "running"  # a new run starts clean


def test_a_person_does_not_stop_a_monkey_that_is_not_running():
    m = Monkey(Clock())
    assert m.person_back() is False
    m.say("stopped", "done", run="r1")
    assert m.person_back() is False and m.view()["state"] == "stopped"


def test_a_running_monkey_not_heard_from_goes_silent():
    clock = Clock()
    m = Monkey(clock)
    m.say("running", "Reloads", run="r1")
    clock.t += SILENT_S + 5
    seen = m.view()
    assert seen["state"] == "silent" and seen["since"] == 1000.0 and seen["heard_s"] == SILENT_S + 5


def test_a_wrong_state_is_refused():
    with pytest.raises(ValueError):
        Monkey().say("dancing")


def test_monkey_say_is_for_the_api_callers_only():
    from zpkt.app.desk import monkey_say

    class D:
        monkey = Monkey(Clock())

    bus = Bus()
    monkey_say(bus, D())  # type: ignore[arg-type]
    code, _ = bus.submit(Command("monkey.say", "you", {"state": "running", "run": "r1"}))
    assert code == 403 and D.monkey.view() is None
    code, reply = bus.submit(Command("monkey.say", "cli", {"state": "running", "what": "x", "run": "r1"}))
    assert code == 200 and reply["monkey"]["state"] == "running"
    code, _ = bus.submit(Command("monkey.say", "cli", {"state": "nope"}))
    assert code == 400
