"""zpkt.daw.plans: a plan of steps, changed and answered, in the form of the log of plans. All of it is invented."""

from __future__ import annotations

import json
import stat
from typing import Any

import pytest

from zpkt.daw import orders, planlog, plans, plans_tryout, runs
from zpkt.daw.model import ProjectError


def first(n: int = 0) -> dict[str, Any]:
    return plans.shown(plans._plans()[n])


def test_every_invented_plan_can_be_shown() -> None:
    for plan in plans._plans():
        shown = plans.shown(plan)
        assert [s["text"] for s in shown["steps"]] == plan["steps"]
        assert all(s["edits"] for s in shown["agent"])
    who = {s["who"] for plan in plans._plans() for s in plans.shown(plan)["steps"]}
    assert who == {"model", "agent", "open"}  # one of each is in there to be tried


def test_what_an_agent_did_is_a_step_though_no_small_model_can_make_it() -> None:
    plan = next(p for p in plans._plans() if any(e["do"] == "notes" for e in p.get("agent") or []))
    steps = plans.shown(plan)["agent"]
    assert [(s["text"], s["who"], s["open"]) for s in steps] == [
        ("Mute the Kick in bars 29 to 32", "model", None),
        ("A new track, Riser", "agent", "a new track"),
        ("New notes on Riser in bars 25 to 32", "agent", "other notes"),
    ]
    plans.decide(plan["id"], "keep", steps)
    assert plans.taught() == {"plans": 1, "steps": 1, "not_these": 1}  # the notes teach a planner, not the small model
    gone = plans.step(edits=[{"do": "remove", "track": "Pad"}])
    assert gone["who"] == "nobody" and gone["text"] == "The track Pad deleted"


def test_a_step_says_who_can_make_it() -> None:
    assert plans.step("hats 3 dB down in bars 33 to 48")["edits"] == [
        {"do": "level", "track": "Hats", "by": -3, "bars": [33, 48]}
    ]
    assert plans.step("Add a riser in bars 29 to 32") | {"text": ""} == {
        "text": "", "edits": [], "who": "agent", "open": "a new part"}  # fmt: skip
    vague = plans.step("Turn the Ride down a little")
    assert vague["open"] == orders.HOW_MUCH and vague["guess"] == {"do": "level", "track": "Ride", "by": -2}
    assert plans.step(edits=[vague["guess"]])["text"] == "Lower the Ride by 2 dB"  # the words follow the number
    for wrong in ("  ", ""):
        with pytest.raises(ProjectError):
            plans.step(wrong)
    with pytest.raises(ProjectError):
        plans.step(edits=[{"do": "level", "track": "Tuba", "by": 1}])


def test_an_answer_keeps_what_was_changed_and_teaches_two_things() -> None:
    steps = first()["steps"]
    steps[0]["edits"][0] |= {"by": -3, "bars": [33, 48]}
    now = [steps[2], steps[0], {"id": "x1", "text": "mute the clap in bars 33 to 40"}]
    plans.decide("t0", "keep", now, "more subtle", {"before": 0, "plan": -0.84})
    (one,) = planlog.records(planlog.TRYOUT)
    assert one["words"] == plans_tryout.PLANS[0]["message"] and one["by"] == "invented"
    assert [p["by"] for p in one["plans"]] == ["planner", "agent"] and len(one["plans"][0]["steps"]) == 3
    ops = one["changes"][0]["ops"]
    assert [op["do"] for op in ops] == ["remove", "move", "number", "number", "add"] and ops[2]["was"] == -2
    assert one["changes"][0]["words"] == "more subtle" and one["verdicts"][0]["what"] == "kept"
    assert one["picks"][0]["among"][1] == {"id": "t0/plan", "gain_db": -0.8, "file": None}
    taught = plans.teaches(one)
    assert taught["message_to_steps"]["steps"] == [
        "Raise the Kick by 1.5 dB", "Lower the Hats by 3 dB in bars 33 to 48", "mute the clap in bars 33 to 40"]  # fmt: skip
    assert len(taught["step_to_edit"]) == 3 and "Lower the Pad by 3 dB in bars 33 to 64" in taught["not_these"]
    # the log of real messages has nothing of it, and nobody else can read the try-out
    assert planlog.records() == [] and planlog.to_learn_from() == []
    assert stat.S_IMODE((runs.home() / "plans/tryout.jsonl").stat().st_mode) == 0o600


