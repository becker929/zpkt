"""The timeline's own state (zpkt.app.line_commands): kept per set, one History row a change, undone with the desk's
undo, carried by "Go back", copied to a new version; an agent may change it."""

from __future__ import annotations

import pytest

from zpkt.app import line_commands
from zpkt.app.bus import BadRequest, Command


def ask(rig, kind, args=None, who="you", group=None):
    return rig.desk.bus.submit(Command(kind, who, args or {}, group=group))


def state(rig):
    return ask(rig, "line.read")[1]["state"]


def test_apply_keeps_the_state_and_undo_redo_take_it_back_and_forth(rig):
    assert state(rig) == line_commands.empty()
    code, did = ask(
        rig, "line.apply", {"actions": [{"do": "mark", "bars": [17, 32], "label": "break"}], "words": "A break"}
    )
    assert (
        code == 200 and did["entry"] and did["state"]["marks"] == [{"bars": [17, 32], "label": "break", "tone": "acc"}]
    )
    ask(rig, "line.apply", {"actions": [{"do": "note", "bars": 27, "label": "low"}, {"do": "focus", "bars": [17, 32]}]})
    assert state(rig)["notes"] == [{"bars": [27, 27], "label": "low"}]
    top = rig.desk.history.entries[-1]
    assert top["k"] == "line" and top["line"]["from"]["notes"] == [] and top["words"] == "Noted low"
    view = rig.desk.history.view()  # the row's words go with Undo, for a page without the rows (/line/)
    assert view["undo"]["words"] == "Noted low" and view["redo"] is None
    assert ask(rig, "history.undo")[0] == 200
    assert state(rig)["notes"] == [] and state(rig)["marks"][0]["label"] == "break"
    assert rig.desk.history.view()["redo"]["words"] == "Noted low"
    assert ask(rig, "history.redo")[0] == 200
    assert state(rig)["notes"] == [{"bars": [27, 27], "label": "low"}]
    first = rig.desk.history.entries[-2]["id"]
    assert ask(rig, "history.back", {"entry": first})[0] == 200  # going back past both is one step
    assert state(rig) == line_commands.empty()
    assert ask(rig, "history.undo")[0] == 200
    assert len(state(rig)["marks"]) == 1 and len(state(rig)["notes"]) == 1


def test_the_page_actions_change_nothing_kept_and_make_no_row(rig):
    n = len(rig.desk.history.entries)
    code, did = ask(
        rig,
        "line.apply",
        {"actions": [{"do": "play", "bars": [33, 33]}, {"do": "stop"}, {"do": "focus", "bars": "all"}]},
    )
    assert code == 200 and did["entry"] is None and len(rig.desk.history.entries) == n
    assert did["page"] == [{"do": "play", "bars": [33, 33]}, {"do": "stop"}, {"do": "focus", "bars": "all"}]


def test_lanes_clear_and_bad_actions(rig):
    ask(
        rig,
        "line.apply",
        {
            "actions": [
                {"do": "lane", "name": "T", "file": "/x.wav", "bpm": 160, "at": 33},
                {"do": "mark", "bars": [1, 4]},
            ]
        },
    )
    assert state(rig)["lanes"] == [{"name": "T", "file": "/x.wav", "bpm": 160, "at": 33}]
    ask(rig, "line.apply", {"actions": [{"do": "lane", "name": "T", "off": True}]})
    assert state(rig)["lanes"] == [] and state(rig)["marks"]
    ask(rig, "line.apply", {"actions": [{"do": "clear", "what": "all"}]})
    assert state(rig) == line_commands.empty()
    for bad in ([], [{"do": "boom"}], [{"do": "mark"}], [{"do": "lane", "name": "x"}], [{"do": "clear", "what": "x"}]):
        with pytest.raises(BadRequest):
            line_commands.apply(line_commands.empty(), bad)
        assert ask(rig, "line.apply", {"actions": bad})[0] == 400


def test_an_agent_may_change_the_timeline_and_its_session_is_named(rig):
    code, did = ask(
        rig, "line.apply", {"actions": [{"do": "mark", "bars": [5, 8], "label": "C"}]}, who="agent", group="ask-s1"
    )
    assert code == 200 and did["state"]["marks"][0]["label"] == "C"
    assert rig.desk.history.entries[-1]["who"] == "agent"


def test_a_new_version_starts_with_a_copy_of_the_timeline(rig):
    was = rig.desk.settings.set_name
    ask(rig, "line.apply", {"actions": [{"do": "mark", "bars": [1, 2], "label": "intro"}]})
    assert line_commands.copy(was, "song_v2") is True
    assert line_commands.load("song_v2")["marks"][0]["label"] == "intro"
    assert line_commands.copy(was, was) is False and line_commands.copy("song_none", "song_v3") is False


def test_a_stale_undo_steps_nothing_and_an_empty_one_says_so(rig):
    """A page that missed History updates names the row it saw (expect): the app steps nothing and says what is next
    now. Undo or redo with nothing to step is refused, never a quiet ok (monkey run, 8 December 2026)."""
    ask(rig, "line.apply", {"actions": [{"do": "note", "bars": 3, "label": "first"}], "words": "First"})
    seen = rig.desk.history.view()["undo"]["id"]
    ask(rig, "line.apply", {"actions": [{"do": "note", "bars": 5, "label": "second"}], "words": "Second"})
    code, out = ask(rig, "history.undo", {"expect": seen})
    assert code == 409 and not out["ok"] and "Second" in out["error"] and out["next"]["words"] == "Second"
    assert len(state(rig)["notes"]) == 2  # nothing undone
    code, out = ask(rig, "history.undo", {"expect": out["next"]["id"]})
    assert code == 200 and out["words"] == "Second" and len(state(rig)["notes"]) == 1
    assert ask(rig, "history.redo", {"expect": "x"})[0] == 400
    assert ask(rig, "history.redo")[0] == 200
    code, out = ask(rig, "history.redo")
    assert code == 409 and out["error"] == "Nothing to redo" and len(state(rig)["notes"]) == 2
