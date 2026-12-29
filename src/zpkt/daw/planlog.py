"""The log of plans: for each message of a person's, what was planned, what was done, and whether it was kept.

A small model that plans has to learn from what happened here: a message, the steps that were made of it, what the person
changed about them, and what stayed in the song. This is the format for that. It holds plans before any planner exists:
today an agent makes them, and its steps are the `--prompt`s that shadow mode asks for (zpkt.daw.shadow).

    <data_dir>/daw/plans/log.jsonl      a line for each thing that happened. Lines are only ever added

It stays on this machine, readable by its owner alone. Each line has `v` (the format's version), `e` (what happened) and
`t`. A message's id is on all that came from it, so ten commands for one message stay together.

    message   the person's words (zpkt.daw.asked), the messages before it, and how we know that it was this one
    song      the song as it was before the first edit for that message (`state`), and the last three edits before that
    call      a command of the agent's: its prompts, its edits, the small model's own, kept or only rendered
    plan      steps that were offered, and by whom. One that is turned down stays here: it says what not to do
    change    what the person did to a plan's steps, exactly, and the steps that this left
    pick      versions that were compared by ear, each with the gain that matched their loudness, and which one won
    verdict   what became of a call or a plan: kept, undone, replaced, wrong idea or neither; who says so, and how it is known
    next      the person's next words
    link      a call whose message was found later

`records()` puts them together, one record for each message. **What nobody knows is in `unknown`, and is not guessed.**
`to_learn_from()` and `to_test_with()` part them by song (zpkt.daw.locked).

    python -m zpkt.daw.planlog      how much there is, in numbers, after looking up what was not known before
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import time
import uuid
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from zpkt.daw import asked, locked, runs, say
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.words import BAR

VERSION = 1
LAST = 3  # edits before a message that go with it: "less" is about the one before
SPANS = 12  # stretches of bars that a track's playing is told in
FATES = ("kept", "undone", "replaced", "wrong idea", "neither")
Row = dict[str, Any]


def _file() -> Path:
    return runs.home() / "plans" / "log.jsonl"


def _new() -> str:
    return uuid.uuid4().hex[:12]


def _add(*events: Row) -> None:
    locked.home()
    t = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    text = "".join(json.dumps({"v": VERSION, "t": t, **e}, ensure_ascii=False, allow_nan=False) + "\n" for e in events)
    with os.fdopen(os.open(_file(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
        f.write(text)  # in one piece, so two commands at once don't mix their lines


def events() -> list[Row]:
    out = list[Row]()
    with contextlib.suppress(OSError):
        for line in _file().read_text().splitlines():
            with contextlib.suppress(ValueError):  # the last line of a file that is being written
                row = json.loads(line)
                if isinstance(row, dict) and row.get("v", 0) <= VERSION:  # a newer zpkt's lines are not for this one
                    out.append(row)
    return out


# ---- the song, small enough for a small model --------------------------------------------------------------------------

ROLES = (
    ("kick", r"kick|bd|bassdrum"), ("sub", r"sub|808"), ("bass", r"bass|reese|acid"), ("hats", r"hats?|hihats?|hh|oh|ch"),
    ("clap", r"claps?|snaps?"), ("snare", r"snares?|sd|rim\w*"), ("cymbal", r"rides?|crash(?:es)?|cymbals?"),
    ("percussion", r"perc\w*|toms?|shakers?|congas?|bongos?"), ("vocal", r"vocals?|vox|voice|chops?"),
    ("pad", r"pads?|strings?|atmos\w*|drone"), ("lead", r"leads?|melody|arps?|plucks?|stabs?|synths?|chords?|keys|piano"),
    ("effect", r"fx|risers?|sweeps?|noise|impacts?|downlifters?"), ("reverb", r"reverb|verb|hall|room|plate"),
    ("delay", r"delay|echo"), ("drums", r"drums?|beat|break\w*|loop"),
)  # fmt: skip


def role(name: str) -> str | None:
    """What a track is in the song, where its name says so. None: it doesn't."""
    words = re.sub(r"[\W_\d]+", " ", name.lower())
    return next((what for what, those in ROLES if re.search(rf"\b(?:{those})\b", words)), None)