def test_right_as_it_is_the_wrong_idea_and_nothing_to_do() -> None:
    plans.decide("t0", "keep", first()["steps"])
    plans.decide("t4", "neither", words="only for tonight")
    plans.decide("t6", "no edit")
    right, wrong, nothing = planlog.records(planlog.TRYOUT)
    assert right["changes"] == [] and right["picks"] == [] and plans.teaches(right)["not_these"] == []
    assert plans.teaches(wrong) == {
        "message_to_steps": None,
        "step_to_edit": [],
        "not_these": ["Lower the whole song by 6 dB"],
    }
    assert wrong["verdicts"][0]["words"] == "only for tonight"
    assert (
        plans.teaches(nothing)["message_to_steps"]["steps"] == [] and nothing["verdicts"][0]["what"] == "nothing to do"
    )
    assert plans.state()["done"] == 3 and plans.taught() == {"plans": 2, "steps": 3, "not_these": 1}


def test_an_answer_taken_back_is_there_again_with_its_changes() -> None:
    steps = first()["steps"][:2]
    plans.decide("t0", "keep", steps, "softer")
    back = plans.undo()
    got = plans.state(back=back)["plan"]
    assert got["id"] == "t0" and len(got["steps"]) == 2 and len(got["first"]) == 3 and got["words"] == "softer"
    assert plans.undo() is None and plans.state()["done"] == 0
    lines = (runs.home() / "plans/tryout.jsonl").read_text().splitlines()
    assert [json.loads(line)["e"] for line in lines] == ["message", "plan", "plan", "change", "verdict", "back"]
    plans.decide("t0", "keep", first()["steps"])
    plans.again()
    assert plans.state()["done"] == 0 and plans.undo() is None


@pytest.mark.parametrize(
    ("ident", "answer", "steps"),
    [("t0", "keep", []), ("t0", "keep", "all"), ("t0", "maybe", None), ("t99", "neither", None),
     ("t0", "keep", [{"id": "p1", "text": "a"}, {"id": "p1", "text": "b"}]), ("t0", "keep", [{"text": "a"}] * 21)],
)  # fmt: skip
def test_what_is_no_answer_is_refused(ident: str, answer: str, steps: Any) -> None:
    with pytest.raises(ProjectError):
        plans.decide(ident, answer, steps)
    assert plans.state()["done"] == 0


def test_whatever_was_done_to_the_steps_is_told_so_that_it_gives_the_same_again() -> None:
    import random

    dice = random.Random(3)
    start = planlog._steps([{**plans.step(text), "id": f"p{n}"} for n, text in enumerate(
        ["Lower the Hats by 2 dB", "Pan the Ride 20% right", "Add a riser", "Mute the Kick in bars 31 to 32", "Raise the Vocal by 1 dB"])])  # fmt: skip
    for _ in range(200):
        goal = [json.loads(json.dumps(s)) for s in dice.sample(start, dice.randint(1, 5))]
        for s in goal:
            if s["edits"] and "by" in s["edits"][0] and dice.random() < 0.5:
                s["edits"][0]["by"] += 1.5
                s["text"] = orders.sentence(s["edits"][0])
            if dice.random() < 0.3:
                s |= {"text": "Mute the Clap", "edits": [{"do": "mute", "track": "Clap"}], "open": None}
            if dice.random() < 0.2:
                s["off"] = True
        if dice.random() < 0.5:
            goal.insert(
                dice.randint(0, len(goal)),
                {"id": None, "text": "Mute the Bass", "edits": [{"do": "mute", "track": "Bass"}]},
            )
        now, _done = planlog.changed(start, planlog.done_to(start, goal))
        plain = [(s["text"], s["edits"], bool(s.get("off"))) for s in now]
        assert plain == [(s["text"], s["edits"], bool(s.get("off"))) for s in goal]
