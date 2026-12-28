"""The timeline's own state (/line/): marks, notes and measured lanes on a song, kept by the app (Anthony,
5 December 2026: "This needs to share project management facilities with Zpkt so I can close, open, make new
versions, and undo ... Make it stateful").

The state belongs to a set (a song, or a version of one) and is one file beside the step's other files
(zpkt.app.projects.step_dir), `line-<set>.json`:

    {"marks": [{"bars": [17, 32], "label": "break", "tone": "acc"}],
     "notes": [{"bars": [27, 27], "label": "quietest"}],
     "lanes": [{"name": "HW002 collage", "file": "/.../C1-no-drums.wav", "bpm": 160, "at": 1}]}

Every change is one History row of kind "line" (zpkt.app.history.History.keep) holding the state before and after,
so the desk's undo and redo, and "Go back", take timeline changes back with Live's. Save as and starting a step copy
the file to the new set (`copy`), so a new version starts with its timeline.

    line.read                    {set, state}
    line.apply {actions, words}  carry out actions; one History row when the state changed. The actions:
                                 mark, note, lane (with "off" to remove), clear (marks | lanes | all) change the state;
                                 focus, play and stop are for the page that asked (the reply's and the event's "page")

Both are open to an agent: `line.apply` is a make (a file of the app's), and the page carries out "play" and "stop"
itself, as the person's own act, only when the person typed the command on that page (zpkt.app.effects).
"""

from __future__ import annotations

import contextlib
import json
import shutil
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.app import effects, projects
from zpkt.app.bus import BadRequest, Command, Reply
from zpkt.app.history import Entry, Part

if TYPE_CHECKING:
    from zpkt.app.bus import Bus
    from zpkt.app.desk import Desk

TONES = ("acc", "pin", "bad")
STATE_ACTS = ("mark", "note", "lane", "clear")
PAGE_ACTS = ("focus", "play", "stop")
MAX_ITEMS = 200  # marks, notes or lanes on one song
MAX_ACTIONS = 40  # in one call
MAX_LABEL = 60


def empty() -> dict[str, Any]:
    return {"marks": [], "notes": [], "lanes": []}


def file_of(set_name: str) -> Path:
    return projects.step_dir(set_name) / f"line-{set_name}.json"


def load(set_name: str) -> dict[str, Any]:
    """The set's state, whole whatever is on the disk."""
    try:
        raw = json.loads(file_of(set_name).read_text())
    except (OSError, ValueError):
        return empty()
    if not isinstance(raw, dict):
        return empty()
    return {k: [x for x in raw.get(k) or [] if isinstance(x, dict)][:MAX_ITEMS] for k in ("marks", "notes", "lanes")}