def _plays(track: Any) -> list[list[int]]:
    """The bars in which a track has clips, from 1, stretches that touch as one. It is the nearest thing to the song's
    sections that a project has."""
    spans = list[list[int]]()
    for c in sorted((c for c in track["clips"] if not c.get("off")), key=lambda c: c["start"]):
        first, last = math.floor(c["start"] / BAR) + 1, max(math.floor(c["start"] / BAR) + 1, math.ceil(c["end"] / BAR))
        if spans and first <= spans[-1][1] + 1:
            spans[-1][1] = max(spans[-1][1], last)
        else:
            spans.append([first, last])
    return spans[:SPANS]


def state(project: Project) -> Row:
    """The song in a few hundred words: its tempo and bars, and each track's part in it, level, pan, sends and bars."""
    mix = say.mix_of(project)
    names = {t["id"]: t["name"] for t in project.tracks}
    for row, track in zip(mix["tracks"], project.tracks, strict=True):
        into = str(track.get("out") or "")
        if into == "group":
            into = names.get(track.get("group"), "group")
        elif into.startswith("track:"):
            into = names.get(int(into.split(":")[1]), into)
        if track["kind"] != "main":
            row |= {"role": role(track["name"]), "into": into or None, "on": bool(track.get("on", True))}
        if track["kind"] not in ("return", "main", "group"):
            row["plays"] = _plays(track)
        if not row.get("moves"):
            row.pop("moves", None)
    return {**mix, "roles_from": "the tracks' names", "unknown": ["sections", "audio stats"]}


# ---- a command of an agent's -------------------------------------------------------------------------------------------


def _target(line: str) -> str | None:
    """What an edit line sets: "Hats.volume". A later one of the same takes its place. None: it adds to the others."""
    hit = re.match(r"\s*([^=@]+?)\s*[=@]", line)
    return hit[1] if hit and "+device" not in line else None


def _fates(those: Iterable[Row], call: Row) -> list[Row]:
    """What this call shows about the kept edits before it: they are gone, or it sets the same thing again."""
    told, out = set[tuple[str, str]](), list[Row]()
    those = list(those)
    for e in those:
        if e["e"] == "verdict":
            told.update((e["about"], line) for line in e.get("lines") or [])
    mine = {_target(line) for lines in call["did"] for line in lines} - {None} if call["kept"] else set()
    for e in those:
        if e["e"] != "call" or not e["kept"] or e["folder"] != call["folder"]:
            continue
        lines = [line for made in e["did"] for line in made if (e["id"], line) not in told]
        gone = [line for line in lines if line not in call["edits_before"]]
        cleared = [line for line in lines if line not in gone and line not in call["edits_after"]]
        again = [line for line in lines if line not in gone and line not in cleared and _target(line) in mine]
        for what, some, how in (
            ("undone", gone, "the song no longer had it at the next command"),
            ("undone", cleared, "this command dropped it"),
            ("replaced", again, "a later command set the same thing again"),
        ):
            if some:
                who = "nobody knows" if some is gone else "agent"
                out.append({"e": "verdict", "about": e["id"], "message": e.get("message"), "what": what, "by": who,
                            "lines": some, "after": call["id"], "how": how})  # fmt: skip
    return out


def called(row: Row, said: Row | None, before: Project | None, edits_after: Sequence[str] = ()) -> str:
    """Write down a command that shadow mode has just seen (its `row`), and the message that it came from."""
    kept, seen = events(), set[str]()
    message = said["id"] if said else None
    folder, prior = str(row.get("folder") or row.get("project") or ""), list(row.get("edits_before") or [])
    call: Row = {
        "e": "call", "id": _new(), "message": message, "by": "agent", "way": row["by"], "command": row["command"],
        "prompts": row["prompts"], "did": row["did"], "worked": bool(row.get("worked")), "kept": bool(row.get("kept")),
        "project": row.get("project"), "folder": folder, "edits_before": prior,
        "edits_after": list(edits_after) if row.get("kept") else prior,
        "model": row.get("model"), "options": [{k: o[k] for k in ("prompt", "lines", "said", "failed", "same_as_yours") if k in o}
                                               for o in row.get("options") or []],
    }  # fmt: skip
    new = list[Row]()
    seen.update(e["id"] for e in kept if e["e"] == "message")
    if said and message not in seen:
        new.append({"e": "message", **said})
    known = any(e["e"] == "song" and e.get("message") == message and e["folder"] == folder for e in kept)
    if before is not None and not (message and known):
        new.append({"e": "song", "message": message, "call": call["id"], "project": call["project"], "folder": folder,
                    "set": row.get("set"), "state": state(before), "last_edits": prior[-LAST:]})  # fmt: skip
    _add(*new, call, *_fates(kept, call))
    return str(call["id"])


