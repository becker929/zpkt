"""The page of plans, /daw/plans: a message, the steps that were made of it, and a person who says what is right.

People do not ask for edits one by one. "The drop doesn't hit" is an order for several, and none of them is in the words.
So two models have two jobs, and one answer on the page teaches each of them apart (`teaches`):

    message -> steps    the planner's: what should happen, one plain sentence for each thing, in order
    step -> edit        the small edit model's: "Lower the Hats by 2 dB in bars 33 to 64"

The person never judges words against edits here. They see the steps, change a number with a tap, or say a step in their own
words. They hear the song without the plan and with it, equally loud. Then they keep it, or neither. Nobody marks each step:
what they changed says which were wrong.

Each step says who can make it: the small model, only the agent (a new part, other notes, a device's knob), or nobody yet.
One that lacks a number or a place says so. Every edit that zpkt daw has is a right step, whoever makes it.

**This is a page to try, with invented messages** (zpkt.daw.plans_tryout). The answers have the form of the log of plans
(zpkt.daw.planlog), in a book of their own, `tryout.jsonl`. Nothing learns from them. No real message is shown here, and
none is sent to a model.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import by_agent, orders, planlog, plans_tryout, say
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.orders import Edit, Row

ANSWERS = {"keep": "kept", "neither": "wrong idea", "no edit": "nothing to do"}  # a tap, and the log's word for it
MOST_STEPS = 20
LONGEST = 300  # letters of a step
GUESS_DB = 2.0  # what a tap on "by how much?" begins with
AGENTS = {  # what only an agent can make so far, in the page's words
    "a new part": "a new part", "other notes or sounds": "other notes or sounds", "an effect": "an effect",
}  # fmt: skip
QUIETER = re.compile(r"\b(?:down|lower|less|quiet\w*|soft\w*|reduce|duck|tame|back)\b", re.I)


def _song() -> Project:
    return orders.song_of(plans_tryout.SONG)


# ---- a step and its edits ----------------------------------------------------------------------------------------------


def step(text: str = "", edits: Any = None, off: bool = False) -> Row:
    """A step as the page has it: {"text", "edits", "who", "open"}. With `edits`, the words are made from them.

    who     "model": the small edit model can make it. "agent": only the agent can. "nobody": zpkt daw has no edit for it yet.
            "open": something is missing
    open    what is missing, or what the agent has to make
    guess   an edit to begin with, where only the amount is missing"""
    project = _song()
    if edits:
        edits = [orders.checked(edit, plans_tryout.SONG) for edit in edits]
        if len(edits) == 1:
            text = orders.sentence(edits[0])
    text = " ".join(str(text).split())[:LONGEST]
    if not text:
        raise ProjectError("a step needs a few words")
    out: Row = {"text": text, "edits": edits or [], "who": "model", "open": None} | ({"off": True} if off else {})
    if edits:
        return out | _able(edits)
    pieces = orders.taken(project, text, all_of_it=True)
    left = [row for row in pieces if not row["edits"]]
    if pieces and not left:
        return {**out, "edits": [edit for row in pieces for edit in row["edits"]]}
    asked = _by_the_model(project, text)
    if asked:
        return {**out, "edits": asked}
    left = left or (
        [] if pieces else [{"was": text, "said": None, "edits": [], "why": "which track, and what about it?"}]
    )
    wants = next((AGENTS[want] for row in left if (want := orders.wants(row)) in AGENTS), None)
    if wants:
        return {**out, "who": "agent", "open": wants}
    why = left[0]["why"]
    names = [name for row in left for name in orders.names_of(row["said"])]
    guess = {}
    if why == orders.HOW_MUCH and len(set(names)) == 1:
        guess = {"guess": {"do": "level", "track": names[0], "by": -GUESS_DB if QUIETER.search(text) else GUESS_DB}}
    return {**out, "who": "open", "open": why, **guess}


def _able(edits: Sequence[Edit]) -> Row:
    """Who can make these edits, by the hardest of them."""
    able = {by_agent.who(edit): edit for edit in edits}
    hard = able.get("nobody") or able.get("agent")
    if not hard:
        return {"who": "model", "open": None}
    return {"who": by_agent.who(hard), "open": by_agent.IS.get(hard["do"]) or hard.get("wants") or orders.plain(hard)}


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
    """The verdicts that count, by plan. "again" starts the try-out over, and what was said before stays in the file."""
    out = dict[str, Row]()
    for e in planlog.events(planlog.TRYOUT):
        if e["e"] == "again":
            out.clear()
        elif e["e"] == "verdict":
            out[str(e["message"])] = e
    return out


def queue() -> list[Row]:
    done = _answers()
    return [plan for plan in _plans() if plan["id"] not in done]


def _first(plan: Row, ident: str = "plan") -> list[Row]:
    if ident == "plan":
        steps = [step(text) for text in plan["steps"]]
    else:
        steps = [step(edits=[edit]) for edit in plan.get("agent") or []]
    return [{**row, "id": f"{ident[0]}{n}"} for n, row in enumerate(steps, 1)]


def shown(plan: Row, back: Row | None = None) -> Row:
    """A plan as the page shows it. `back`: {"steps", "words"} of an answer that was taken back: they are there again."""
    first = _first(plan)
    steps = [{**_who(row), "id": row["id"]} for row in back["steps"]] if back else first
    return {
        "id": plan["id"], "message": plan["message"], "steps": steps, "first": first,
        "agent": _first(plan, "agent"), "words": (back or {}).get("words") or "", "song": plans_tryout.SONG,
        "sound": None,  # {"before", "plan", "agent"}: files, once a plan comes from a render. None: the page makes its own
    }  # fmt: skip


def _who(row: Row) -> Row:
    return {
        **step(row["text"], off=bool(row.get("off"))),
        **({"edits": row["edits"], **_able(row["edits"])} if row["edits"] else {}),
    }


def state(skip: Sequence[str] = (), back: Row | None = None) -> Row:
    """What the page needs next: a plan, and how far this is."""
    waiting, done = queue(), _answers()
    plan = next((p for p in waiting if p["id"] == (back or {}).get("id")), None)
    plan = plan or next((p for p in waiting if p["id"] not in skip), waiting[0] if waiting else None)
    return {
        "plan": shown(plan, back if back and plan and plan["id"] == back["id"] else None) if plan else None,
        "left": len(waiting), "done": len(done), "of": len(_plans()), "taught": taught(),
    }  # fmt: skip


# ---- the answers -------------------------------------------------------------------------------------------------------


def teaches(record: Row) -> Row:
    """What the answer to a plan teaches, in its two parts.

    message_to_steps    {"message", "steps"}, for a planner. No steps: the message asks for no edit. None: it was the wrong
                        idea, so nobody knows the right steps, only that these are not
    step_to_edit        pairs for the small model, a step at a time, in its own form (zpkt.daw.say_daw)
    not_these           steps that were turned down, or were there before the person changed them"""
    plan = next(p for p in record["plans"] if p.get("shown"))
    now = [s for s in (record["changes"][-1]["steps"] if record["changes"] else plan["steps"]) if not s.get("off")]
    said = record["verdicts"][-1]["what"]
    if said == "wrong idea":
        return {"message_to_steps": None, "step_to_edit": [], "not_these": [s["text"] for s in plan["steps"]]}
    now = [] if said == "nothing to do" else now
    keep = {s["text"] for s in now}
    pairs = [pair for s in now if s["edits"] for pair in orders.examples_of(_song(), s["text"], s["edits"])]
    return {"message_to_steps": {"message": record["words"], "steps": [s["text"] for s in now]}, "step_to_edit": pairs,
            "not_these": [s["text"] for s in plan["steps"] if s["text"] not in keep]}  # fmt: skip


def taught() -> dict[str, int]:
    """How many of each the answers so far would teach, if the messages were real."""
    done = _answers()
    each = [teaches(r) for r in planlog.records(planlog.TRYOUT) if r["id"] in done and r["verdicts"] and r["plans"]]
    return {"plans": sum(t["message_to_steps"] is not None for t in each), "steps": sum(len(t["step_to_edit"]) for t in each),
            "not_these": sum(bool(t["not_these"]) for t in each)}  # fmt: skip


def decide(ident: str, answer: str, steps: Any = None, words: str = "", heard: Any = None) -> Row:
    """One answer of the person's. `heard`: the versions they listened to, {"plan": -1.2, "before": 0}, each with the dB
    that made it as loud as the others."""
    plan = next((p for p in queue() if p["id"] == ident), None)
    if plan is None:
        raise ProjectError("this plan has an answer already: reload the page")
    if answer not in ANSWERS:
        raise ProjectError(f"an answer is one of: {', '.join(ANSWERS)}")
    first = _first(plan)
    given = first
    if answer == "keep":
        if not isinstance(steps, list) or len(steps) > MOST_STEPS:
            raise ProjectError(f"a plan is a list of up to {MOST_STEPS} steps")
        given = [
            {**step(row.get("text") or "", row.get("edits"), bool(row.get("off"))), "id": row.get("id")}
            for row in steps
        ]
        if not [row for row in given if not row.get("off")]:
            raise ProjectError("the plan has no steps. If the message asks for none, say that there is nothing to do")
    _written(plan, first)
    names = {"before": "as it was", "plan": f"{ident}/plan", "agent": f"{ident}/agent"}
    among = [{"id": names[k], "gain_db": round(float(v), 1)} for k, v in (heard or {}).items() if k in names]
    how = {"keep": "a tap on Keep", "neither": "a tap on Neither", "no edit": "a tap on Nothing to do"}[answer]
    return planlog.answer(
        f"{ident}/plan", given, ANSWERS[answer], how, words[:5000], among if len(among) > 1 else (),
        f"{ident}/plan" if answer == "keep" and "plan" in (heard or {}) else None, book=planlog.TRYOUT,
    )  # fmt: skip


def _written(plan: Row, first: list[Row]) -> None:
    """The message and its plans, in the book once."""
    book, ident = planlog.TRYOUT, plan["id"]
    if any(e["e"] == "message" and e["id"] == ident for e in planlog.events(book)):
        return
    planlog._add(
        {"e": "message", "id": ident, "by": "invented", "words": plan["message"], "source": "invented"}, book=book
    )
    planlog.plan(ident, "planner", first, shown=True, name="invented", book=book, ident=f"{ident}/plan")
    if plan.get("agent"):
        planlog.plan(
            ident, "agent", _first(plan, "agent"), shown=True, name="invented", book=book, ident=f"{ident}/agent"
        )


def undo() -> Row | None:
    """Take the last answer back. Answers what it was, for the page to show again."""
    if not _answers():
        return None
    last = planlog.take_back(planlog.TRYOUT)
    if not last:
        return None
    ident = str(last["message"])
    kept = [e for e in planlog.events(planlog.TRYOUT, all_of_it=True) if e.get("answer") == last["answer"]]
    change = next((e for e in kept if e["e"] == "change"), None)
    steps = change["steps"] if change else _first(next(p for p in _plans() if p["id"] == ident))
    return {"id": ident, "steps": steps, "words": last.get("words") or ""}


def again() -> None:
    """Start the try-out over."""
    planlog._add({"e": "again"}, book=planlog.TRYOUT)
