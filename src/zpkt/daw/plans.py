"""Plans: a message, and the steps that an agent made of it. A person says whether they are the right ones.

People do not ask for edits one by one. "The drop doesn't hit" is an order for several, and none of them is in the words.
So two models have two jobs, and an answer on the page /daw/plans teaches each of them apart:

    message -> steps    the agent's: what should happen, one plain sentence for each thing, in order
    step -> edit        the small edit model's: "lower the hats by 2 dB in bars 33 to 64" is Hats, -2 dB, there

The person never judges words against edits here. They see the steps, each with the edit that it became, and can change,
remove, add and move them. What they changed says which steps were wrong, so nobody has to mark each one.

**This is a page to try, with invented messages** (zpkt.daw.plans_tryout). Its answers go to
<data_dir>/daw/plans/tryout.jsonl, readable by its owner alone, and nothing reads them for training. No real message is
shown here, and none is sent to a model.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import examples, orders, plans_tryout, runs, say
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.orders import Edit, Row

ANSWERS = ("right", "wrong idea", "no edit")  # "right" is written down as "right after changes" when there are any
MOST_STEPS = 20
LONGEST = 300  # letters of a step
NO_EDIT = "zpkt daw has no edit for this yet"


def _file() -> Path:
    return runs.home() / "plans" / "tryout.jsonl"


def _song() -> Project:
    return orders.song_of(plans_tryout.SONG)


# ---- a step and its edit -----------------------------------------------------------------------------------------------


def step(text: str) -> Row:
    """A step with the edits that it becomes: {"text", "edits", "plain", "why"}. `why`: what is open when there is none."""
    text, project = " ".join(text.split())[:LONGEST], _song()
    if not text:
        raise ProjectError("a step needs a few words")
    pieces = orders.taken(project, text, all_of_it=True)
    edits = [edit for row in pieces for edit in row["edits"]]
    open_ones = [row for row in pieces if not row["edits"]]
    if open_ones or not edits:
        asked = _by_the_model(project, text)
        if asked:
            edits, open_ones = asked, []
    why = ""
    if open_ones or not edits:
        wants = {orders.wants(row) for row in open_ones}
        why = NO_EDIT if not open_ones or wants & orders.NOT_FOR_ZPKT else open_ones[0]["why"]
        edits = []  # a half of a step is not the step
    return {"text": text, "edits": edits, "plain": [orders.plain(edit) for edit in edits], "why": why}


def _by_the_model(project: Project, text: str) -> list[Edit]:
    """What the rig's edit model makes of a step that the code alone cannot read. [] when it is not there, or asks."""
    rig = config.rig()
    if not rig.edit_model_url:
        return []
    try:
        model = say.the_rigs(rig, timeout=3.0)
        lines = say.understood(project, text, model, say.form(rig, model))
    except (ProjectError, OSError, ValueError, KeyError):
        return []
    edits = orders.of_lines(project, lines, plans_tryout.SONG)
    return [] if any(edit["do"] == "line" for edit in edits) else edits


# ---- the plans that wait -----------------------------------------------------------------------------------------------


def _plans() -> list[Row]:
    return [{"id": f"t{n}", **plan} for n, plan in enumerate(plans_tryout.PLANS)]


def _answers() -> dict[str, Row]:
    """The answers that count. "again" starts the try-out over; what was answered before stays in the file."""
    rows = examples._lines(_file())
    last = max((n for n, row in enumerate(rows) if row.get("answer") == "again"), default=-1)
    return examples._standing(rows[last + 1 :])


def queue() -> list[Row]:
    done = _answers()
    return [plan for plan in _plans() if plan["id"] not in done]


def shown(plan: Row, answer: Row | None = None) -> Row:
    """A plan as the page shows it. `answer`: one that was taken back, whose steps and words are there again."""
    first = [step(text) for text in plan["steps"]]
    steps = [{**one, "was": n} for n, one in enumerate(first)]
    if answer and answer["answer"].startswith("right"):
        steps = [{**step(row["text"]), "was": row["was"]} for row in answer["steps"]]
    return {
        "id": plan["id"], "message": plan["message"], "steps": steps, "first": [row["text"] for row in first],
        "agent": [step(orders.sentence(edit)) for edit in plan.get("agent") or []], "words": (answer or {}).get("words") or "",
        "sound": None,  # {"before": address, "after": address}, once a plan comes from a real render
    }  # fmt: skip