# ---- plans, and what a person says to them -----------------------------------------------------------------------------


def _steps(steps: Iterable[Row]) -> list[Row]:
    """Steps as the log keeps them: {"id", "text", "edits", "open"}. `edits` is empty and `open` says why, where a step has
    no edit yet. `off`: it is in the plan and was switched off."""
    out, ids = list[Row](), set[str]()
    for n, step in enumerate(steps, 1):
        ident = str(step.get("id") or f"s{n}")
        text, edits = " ".join(str(step.get("text") or "").split()), step.get("edits") or []
        if not text or ident in ids or not all(isinstance(e, dict) and e.get("do") for e in edits):
            raise ProjectError(f"step {n} is no step: it needs words, an id of its own, and edits that say what to do")
        ids.add(ident)
        out.append({"id": ident, "text": text, "edits": edits, "open": step.get("open") if not edits else None}
                   | ({"off": True} if step.get("off") else {}))  # fmt: skip
    return out


def plan(message: str | None, by: str, steps: Iterable[Row], shown: bool, name: str = "", **more: Any) -> str:
    """A plan that was made for a message. `by`: "planner", "agent" or "person"; `name`: which model. `shown`: the person
    saw it. `more`: what made it (`examples`: the ids of those in its prompt; `sure`: how sure it was)."""
    ident = _new()
    _add(
        {
            "e": "plan",
            "id": ident,
            "message": message,
            "by": by,
            "name": name,
            "shown": shown,
            "steps": _steps(steps),
            **more,
        }
    )
    return ident


def changed(steps: Sequence[Row], ops: Iterable[Row]) -> tuple[list[Row], list[Row]]:
    """The steps after what a person did to them, and what they did, with what was there before (`was`).

    {"do": "word", "step", "to"}                       other words; its edits are read anew by whoever calls this (`edits`)
    {"do": "number", "step", "edit", "field", "to"}    a tap on - or +: the third edit's "by" is now -2
    {"do": "off" or "on", "step"}                      switched off without taking it out
    {"do": "remove", "step"}, {"do": "add", "step": {...}, "at"}, {"do": "move", "step", "at"}      places from 0"""
    now, done = [{**s, "edits": [dict(e) for e in s["edits"]]} for s in _steps(steps)], list[Row]()
    for op in ops:
        what = op.get("do")
        if what == "add":
            at = max(0, min(int(op.get("at", len(now))), len(now)))
            fresh = {**op["step"], "id": op["step"].get("id") or f"n{_new()[:6]}"}
            now = _steps([*now[:at], fresh, *now[at:]])
            done.append({"do": "add", "step": now[at], "at": at})
            continue
        k = next((k for k, s in enumerate(now) if s["id"] == op.get("step")), None)
        if k is None:
            raise ProjectError(f"there is no step {op.get('step')!r} in this plan")
        one = now[k]
        if what == "remove":
            done.append({"do": what, "step": one["id"], "was": now.pop(k), "at": k})
        elif what == "move":
            at = max(0, min(int(op["at"]), len(now) - 1))
            now.insert(at, now.pop(k))
            done.append({"do": what, "step": one["id"], "was": k, "at": at})
        elif what in ("off", "on"):
            one.pop("off", None)
            one |= {"off": True} if what == "off" else {}
            done.append({"do": what, "step": one["id"]})
        elif what == "word":
            was = {"text": one["text"], "edits": one["edits"]}
            now[k] = _steps([{**one, "text": op["to"], "edits": op.get("edits") or [], "open": op.get("open")}])[0]
            done.append({"do": what, "step": one["id"], "was": was, "to": now[k]["text"], "edits": now[k]["edits"]})
        elif what == "number":
            edit, field, to = one["edits"][int(op["edit"])], str(op["field"]), op["to"]
            if type(edit.get(field)) not in (int, float) or type(to) not in (int, float) or not math.isfinite(to):
                raise ProjectError(f"{field!r} is no number of this step")
            done.append(
                {"do": what, "step": one["id"], "edit": int(op["edit"]), "field": field, "was": edit[field], "to": to}
            )
            edit[field] = to
        else:
            raise ProjectError(f"nobody can do {what!r} to a step")
    return now, done