def save(set_name: str, state: dict[str, Any]) -> None:
    path = file_of(set_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(path)


def copy(from_set: str, to_set: str) -> bool:
    """A new version (Save as, a step started from this set) starts with this set's timeline. True when copied."""
    src = file_of(from_set)
    if not src.is_file() or from_set == to_set:
        return False
    dst = file_of(to_set)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        shutil.copyfile(src, dst)
        return True
    return False


def _bars(a: dict[str, Any], need: bool = True) -> list[float] | None:
    b = a.get("bars")
    if isinstance(b, int | float):
        b = [b, b]
    if isinstance(b, list) and 1 <= len(b) <= 2 and all(isinstance(x, int | float) and x >= 1 for x in b):
        lo, hi = float(min(b)), float(max(b))
        return [int(lo) if lo.is_integer() else lo, int(hi) if hi.is_integer() else hi]
    if need:
        raise BadRequest(f"{a.get('do')!r} needs 'bars': [first, last], counted from 1")
    return None


def _label(a: dict[str, Any]) -> str:
    return " ".join(str(a.get("label") or "").split())[:MAX_LABEL]


def apply(state: dict[str, Any], actions: list[Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """(the new state, the page's actions). Checks every action before any is carried out."""
    if not isinstance(actions, list) or not actions:
        raise BadRequest("'actions' is a list of at least one action")
    if len(actions) > MAX_ACTIONS:
        raise BadRequest(f"at most {MAX_ACTIONS} actions in one call")
    new = {k: [dict(x) for x in v] for k, v in state.items()}
    page: list[dict[str, Any]] = []
    for a in actions:
        if not isinstance(a, dict) or a.get("do") not in (*STATE_ACTS, *PAGE_ACTS):
            raise BadRequest(f"an action's 'do' is one of {', '.join((*STATE_ACTS, *PAGE_ACTS))}")
        do = a["do"]
        if do == "mark":
            bars = _bars(a)
            new["marks"] = [m for m in new["marks"] if m.get("bars") != bars]
            tone = a.get("tone") if a.get("tone") in TONES else "acc"
            new["marks"].append({"bars": bars, "label": _label(a), "tone": tone})
        elif do == "note":
            new["notes"].append({"bars": _bars(a), "label": _label(a)})
        elif do == "lane":
            name = " ".join(str(a.get("name") or "").split())[:MAX_LABEL]
            if not name:
                raise BadRequest("a lane needs a 'name'")
            new["lanes"] = [x for x in new["lanes"] if x.get("name") != name]
            if not a.get("off"):
                if not isinstance(a.get("file"), str) or not a["file"].strip():
                    raise BadRequest("a lane needs the 'file' to measure (a bounce or a render in the home folder)")
                lane: dict[str, Any] = {"name": name, "file": a["file"].strip()}
                if isinstance(a.get("bpm"), int | float) and 40 <= a["bpm"] <= 300:
                    lane["bpm"] = a["bpm"]
                lane["at"] = int(a["at"]) if isinstance(a.get("at"), int | float) and a["at"] >= 1 else 1
                new["lanes"].append(lane)
        elif do == "clear":
            what = a.get("what") or "marks"
            if what not in ("marks", "lanes", "all"):
                raise BadRequest("'clear' takes 'what': marks, lanes or all")
            if what in ("marks", "all"):
                new["marks"], new["notes"] = [], []
            if what in ("lanes", "all"):
                new["lanes"] = []
        else:
            act: dict[str, Any] = {"do": do}
            if do in ("focus", "play"):
                if a.get("bars") == "all" and do == "focus":
                    act["bars"] = "all"
                elif (span := _bars(a, need=do == "play")) is not None:
                    act["bars"] = span
            page.append(act)
    for k in new:
        new[k] = new[k][-MAX_ITEMS:]
    return new, page


def words_of(actions: list[dict[str, Any]], said: str) -> str:
    if said.strip():
        return " ".join(said.split())[:120]
    first = actions[0]
    what = {"mark": "Marked", "note": "Noted", "lane": "Lane", "clear": "Cleared"}.get(str(first.get("do")), "Timeline")
    return f"{what} {first.get('label') or first.get('name') or first.get('what') or ''}".strip()


# ---- on the bus ------------------------------------------------------------------------------------------------------


def read(desk: Desk, cmd: Command) -> Reply:
    name = desk.settings.set_name
    return 200, {"ok": True, "set": name, "state": load(name)}


def put(desk: Desk, state: dict[str, Any]) -> None:
    """Write a state back (an undo, a redo, a going back) and tell the pages."""
    name = desk.settings.set_name
    save(name, state)
    desk.push_app({"t": "line", "set": name})


def line_back(rows: Sequence[Entry]) -> dict[str, Any] | None:
    """The timeline as the oldest of `rows` found it ("to") and as the newest left it ("from")."""
    mine = [e["line"] for e in rows if e.get("line")]
    return deepcopy({"from": mine[-1]["to"], "to": mine[0]["from"]}) if mine else None


def line_put(desk: Desk, entry: Entry, forward: bool) -> list[str]:
    put(desk, entry["line"]["to" if forward else "from"])
    return []


LINE = Part("line", line_back, line_put)


def run_apply(desk: Desk, cmd: Command) -> Reply:
    name = desk.settings.set_name
    before = load(name)
    actions = cmd.args.get("actions")
    if not isinstance(actions, list):
        raise BadRequest("'actions' is a list of at least one action")
    after, page = apply(before, actions)
    entry = None
    if after != before:
        save(name, after)
        words = words_of(cmd.args["actions"], str(cmd.args.get("words") or ""))
        entry = desk.history.keep(cmd.who, {"k": "line", "words": words, "line": {"from": before, "to": after}})
        desk.push(desk.history.view())
    event: dict[str, Any] = {"t": "line", "set": name, "who": cmd.who}
    if page:
        event["page"] = page
    if cmd.group:
        event["group"] = cmd.group  # an agent's: "ask-<session>"; the page that sent that turn carries out "page"
    desk.push_app(event)
    return 200, {"ok": True, "set": name, "state": after, "page": page, "entry": entry and entry["id"]}


def register(bus: Bus, desk: Desk) -> None:
    effects.register(bus, "line.read", lambda cmd: read(desk, cmd))
    effects.register(bus, "line.apply", lambda cmd: run_apply(desk, cmd))