def state(skip: Sequence[str] = (), back: Row | None = None) -> Row:
    """What the page needs next: a plan, and how far this is."""
    waiting, done = queue(), _answers()
    plan = next((p for p in waiting if p["id"] == (back or {}).get("id")), None)
    plan = plan or next((p for p in waiting if p["id"] not in skip), waiting[0] if waiting else None)
    taught = [row["teaches"] for row in done.values()]
    return {
        "plan": shown(plan, back) if plan else None, "waiting": len(waiting), "of": len(_plans()), "answered": len(done),
        "taught": {"plans": sum(t["message_to_steps"] is not None for t in taught), "steps": sum(len(t["step_to_edit"]) for t in taught)},
    }  # fmt: skip


# ---- the answers -------------------------------------------------------------------------------------------------------


def _changes(first: Sequence[str], steps: Sequence[Row]) -> Row:
    """What the person did to the plan, which says what was wrong with it. The numbers are places, from 0."""
    held = [row["was"] for row in steps if row["was"] is not None]
    return {
        "kept": [n for row in steps if (n := row["was"]) is not None and row["text"] == first[n]],
        "reworded": [n for row in steps if (n := row["was"]) is not None and row["text"] != first[n]],
        "removed": [n for n in range(len(first)) if n not in held],
        "added": [k for k, row in enumerate(steps) if row["was"] is None],
        "moved": held != sorted(held),
    }


def teaches(message: str, answer: str, steps: Sequence[Row]) -> Row:
    """What an answer teaches, in its two parts.

    message_to_steps    {"message", "steps"}: for whoever makes plans. An empty list: the message asks for no edit.
                        None for a wrong idea: then nobody knows the right steps yet, only that these are not
    step_to_edit        the pairs for the small model, a step at a time, in its own form (zpkt.daw.say_daw)"""
    if answer == "wrong idea":
        return {"message_to_steps": None, "step_to_edit": []}
    pairs = [pair for row in steps for pair in orders.examples_of(_song(), row["text"], row["edits"])]
    return {"message_to_steps": {"message": message, "steps": [row["text"] for row in steps]}, "step_to_edit": pairs}


def decide(ident: str, answer: str, steps: Any = None, words: str = "") -> Row:
    """One answer of the person's. The edits are read from the steps again: the page sends only words."""
    plan = next((p for p in queue() if p["id"] == ident), None)
    if plan is None:
        raise ProjectError("this plan has an answer already: reload the page")
    if answer not in ANSWERS:
        raise ProjectError(f"an answer is one of: {', '.join(ANSWERS)}")
    first = [" ".join(text.split()) for text in plan["steps"]]
    given = list[Row]()
    if answer == "right":
        if not isinstance(steps, list) or len(steps) > MOST_STEPS:
            raise ProjectError(f"a plan is a list of up to {MOST_STEPS} steps")
        for row in steps:
            was = row.get("was")
            if was is not None and (type(was) is not int or not 0 <= was < len(first)):
                raise ProjectError("this step is not of this plan")
            given.append({**step(str(row.get("text") or "")), "was": was})
        if not given:
            raise ProjectError("the plan has no steps. If the message asks for none, say that it is no ask for sound")
    changes = _changes(first, given) if answer == "right" else None
    if changes and (changes["reworded"] or changes["removed"] or changes["added"] or changes["moved"]):
        answer = "right after changes"
    out: Row = {
        "t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "id": ident, "invented": True, "message": plan["message"], "first": first,
        "answer": answer, "steps": given, "changes": changes, "words": examples._tidy(words)[:5000],
        "teaches": teaches(plan["message"], answer, given),
    }  # fmt: skip
    _add(out)
    return out


def undo() -> Row | None:
    kept = _answers()
    if not kept:
        return None
    back = kept[list(kept)[-1]]
    _add({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "answer": "undone", "id": back["id"]})
    return back


def again() -> None:
    """Start the try-out over."""
    _add({"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "answer": "again"})


def _add(row: Row) -> None:
    file = _file()
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    json.dumps(row, allow_nan=False)
    examples._append(file, row)