def change(of: str, ops: Iterable[Row], words: str = "", by: str = "person") -> list[Row]:
    """What somebody did to a plan's steps. Answers the steps as they are now. `words`: what they said of it as a whole."""
    kept = events()
    first = next((e for e in kept if e["e"] == "plan" and e["id"] == of), None)
    if first is None:
        raise ProjectError(f"there is no plan {of!r}")
    last = next((e for e in reversed(kept) if e["e"] == "change" and e["plan"] == of), None)
    now, done = changed((last or first)["steps"], ops)
    _add(
        {
            "e": "change",
            "plan": of,
            "message": first["message"],
            "by": by,
            "ops": done,
            "steps": now,
            "words": asked.clean(words),
        }
    )
    return now


def pick(
    message: str | None, among: Sequence[Row], picked: str | None, by: str = "person", how: str = "by ear"
) -> None:
    """Versions that were heard side by side: {"id": a plan's or a call's, or "as it was", "gain_db": what was taken off or put
    on to match their loudness, "file"}. `picked`: one of the ids; None: neither of them."""
    ids = [str(row["id"]) for row in among]
    if len(set(ids)) < 2 or len(set(ids)) != len(ids) or (picked is not None and picked not in ids):
        raise ProjectError("a pick is between two versions or more, and names one of them or none")
    rows = [{"id": str(row["id"]), "gain_db": row.get("gain_db"), "file": row.get("file")} for row in among]
    _add({"e": "pick", "message": message, "among": rows, "picked": picked, "by": by, "how": how})


def verdict(about: str, what: str, by: str, how: str, words: str = "") -> None:
    """What became of a call or a plan. `how`: how it is known, as in "a tap on Keep"."""
    if what not in FATES or not how:
        raise ProjectError(f"a verdict is one of {', '.join(FATES)}, and says how it is known")
    of = next((e for e in events() if e.get("id") == about and e["e"] in ("call", "plan")), None)
    if of is None:
        raise ProjectError(f"there is no call and no plan {about!r}")
    _add(
        {
            "e": "verdict",
            "about": about,
            "message": of.get("message"),
            "what": what,
            "by": by,
            "how": how,
            "words": asked.clean(words),
        }
    )


# ---- what can be looked up later ---------------------------------------------------------------------------------------


def look_up(session: str = "", home: Path | None = None) -> int:
    """Find what was not known when it happened: the person's next words, and the message of a call that had none. With a
    `session`, only what was said there. Answers how much it found."""
    kept, new = events(), list[Row]()
    told = {e["message"] for e in kept if e["e"] == "next"}
    known = {e["id"] for e in kept if e["e"] == "message"}
    for e in kept:
        if e["e"] == "message" and e["id"] not in told and session in ("", e["session"]):
            where = asked.again(e["source"], e["session"], home)
            words = asked.after(where, e["id"]) if where else None
            if words:
                new.append({"e": "next", "message": e["id"], "words": words})
    linked = {e["call"] for e in kept if e["e"] == "link"}
    for e in kept:
        if session or e["e"] != "call" or e["message"] or e["id"] in linked or e["way"] != "cli":
            continue
        t = asked.when(e["t"])
        where = asked.gemini(e["prompts"], home or Path.home(), t) if t > time.time() - asked.RECENT_S else None
        said = asked.now(where, before=t) if where else None
        if said:
            new += [] if said["id"] in known else [{"e": "message", **said}]
            known.add(said["id"])
            new.append({"e": "link", "call": e["id"], "message": said["id"]})
    if new:
        _add(*new)
    return len(new)


# ---- a record for each message -----------------------------------------------------------------------------------------


def _agents_plan(calls: list[Row]) -> Row | None:
    """The agent's prompts as the steps of a plan, in their order, each once. Nobody was shown it."""
    steps = dict[str, Row]()
    for call in calls:
        for prompt in call["prompts"]:
            step = steps.setdefault(
                prompt.lower(), {"id": f"s{len(steps) + 1}", "text": prompt, "lines": [], "calls": []}
            )
            step["calls"].append(call["id"])
            if len(call["prompts"]) == 1 and len(call["did"]) == 1:  # else nobody knows which line is whose
                step["lines"] = call["did"][0]
    return {"by": "agent", "from": "its prompts", "shown": False, "steps": list(steps.values())} if steps else None


def _fate(call: Row, verdicts: list[Row]) -> Row:
    """What became of a call. A person's word counts for more than what the song shows, and the newest of each."""
    own = [v for v in verdicts if v["about"] == call["id"]]
    said = [v for v in own if v["by"] == "person"]
    if said:
        return {k: said[-1].get(k) for k in ("what", "by", "how", "t")}
    lines = {line for made in call["did"] for line in made}
    over = {line: v for v in own for line in v.get("lines") or []}
    if call["kept"] and lines and lines <= set(over):
        last = own[-1]
        return {k: last.get(k) for k in ("what", "by", "how", "t")}
    if call["kept"]:
        part = {"but": sorted({v["what"] for v in over.values()})} if over else {}
        return {"what": "in the song", "by": "nobody knows", "how": "nothing has taken it out since", **part}
    return {"what": "only rendered" if call["worked"] else "failed", "by": "agent", "how": "it was never kept"}


