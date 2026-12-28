"""Versions of a Moves piece (Anthony, 4 December 2026: "make different versions and then go back to zero").

Moves (static/shell/moves.js) makes the collage one move at a time. Its piece is a tree the page keeps and Live's
clips follow. A version is one whole piece in a numbered slot. Slot 0 is the empty piece: it is always there and never
changes, so going back to zero loses nothing. There is no save and no load: the page keeps the slot it is on after
every move, `+` copies it into a new slot, and a tap goes to another.

The slots are one file beside the tray, `<step folder>/versions.json` (zpkt.app.projects.step_dir):

    {"on": 2, "next": 3, "slots": {"1": {...}, "2": {...}}, "gone": [{"slot": 1, "st": {...}}]}

The app does not read a piece: it is the page's own state, kept whole (at most MAX_BYTES as JSON). Live is not
touched here. Switching versions is the page settling Live's clips to the piece it was given, as an undo does.

    moves.read                  {on, slots, st, origin}: the slot the piece is on, every slot's number, that slot's
                                piece, and the bar the pieces lie from in Live (the one key of a piece read here:
                                `origin`), so the empty slot knows which clips to clear
    moves.keep {slot, st}       keep the piece of a slot (never slot 0)
    moves.add {st?}             a new slot holding `st` (else a copy of the slot it is on), and go to it
    moves.go {slot}             go to a slot (0 is the empty piece)
    moves.drop {slot}           take a slot away; the last KEPT_GONE taken are kept in the file
                                ({"forget": true}: not kept, and the newest slot's number is free again)

`moves.read` is a read. The others are moves though they only write the file: the versions are the person's, so the
agent rule refuses an agent's (zpkt.app.effects). As moves they pass the wrong-set check: a piece is never kept
under one set's name while Live has another open.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.app import effects, projects
from zpkt.app.bus import BadRequest, Command, Reply

if TYPE_CHECKING:
    from zpkt.app.bus import Bus

FILE = "versions.json"
MAX_SLOTS = 8  # versions beside zero: what one row of keys holds on a phone
MAX_BYTES = 2_000_000  # one piece as JSON, its undo steps included
KEPT_GONE = 10


def file_of(set_name: str) -> Path:
    return projects.step_dir(set_name) / FILE


def load(path: Path) -> dict[str, Any]:
    """The file as {"on", "next", "slots", "gone"}, whole whatever is on the disk."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    listed = raw.get("slots")
    slots = {
        str(int(k)): v
        for k, v in (listed.items() if isinstance(listed, dict) else [])
        if str(k).isdigit() and int(k) > 0 and isinstance(v, dict)
    }
    on = raw.get("on")
    on = on if isinstance(on, int) and str(on) in slots else 0
    nxt = raw.get("next")
    least = max([0, *map(int, slots)]) + 1
    gone = raw.get("gone")
    return {
        "on": on,
        "next": max(nxt, least) if isinstance(nxt, int) else least,
        "slots": slots,
        "gone": [g for g in gone if isinstance(g, dict)] if isinstance(gone, list) else [],
    }


def store(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    tmp.replace(path)


def told(data: dict[str, Any]) -> Reply:
    on = data["on"]
    origins = [st["origin"] for st in data["slots"].values() if isinstance(st.get("origin"), int)]
    return 200, {
        "ok": True,
        "on": on,
        "slots": sorted(map(int, data["slots"])),
        "st": data["slots"].get(str(on)),
        "origin": min(origins) if origins else None,
    }


def slot_arg(args: Any, data: dict[str, Any], zero: bool) -> int:
    slot = args.get("slot")
    if isinstance(slot, bool) or not isinstance(slot, int) or not (str(slot) in data["slots"] or (zero and slot == 0)):
        raise BadRequest(f"'slot' is one of {sorted(map(int, data['slots']))}" + (" or 0" if zero else ""))
    return slot


def piece_arg(args: Any) -> dict[str, Any]:
    st = args.get("st")
    if not isinstance(st, dict):
        raise BadRequest("'st' is the piece as the page keeps it (an object)")
    if len(json.dumps(st)) > MAX_BYTES:
        raise BadRequest("the piece is too large to keep")
    return st


def read(path: Path, cmd: Command) -> Reply:
    return told(load(path))


def keep(path: Path, cmd: Command) -> Reply:
    data = load(path)
    slot = slot_arg(cmd.args, data, zero=False)
    data["slots"][str(slot)] = piece_arg(cmd.args)
    store(path, data)
    return told(data)


def add(path: Path, cmd: Command) -> Reply:
    data = load(path)
    if len(data["slots"]) >= MAX_SLOTS:
        raise BadRequest(f"there are {MAX_SLOTS} versions already: take one away first")
    st = piece_arg(cmd.args) if cmd.args.get("st") is not None else data["slots"].get(str(data["on"]), {})
    slot = data["next"]
    data["slots"][str(slot)] = json.loads(json.dumps(st))
    data["on"], data["next"] = slot, slot + 1
    store(path, data)
    return told(data)


def go(path: Path, cmd: Command) -> Reply:
    data = load(path)
    data["on"] = slot_arg(cmd.args, data, zero=True)
    store(path, data)
    return told(data)


def drop(path: Path, cmd: Command) -> Reply:
    data = load(path)
    slot = slot_arg(cmd.args, data, zero=False)
    st = data["slots"].pop(str(slot))
    if cmd.args.get("forget") is True:  # a check's own slot: as if it had never been (its number is free again)
        data["next"] = max([0, *map(int, data["slots"])]) + 1 if slot == data["next"] - 1 else data["next"]
    else:
        data["gone"] = [*data["gone"], {"slot": slot, "st": st}][-KEPT_GONE:]
    if data["on"] == slot:
        data["on"] = 0
    store(path, data)
    return told(data)


COMMANDS = {"moves.read": read, "moves.keep": keep, "moves.add": add, "moves.go": go, "moves.drop": drop}


def register(bus: Bus, file: Callable[[], Path]) -> None:
    """`file` says where the versions are, asked at every command: the desk may have moved to another song."""
    for kind, handler in COMMANDS.items():

        def run(cmd: Command, handler: Any = handler) -> Reply:
            reply: Reply = handler(file(), cmd)
            return reply

        effects.register(bus, kind, run, touches_live=kind != "moves.read")