def records() -> list[Row]:
    """One record for each message, the oldest first, and one for each call whose message nobody knows."""
    out, moved = dict[str, Row](), {e["call"]: e["message"] for e in events() if e["e"] == "link"}

    def of(message: str | None, call: str = "") -> Row:
        ident = message or moved.get(call) or f"unknown/{call}"
        fresh: Row = {"v": VERSION, "id": ident, "words": None, "songs": [], "plans": [], "changes": [], "picks": [],
                 "calls": [], "verdicts": [], "next_words": None}  # fmt: skip
        return out.setdefault(ident, fresh)

    plain = ("words", "earlier", "source", "session", "by", "said_at", "how")
    for e in events():
        body = {k: v for k, v in e.items() if k not in ("v", "e", "message")}
        if e["e"] == "message":
            of(e["id"]).update({k: e.get(k) for k in plain})
        elif e["e"] == "song":
            row = of(e["message"], e["call"])
            if all(s["folder"] != e["folder"] for s in row["songs"]):
                row["songs"].append(body)
        elif e["e"] == "call":
            of(e["message"], e["id"])["calls"].append(body)
        elif e["e"] in ("plan", "change", "pick"):
            of(e["message"], str(e.get("id") or e.get("plan") or ""))[f"{e['e']}s"].append(body)
        elif e["e"] == "verdict":
            of(e["message"], e["about"])["verdicts"].append(body)
        elif e["e"] == "next":
            of(e["message"])["next_words"] = e["words"]
    for row in out.values():
        made = _agents_plan(row["calls"])
        row["plans"] = [*([made] if made else []), *row["plans"]]
        for call in row["calls"]:
            call["fate"] = _fate(call, row["verdicts"])
        lacks = {"the message": row["words"] is None, "the next words": row["next_words"] is None,
                 "the song": not row["songs"], "whether the person kept it": not any(v["by"] == "person" for v in row["verdicts"])}  # fmt: skip
        row["unknown"] = [what for what, so in lacks.items() if so]
    return list(out.values())


def _side(record: Row, kept: Row) -> str:
    """A message about two songs, one of them locked, is for testing alone."""
    sides = {locked.side(s["project"], (), kept) for s in [*record["songs"], *record["calls"]]} or {"neither"}
    return "test" if "test" in sides else "learn" if sides == {"learn"} else "neither"


def to_learn_from() -> list[Row]:
    """The records that a planner may learn from, or see as an example: a person's own words, about no locked song."""
    kept = locked._list()
    return [r for r in records() if r.get("words") and r.get("by") == "person" and _side(r, kept) == "learn"]


def to_test_with() -> list[Row]:
    """Those about a locked song. Whatever reads them must not learn."""
    kept = locked._list()
    return [r for r in records() if r.get("words") and r.get("by") == "person" and _side(r, kept) == "test"]


def shape() -> Row:
    """What is in the log, in numbers alone: nothing that anybody wrote."""
    rows = records()
    fates = Counter(call["fate"]["what"] for row in rows for call in row["calls"])
    steps = Counter(len(plan["steps"]) for row in rows for plan in row["plans"][:1])
    return {
        "messages": sum(r["words"] is not None for r in rows), "by a person": sum(r.get("by") == "person" for r in rows),
        "calls": sum(len(r["calls"]) for r in rows), "calls whose message nobody knows": sum(r["words"] is None for r in rows),
        "what became of the calls": dict(fates.most_common()), "messages by their number of steps": dict(sorted(steps.items())),
        "plans a person saw": sum(p["shown"] for r in rows for p in r["plans"]), "changes": sum(len(r["changes"]) for r in rows),
        "picks by ear": sum(len(r["picks"]) for r in rows), "next words known": sum(r["next_words"] is not None for r in rows),
        "to learn from": len(to_learn_from()), "to test with": len(to_test_with()),
    }  # fmt: skip


def main() -> None:
    print(f"looked up: {look_up()}")
    print("\n".join(f"  {what}: {n}" for what, n in shape().items()))


if __name__ == "__main__":
    main()
