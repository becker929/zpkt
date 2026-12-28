"""The desk's history: every control move, undo and redo, checkpoints, and what changed between two points.

A move is one control going from one value to another. Changes to the same control by the same person, one after
the other with nothing else in between, are one entry: a drag, then nudges, then more nudges are one step to undo,
back to where the control was before the first of them. The step ends when another control is touched, a checkpoint
is saved, something is undone, or SAME_CONTROL_S pass without a change. Controls that move at the same moment (the
parameters of a macro) are one entry together. Undo writes the "from" values back; redo the "to" values. A
revert to a checkpoint is one entry too, so it can be undone, and so is going back to just before any entry (`back`).

"Changed" counts against the base: the mix as it was at the last checkpoint saved or gone back to (`base`,
`base_name`, `changed`). Right after a save or a go back it is zero.

A checkpoint is the whole mix (zpkt.ableton_live.state: every fader, send, mute and device value of the set), saved as
<sets_dir>/state/<set>/<name>.json, so `zpkt ableton_live state put NAME` and `diff NAME` work on it as well. Every state
file there is a checkpoint here, including ones made outside the desk (B, the recipe; working-0854). Keys are the
state's keys ("Hats bus/desk EQ/1 Gain A", "Kick bus/volume"), which is what the pager reports for each control.

Each entry says who made it ("who": you, minilab, agent or sys; protocol.Who). A move by "sys" (the desk itself, a
monitor switch) is not a mix change and makes no entry, as before. An entry without "who" (every one written before
the field) is "you"; it is read and written back as it is.

The history itself is kept in history_dir()/<set>.json, so it outlives a server restart.

Moves made through the app's command bus (`record`) are entries too, and carry the bus's "who" (any of
zpkt.ableton_live.changes.WHO) and an optional "group": moves made together by one ask share a group and are one entry, so they
undo as one. Every settled entry also goes to the set's change stream (zpkt.ableton_live.changes.Stream) as one Change per
control, with the entry's group (or "gesture-<id>"), so "what did the agent touch" reads one file.

A batch of changes made as one ask (the command `live.change`, zpkt.app.change) is one entry of kind "change". It
holds the ask's words ("why"), its value moves ("moves", as any entry) and its device steps ("devices", in the order
they ran): {"op": "add", "track", "device", "at"} for a device put on a track, {"op": "move", "track", "device",
"from", "to"} for one moved along its chain. Undo writes the values back, then takes the device steps back last one
first (an added device is deleted, a moved one goes back to its index); redo runs the device steps again, then
writes the values. The history only keeps the steps: zpkt.app.change runs them in Live. Going back to before such an
entry (`back`) carries the device steps turned round ("remove" is an add taken back), so it too undoes as one.

A batch the person said yes to (`live.propose`, zpkt.app.propose) may also remove a device, make a track or run code.
Undo does not take those back: a removed device's settings are gone, and the app cannot know what code did. They are
kept in the entry's "stays", in the order they ran, each with its "words" ("Removed desk Sat from Hats bus"):
{"op": "remove", "track", "device", "at"}, {"op": "track", "kind", "name"}, {"op": "code", "does", "code"} (with
"failed" when Live reported an error: part of it may have run). Undo of such an entry takes back its values and its
"devices" and leaves its "stays"; the command's reply names them. When a device is removed, the entry's earlier
steps are rewritten as if the device had never been on the chain (`taken_out`), so undo still finds the others.

A change to step patterns (the step sequencer's commands, zpkt.app.steps_commands) is one entry of kind "steps": the
track, what was done ("edit": steps flipped or set, swing, clear; "length"; "paint"; "erase"; "track": a new drum
track), how many times ("count"), and its "spans" in the order they were changed: {"track", "bar", "bars", "state"},
where "state" is what that span of the Arrangement held before (None: no clip; else {"name", "notes"}). Undo puts
each span's state back, last one first, and keeps what it found there in its place, so redo is the same act in the
other order. The history only keeps the spans: zpkt.app.steps_commands writes them into Live (`swap`). Edits of one
pattern by one hand within STEPS_RUN_S of each other are one entry (a run of taps is one undo), as changes to one
control are. A new track stays after an undo (it is in the entry's "stays", as for a batch). Going back to before
such an entry (`back`) carries the spans, so it too undoes as one.

A change to the collage (zpkt.app.collage_commands: a clip placed, moved, edited, split, copied or deleted) is one
entry of kind "collage": what was done ("add", "move", "edit", "split", "duplicate", "delete"), the row's words ("Moved Synths clip to bar 9.2"), how many times
("count"), and "lanes": {"from": [...], "to": [...]}, a snapshot of each lane it touched before and after
(zpkt.ableton_live.collage.snapshot). Undo makes the lanes hold "from" again, redo "to"; the history only keeps them, and
zpkt.app.collage_commands writes them into Live (`swap`). Moves of one clip by one hand within STEPS_RUN_S of each
other are one entry, and so are edits of one clip. An effect on a lane (`collage.fx`) is an entry of kind "change"
with "run": ["fx", lane, move]; such batches by one hand within STEPS_RUN_S join too (`change_run`). Going back to before such an entry carries the lanes too.

The history is shared by the UDP thread, the web threads and the supervisor, so every method takes its one lock,
including the label table it shares with the desk.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zpkt.ableton_live import changes as live_changes
from zpkt.ableton_live import config
from zpkt.ableton_live import state as live_state
from zpkt.app import protocol

COALESCE_S = 2.0  # an entry not touched for this long is settled: it goes to the change stream
SAME_CONTROL_S = 30.0  # the same control changed again by the same person within this long: the same step
JOINERS = ("you", "minilab")  # whose changes to one control join into one step (a hand); an agent's are by group
COLLAGE_RUNS = ("move", "edit")  # the collage's changes that join into one entry when they follow one clip
STEPS_RUN_S = 5.0  # edits of one step pattern by the same hand within this long of each other: the same step
TOGETHER_S = 0.3  # another control moved within this long of the step: the same gesture (a macro's parameters)
EXPECT_S = 2.0  # a value the desk wrote itself (undo, redo, revert) is not a new move for this long
KEEP = 500  # entries kept on disk
HISTORY_SUBDIR = "mixdesk/history"  # under the rig's scratch_dir


def history_dir() -> Path:
    """Where History keeps <set>.json: <scratch_dir>/mixdesk/history."""
    return config.rig().scratch_dir / HISTORY_SUBDIR


NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}$")


def check_name(name: str) -> str:
    """A checkpoint name as it may be saved; ValueError says what a name may hold."""
    if not NAME_RE.match(name):
        raise ValueError("a checkpoint name is letters, digits, space . _ - (up to 60)")
    return name


def group_of(entry: dict[str, Any]) -> str:
    """The group a history entry belongs to: the one it was recorded with, else one per gesture."""
    return str(entry.get("group") or f"gesture-{entry['id']}")


def who_of(entry: dict[str, Any]) -> str:
    """Who made a history entry; an entry from before the field was "you"."""
    return str(entry.get("who", protocol.DEFAULT_WHO))


def turned(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Device steps turned round: what takes `steps` back, last one first. An add becomes a remove (and back), a
    move goes the other way."""
    out = []
    for s in reversed(steps):
        if s["op"] == "move":
            out.append({**s, "from": s["to"], "to": s["from"]})
        else:
            out.append({**s, "op": "remove" if s["op"] == "add" else "add"})
    return out


def taken_out(steps: list[dict[str, Any]], track: str, index: int) -> list[dict[str, Any]]:
    """Device steps (in the order they ran) rewritten for a chain that never held the device now at `index` of
    `track`, which is about to be removed for good. The indexes of the other devices' steps there count a chain
    without it, so undo and redo still land on the right devices. A step of the removed device itself is dropped:
    its moves, and its add when one of these steps put it there."""
    out: list[dict[str, Any]] = []
    at = index  # where the removed device sits after the step being looked at
    ours = True  # False before the step that added it: the chain did not hold it yet
    for s in reversed(steps):
        if not ours or s["track"] != track:
            out.append(s)
        elif s["op"] == "add":
            if s["at"] == at:
                ours = False
            else:
                out.append({**s, "at": s["at"] - (s["at"] > at)})
                at -= at > s["at"]
        elif s["to"] == at:  # the removed device itself moved: before this step it was at "from"
            at = s["from"]
        else:  # another device went from "from" to "to": where the removed one was before that
            was = at - (at > s["to"])
            was += was >= s["from"]
            moved = {**s, "from": s["from"] - (s["from"] > was), "to": s["to"] - (s["to"] > at)}
            if moved["from"] != moved["to"]:
                out.append(moved)
            at = was
    return out[::-1]


class Moved(Exception):
    """An undo or redo asked for a row that is no longer the next one: History moved on (another tab, an agent, the
    MiniLab). `next` is the row that would step now, as `History.view()` previews it."""

    def __init__(self, nxt: dict[str, Any] | None) -> None:
        super().__init__("History moved on")
        self.next = nxt


def left_by(entry: dict[str, Any] | None) -> list[str]:
    """What an undo of `entry` leaves as it is, in words: its removed devices, new tracks and code."""
    return [str(s.get("words") or s["op"]) for s in (entry or {}).get("stays", [])]


def same(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(float(a), float(b), abs_tol=1e-6)


def _whole_move(m: Any) -> bool:
    def side(v: Any) -> bool:
        return isinstance(v, list) and len(v) == 2

    return (
        isinstance(m, dict)
        and isinstance(m.get("key"), str)
        and side(m.get("to"))
        and (m.get("from") is None or side(m.get("from")))
    )


def _whole_entry(e: Any) -> bool:
    """An entry the history can undo: an id, and moves (and device steps) of the shape it writes."""
    return (
        isinstance(e, dict)
        and isinstance(e.get("id"), int)
        and not isinstance(e.get("id"), bool)
        and isinstance(e.get("moves"), list)
        and all(_whole_move(m) for m in e["moves"])
        and isinstance(e.get("devices", []), list)
        and all(isinstance(d, dict) for d in e.get("devices", []))
    )


def read_file(file: Path) -> tuple[list[dict[str, Any]], int, int]:
    """(entries, pos, seq) from a set's history file. A missing or broken file is an empty history; entries that
    are not whole are left out (an undo must never trip on one), and pos and seq are brought within them."""
    try:
        d = json.loads(file.read_text())
    except (OSError, ValueError):
        return [], 0, 0
    if not isinstance(d, dict) or not isinstance(d.get("entries"), list):
        return [], 0, 0
    raw = d["entries"]
    pos = d.get("pos")
    pos = pos if isinstance(pos, int) and not isinstance(pos, bool) else len(raw)
    kept_before = sum(1 for e in raw[: max(0, min(pos, len(raw)))] if _whole_entry(e))
    entries = [e for e in raw if _whole_entry(e)]
    ids = [e["id"] for e in entries]
    if len(set(ids)) != len(ids):  # ids name entries: two of one id cannot be told apart
        return [], 0, 0
    seq = d.get("seq")
    top = max(ids, default=0)
    seq = seq if isinstance(seq, int) and not isinstance(seq, bool) and seq >= top else max(top, len(entries))
    return entries, kept_before, seq


class History:
    def __init__(
        self,
        set_name: str,
        labels: dict[str, str],
        directory: Path | None = None,
        checkpoints: Path | None = None,
        clock: Callable[[], float] = time.time,
        changes: live_changes.Stream | None = None,
    ) -> None:
        """`directory` holds <set>.json (default history_dir()); `checkpoints` the set's zpkt.ableton_live states (default
        zpkt.ableton_live.state.folder(set_name)); `clock` gives seconds (tests pass their own); `changes` is the set's change
        stream (None: no stream is written)."""
        self.clock = clock
        self.changes = changes
        self._streamed: set[int] = set()  # ids of entries already in the stream
        self.first: dict[
            str, list[Any]
        ] = {}  # key -> [shown, raw] as first seen: the starting point "changed" counts from
        self.set_name, self.labels = set_name, labels
        self.directory = directory or history_dir()
        self.checkpoints_dir = checkpoints
        self.lock = threading.RLock()
        self.cur: dict[str, list[Any]] = {}  # key -> [shown, raw], as Live has it now
        self.expect: dict[str, list[tuple[float, float]]] = {}  # key -> [(raw the desk wrote, until)]: due back
        self.named = False  # an echo gave a written value its shown text: the page's rows want the view again
        self.base: dict[str, list[Any]] | None = None  # the values "changed" counts from; None until first asked
        self.base_name = ""  # the checkpoint they are from ("": the mix as first seen)
        self.quiet: set[str] = set()  # keys that are no part of the mix (the spectrum's device): never "changed"
        self.place: Callable[[str, Any], float | None] = lambda key, raw: None  # a raw value as a place 0..1
        self._tail: dict[int, dict[str, list[Any]]] = {}  # entry id -> {key: "to" as streamed}, for a step that grew
        self.file = self.directory / f"{set_name}.json"
        self.entries, self.pos, self.seq = read_file(self.file)
        self._streamed = {e["id"] for e in self.entries}  # what was on disk before this run is not written again

    # ---- the label table the desk shares ------------------------------------------------------------------------
    def add_labels(self, labels: dict[str, str]) -> None:
        """Names for keys the history has not named yet (the desk learns them from the pager's snapshot)."""
        with self.lock:
            for key, label in labels.items():
                self.labels.setdefault(key, label)

    # ---- what Live reports ---------------------------------------------------------------------------------------
    def baseline(self, values: dict[str, Any]) -> None:
        """The snapshot's values ({"page:slot": {"key", "s", "r"}}): the starting point, recorded as no move."""
        with self.lock:
            for v in values.values():
                if v.get("key") and v.get("r") is not None:
                    self.cur[v["key"]] = [str(v.get("s", "")).strip(), v["r"]]
                    self.first.setdefault(v["key"], list(self.cur[v["key"]]))
                    if self.base is not None:
                        self.base.setdefault(v["key"], list(self.cur[v["key"]]))

    def baseline_flags(self, tracks: list[str], solo: list[str], mute: list[str]) -> None:
        """Every track's solo and mute as the snapshot has them ("Kick bus/solo"): a starting point, no move."""
        with self.lock:
            for flag, on in (("solo", set(solo)), ("mute", set(mute))):
                for name in tracks:
                    key = f"{name}/{flag}"
                    self.cur[key] = ["on" if name in on else "off", name in on]
                    self.first.setdefault(key, list(self.cur[key]))
                    self.labels.setdefault(key, f"{name} {flag}")
                    if self.base is not None:
                        self.base.setdefault(key, list(self.cur[key]))

    def seen(
        self, key: str | None, shown: str, raw: Any, sys: bool = False, *, who: protocol.Who | None = None
    ) -> bool:
        """A control's value as Live reports it, moved by `who` (`sys=True` is who "sys", for older callers).
        Returns True if that made or extended a history entry."""
        if not key or raw is None:
            return False
        mover = who or ("sys" if sys else protocol.DEFAULT_WHO)
        with self.lock:
            shown = str(shown).strip()
            before = self.cur.get(key)
            self.cur[key] = [shown, raw]
            if before is not None and same(before[1], raw) and self._due(key, raw, consume=True):
                self._show(key, raw, shown)  # the echo of a write the desk made: it names the value
            if before is None or same(before[1], raw):
                return False
            if self.awaiting(key):  # the desk wrote this control a moment ago: what comes back is its echo
                if self._due(key, raw, consume=True):
                    self._show(key, raw, shown)
                return False
            if mover == "sys":
                return False
            now = self.clock()
            top = self.entries[-1] if self.entries and self.pos == len(self.entries) else None
            if self._same_control(top, [key], mover, now):  # the same control again, by the same hand: one step
                assert top is not None
                mine = top["moves"][0]
                self._grew(top)
                mine["to"] = [shown, raw]
                top["at"] = now
                if mine["from"] is not None and same(mine["from"][1], raw):  # back where it started: no step
                    self._drop_top()
                self._save()
                return True
            if (
                top
                and top["k"] == "move"
                and who_of(top) == mover
                and not top.get("group")
                and now - top["at"] < COALESCE_S
            ):
                mine = next((m for m in top["moves"] if m["key"] == key), None)
                if mine is not None and not isinstance(raw, bool):  # the same control, still moving (a macro's part)
                    mine["to"] = [shown, raw]
                    top["at"] = now
                    self._save()
                    return True
                if mine is None and now - top["at"] < TOGETHER_S:  # another control at the same moment: a macro
                    top["moves"].append(
                        {"key": key, "label": self.labels.get(key, key), "from": before, "to": [shown, raw]}
                    )
                    top["at"] = now
                    self._save()
                    return True
            self._push(
                {
                    "k": "move",
                    "moves": [{"key": key, "label": self.labels.get(key, key), "from": before, "to": [shown, raw]}],
                    "who": mover,
                }
            )
            self._save()
            return True

    def _same_control(self, top: dict[str, Any] | None, keys: list[str], who: str, now: float) -> bool:
        """True when a change to `keys` by `who` now belongs to the step on top: that step is one control's, these
        are changes to that control only, by the same hand, and it was last changed less than SAME_CONTROL_S ago."""
        if top is None or top["k"] != "move" or top.get("compare") or who not in JOINERS or who_of(top) != who:
            return False
        if len(top["moves"]) != 1 or any(k != top["moves"][0]["key"] for k in keys):
            return False
        if isinstance(top["moves"][0]["to"][1], bool):
            return False  # a switch thrown (a solo, a mute) is a step each time: on and off again is not "nothing"
        return bool(now - top["at"] < SAME_CONTROL_S)

    def _grew(self, entry: dict[str, Any]) -> None:
        """A step already in the change stream is about to grow: remember where the stream left each control."""
        if entry["id"] in self._streamed and entry["id"] not in self._tail:
            self._tail[entry["id"]] = {m["key"]: list(m["to"]) for m in entry["moves"]}

    def _drop_top(self) -> None:
        """The step on top moved nothing in the end: it is no step. What the stream has of it is written back."""
        entry = self.entries.pop()
        self.pos = len(self.entries)
        tail = self._tail.pop(entry["id"], None)
        if tail and self.changes is not None:
            at = live_changes.stamp(self.clock())
            self.changes.append(
                [
                    live_changes.change(m["key"], tail[m["key"]], m["to"], who_of(entry), at, group_of(entry))  # type: ignore[arg-type]
                    for m in entry["moves"]
                    if m["key"] in tail and not same(tail[m["key"]][1], m["to"][1])
                ]
            )

    def _due(self, key: str, raw: Any, consume: bool = False) -> bool:
        """True while a value the desk wrote for `key` (this raw value) is still due back from Live. Writes in a row
        are all due, since Live's echoes come late and in their own time."""
        waiting = self.expect.get(key, [])
        hit = next((w for w in waiting if raw is not None and same(w[0], raw)), None)
        if hit is not None and consume:
            waiting.remove(hit)
            if not waiting:
                self.expect.pop(key, None)
        return hit is not None

    def _expect(self, key: str, raw: Any, until: float) -> None:
        self.expect.setdefault(key, []).append((raw, until))

    def _show(self, key: str, raw: Any, shown: str) -> None:
        """Live reported what `shown` text a value the desk wrote has: put it in the entry that wrote it."""
        for e in reversed(self.entries[-5:]):
            for m in e.get("moves", []):
                if m["key"] == key and same(m["to"][1], raw):
                    if m["to"][0] != shown:
                        m["to"][0] = shown
                        self.named = True
                        self._save()
                    return

    def take_named(self) -> bool:
        """True once after an echo named a written value (its shown text is in the entry now)."""
        with self.lock:
            named, self.named = self.named, False
            return named

    # ---- moves made through the command bus ------------------------------------------------------------------------
    def expect_writes(self, pairs: list[list[Any]]) -> None:
        """The desk is about to write [[key, raw], ...] into Live: the values that come back are not new moves."""
        with self.lock:
            until = self.clock() + EXPECT_S
            for key, raw, *_ in pairs:
                self._expect(key, raw, until)

    def written(self, pairs: list[list[Any]]) -> None:
        """The write of [[key, raw], ...] has come back from Live: its echoes are due from now. A write that took
        longer than EXPECT_S (Live was busy) would else have its late echo read as a new move."""
        with self.lock:
            until = self.clock() + EXPECT_S
            for key, raw, *_ in pairs:
                waiting = self.expect.get(key, [])
                for i, w in enumerate(waiting):
                    if same(w[0], raw):
                        waiting[i] = (w[0], until)

    def record(
        self,
        pairs: list[list[Any]],
        who: protocol.Who | str,
        group: str | None = None,
        compare: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Moves the desk is writing for `who`: [[key, raw] or [key, raw, shown], ...] from what Live has now. One
        entry. Moves with the same `group` and `who` as the last entry join it, so an ask undoes as one. Returns the
        entry, or None when nothing moves. `compare` names a switch of compare states ({"name", "from", "to"}): the
        entry keeps it, and it is always an entry of its own."""
        if who not in live_changes.WHO:
            raise ValueError(f"who is one of {', '.join(live_changes.WHO)}, not {who!r}")
        with self.lock:
            now = self.clock()
            moves = []
            last: dict[str, list[Any]] = {}
            for p in pairs:  # one move per control: its last value (the desk writes only that, see commands)
                last[p[0]] = list(p)
            for key, raw, *rest in last.values():
                before = self.cur.get(key)
                shown = str(rest[0]) if rest else str(raw)
                if before is not None and same(before[1], raw):
                    continue
                moves.append({"key": key, "label": self.labels.get(key, key), "from": before, "to": [shown, raw]})
                self.cur[key] = [shown, raw]
            if not moves:
                return None
            self.expect_writes([[m["key"], m["to"][1]] for m in moves])
            top = self.entries[-1] if self.entries and self.pos == len(self.entries) else None
            joins = group and top and top["k"] == "move" and top.get("group") == group and who_of(top) == who
            joins = joins or (not compare and self._same_control(top, [m["key"] for m in moves], str(who), now))
            if joins and top and not compare and not top.get("compare"):
                self._grew(top)
                known = {m["key"]: m for m in top["moves"]}
                for m in moves:
                    if m["key"] in known:
                        known[m["key"]]["to"] = m["to"]
                    else:
                        top["moves"].append(m)
                top["at"] = now
                # a control brought back to where the gesture found it did not move; a gesture that moved nothing
                # is no step at all
                top["moves"] = [m for m in top["moves"] if m["from"] is None or not same(m["from"][1], m["to"][1])]
                if not top["moves"]:
                    top["moves"] = list(known.values())  # what _drop_top writes back to the stream
                    self._drop_top()
                    self._save()
                    return None
                self._save()
                return top
            entry: dict[str, Any] = {"k": "move", "moves": moves, "who": who}
            if group:
                entry["group"] = group
            if compare:
                entry["compare"] = dict(compare)
            self._push(entry)
            self._save()
            return entry

    # ---- a batch of changes: values and device steps as one entry ------------------------------------------------
    def new_change(self, who: protocol.Who | str, why: str, group: str | None = None) -> dict[str, Any]:
        """An entry for a batch, not yet in the history: it goes in with its first value or device step, so a
        batch that changes nothing leaves no row."""
        if who not in live_changes.WHO:
            raise ValueError(f"who is one of {', '.join(live_changes.WHO)}, not {who!r}")
        entry: dict[str, Any] = {"k": "change", "why": why, "moves": [], "devices": [], "who": who}
        if group:
            entry["group"] = group
        return entry

    def change_run(self, who: protocol.Who | str, why: str, run: list[Any]) -> dict[str, Any]:
        """An entry for a small batch that is one of a run about one thing (`run` names the thing: the collage's
        ["fx", lane, move]): the entry on top when it is a batch of the same run by the same hand within
        STEPS_RUN_S, with `why` as its words now; else a new one, as `new_change` gives it. So a slider let go a few
        times in a row is one row and one undo, which goes back to before the first."""
        if who not in live_changes.WHO:
            raise ValueError(f"who is one of {', '.join(live_changes.WHO)}, not {who!r}")
        with self.lock:
            top = self.entries[-1] if self.entries and self.pos == len(self.entries) else None
            if (
                top is not None
                and top["k"] == "change"
                and top.get("run") == run
                and who in JOINERS
                and who_of(top) == who
                and self.clock() - top["at"] < STEPS_RUN_S
            ):
                top["why"] = why
                top["count"] = int(top.get("count", 1)) + 1
                return top
        entry = self.new_change(who, why)
        entry["run"] = list(run)
        return entry

    def _in(self, entry: dict[str, Any]) -> None:
        if "id" not in entry:
            self._push(entry)
        entry["at"] = self.clock()

    def change_value(self, entry: dict[str, Any], key: str, before: list[Any], raw: Any) -> None:
        """The batch wrote `raw` to `key`, which Live had at `before` ([shown, raw]). The caller said so first
        (`expect_writes`), so the value that comes back from Live is not a new move."""
        with self.lock:
            self._in(entry)
            mine = next((m for m in entry["moves"] if m["key"] == key), None)
            if mine is None:
                entry["moves"].append(
                    {"key": key, "label": self.labels.get(key, key), "from": list(before), "to": [str(raw), raw]}
                )
            else:
                mine["to"] = [str(raw), raw]
            self.cur[key] = [str(raw), raw]
            self._save()

    def change_device(self, entry: dict[str, Any], step: dict[str, Any]) -> None:
        """A device step of the batch that Live has done."""
        with self.lock:
            self._in(entry)
            entry["devices"].append(dict(step))
            self._save()

    def change_stays(self, entry: dict[str, Any], step: dict[str, Any]) -> None:
        """A step of the batch that undo will not take back (a new track, code): kept so the row and undo say so."""
        with self.lock:
            self._in(entry)
            entry.setdefault("stays", []).append(dict(step))
            self._save()

    def change_removed(self, entry: dict[str, Any], step: dict[str, Any], nth: int) -> None:
        """The batch removed a device for good: `step` is {"op": "remove", "track", "device", "at", "words"} and
        `nth` says which device of that name on the track it was (1 for the first). It stays removed after an
        undo. What the entry holds of that device goes with it: its own device steps (`taken_out`) and the values
        the batch wrote to it, since an undo must not write them to another device of the same name."""
        track, name = step["track"], step["device"]
        with self.lock:
            self._in(entry)
            entry["devices"] = taken_out(entry["devices"], track, int(step["at"]))
            kept = []
            for m in entry["moves"]:
                rest = m["key"].removeprefix(track + "/") if m["key"].startswith(track + "/") else ""
                head, _, param = rest.partition("/")
                base, hash_, count = head.rpartition("#")
                label, n = (base, int(count)) if hash_ and count.isdigit() else (head, 1)
                if not param or label != name or n < nth:
                    kept.append(m)
                elif n > nth:  # a later device of that name is one earlier now
                    kept.append({**m, "key": f"{track}/{name if n == 2 else f'{name}#{n - 1}'}/{param}"})
            entry["moves"] = kept
            gone = f"{track}/{name if nth == 1 else f'{name}#{nth}'}/"
            for values in (self.cur, self.first, self.base or {}):
                for key in [k for k in values if k.startswith(gone)]:
                    del values[key]
            entry.setdefault("stays", []).append(dict(step))
            self._save()

    def stays_from(self, entry_id: int) -> list[str]:
        """What going back to before the entry `entry_id` leaves as it is, in words: the "stays" of that step and
        of every later one still in effect."""
        with self.lock:
            at = next((i for i, e in enumerate(self.entries[: self.pos]) if e["id"] == entry_id), None)
            if at is None:
                return []
            return [words for e in self.entries[at : self.pos] for words in left_by(e)]

    def change_done(self, entry: dict[str, Any], shown: dict[str, list[Any]]) -> dict[str, Any] | None:
        """The batch has ended (all of it, or up to a step that failed). `shown` is what Live shows now for the
        keys it wrote ({key: [shown, raw]}). A value that ended where it began is no move; a batch that moved
        nothing, and did nothing that stays, is no entry (None)."""
        with self.lock:
            for m in entry["moves"]:
                if m["key"] in shown:
                    m["to"] = list(shown[m["key"]])
                    self.cur[m["key"]] = list(m["to"])
            entry["moves"] = [m for m in entry["moves"] if not same(m["from"][1], m["to"][1])]
            if "id" not in entry:
                return None
            if not entry["moves"] and not entry["devices"] and not entry.get("stays"):
                if entry in self.entries:
                    at = self.entries.index(entry)
                    del self.entries[at]
                    self.pos -= at < self.pos
                self._save()
                return None
            self._save()
            return entry

    # ---- step patterns (zpkt.app.steps_commands) -----------------------------------------------------------------
    def steps_change(
        self,
        who: protocol.Who | str,
        track: str,
        what: str,
        bar: int,
        bars: int,
        spans: list[dict[str, Any]],
        count: int = 1,
        more: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A change to step patterns that Live has made: one entry of kind "steps" (the module docstring has its
        shape). `spans` say what each changed span held before. An "edit" of the pattern the entry on top is
        about, by the same hand and within STEPS_RUN_S of it, joins that entry: its count grows, and its spans
        stay, since they hold what was there before the first of the run. `more` is kept in a new entry as it is
        ("stays" for what undo leaves, "kit", "to")."""
        if who not in live_changes.WHO:
            raise ValueError(f"who is one of {', '.join(live_changes.WHO)}, not {who!r}")
        with self.lock:
            now = self.clock()
            top = self.entries[-1] if self.entries and self.pos == len(self.entries) else None
            if (
                what == "edit"
                and top is not None
                and top["k"] == "steps"
                and top.get("what") == "edit"
                and who in JOINERS
                and who_of(top) == who
                and (top["track"], top["bar"], top["bars"]) == (track, bar, bars)
                and now - top["at"] < STEPS_RUN_S
            ):
                top["count"] = int(top.get("count", 1)) + count
                top["at"] = now
                self._save()
                return top
            entry: dict[str, Any] = {
                "k": "steps",
                "who": who,
                "track": track,
                "what": what,
                "bar": bar,
                "bars": bars,
                "count": count,
                "spans": spans,
                "moves": [],
                **(more or {}),
            }
            self._push(entry)
            self._streamed.add(entry["id"])  # no control's value in it: nothing for the change stream
            self._save()
            return entry

    # ---- the collage (zpkt.app.collage_commands) -----------------------------------------------------------------
    def collage_change(
        self,
        who: protocol.Who | str,
        what: str,
        words: str,
        before: list[dict[str, Any]],
        after: list[dict[str, Any]],
        clip: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A change to the collage that Live has made: one entry of kind "collage" (the module docstring has its
        shape). A "move" (or an "edit") of the clip the entry on top moved (edited) last ("clip": {"from", "to"}: [track, start]), by the
        same hand and within STEPS_RUN_S of it, joins that entry: its count grows, its words say where the clip is
        now, and its "from" lanes stay, since they hold what was there before the first move of the run."""
        if who not in live_changes.WHO:
            raise ValueError(f"who is one of {', '.join(live_changes.WHO)}, not {who!r}")
        with self.lock:
            now = self.clock()
            top = self.entries[-1] if self.entries and self.pos == len(self.entries) else None
            if (
                what in COLLAGE_RUNS
                and clip is not None
                and top is not None
                and top["k"] == "collage"
                and top.get("what") == what
                and who in JOINERS
                and who_of(top) == who
                and top.get("clip") is not None
                and top["clip"]["to"][0] == clip["from"][0]
                and abs(float(top["clip"]["to"][1]) - float(clip["from"][1])) < 1e-6
                and now - top["at"] < STEPS_RUN_S
            ):
                names = {lane["name"] for lane in before}
                lanes = top["lanes"]
                lanes["from"] = [
                    *lanes["from"],
                    *(lane for lane in before if lane["name"] not in {x["name"] for x in lanes["from"]}),
                ]
                lanes["to"] = [*after, *(lane for lane in lanes["to"] if lane["name"] not in names)]
                top.update(count=int(top.get("count", 1)) + 1, at=now, words=words)
                top["clip"] = {"from": top["clip"]["from"], "to": clip["to"]}
                self._save()
                return top
            entry: dict[str, Any] = {
                "k": "collage",
                "who": who,
                "what": what,
                "words": words,
                "count": 1,
                "lanes": {"from": before, "to": after},
                "moves": [],
            }
            if clip is not None:
                entry["clip"] = clip
            self._push(entry)
            self._streamed.add(entry["id"])  # no control's value in it: nothing for the change stream
            self._save()
            return entry

    def record_line(
        self, who: protocol.Who | str, words: str, before: dict[str, Any], after: dict[str, Any]
    ) -> dict[str, Any]:
        """A change to the timeline's marks, notes or lanes (zpkt.app.line_commands): one entry of kind "line" with
        the whole state before and after ("line": {"from", "to"}). Undo puts "from" back, redo "to"."""
        if who not in live_changes.WHO:
            raise ValueError(f"who is one of {', '.join(live_changes.WHO)}, not {who!r}")
        with self.lock:
            entry: dict[str, Any] = {
                "k": "line",
                "who": who,
                "words": words,
                "line": {"from": before, "to": after},
                "moves": [],
            }
            self._push(entry)
            self._streamed.add(entry["id"])  # no control's value in it: nothing for the change stream
            self._save()
            return entry

    @staticmethod
    def _line_back(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
        """The timeline as the oldest of `entries` found it ("to") and as the newest left it ("from")."""
        mine = [e["line"] for e in entries if e.get("line")]
        return {"from": mine[-1]["to"], "to": mine[0]["from"]} if mine else None

    @staticmethod
    def _lanes_back(entries: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]] | None:
        """What takes the collage changes of `entries` (oldest first, all in effect) back as one act: each lane they
        touched as the oldest of them found it ("to"), and as the newest left it ("from"), for an undo of that."""
        to: dict[str, dict[str, Any]] = {}
        now: dict[str, dict[str, Any]] = {}
        for e in entries:
            lanes = e.get("lanes") or {}
            for lane in lanes.get("from") or []:
                to.setdefault(lane["name"], lane)
            for lane in lanes.get("to") or []:
                now[lane["name"]] = lane
        if not to and not now:
            return None
        back: dict[str, list[dict[str, Any]]] = json.loads(
            json.dumps({"from": list(now.values()), "to": list(to.values())})
        )
        return back

    def steps_swapped(self, entry: dict[str, Any]) -> None:
        """An undo or redo put the entry's spans back and left in each what it found there: keep that."""
        with self.lock:
            self._save()

    @staticmethod
    def _spans_back(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """What takes the step-pattern changes of `entries` (oldest first, all in effect) back as one act: their
        spans in the order an undo of each in turn would put them back, each span once, with the state the
        oldest change of it found. A span keeps the place of its last turn in that order, so a clip that was
        made longer is taken away before the shorter one is put back."""
        turn = [s for e in reversed(entries) for s in reversed(e.get("spans") or [])]
        last = {(s["track"], s["bar"], s["bars"]): i for i, s in enumerate(turn)}
        back: list[dict[str, Any]] = json.loads(json.dumps([turn[i] for i in sorted(last.values())]))
        return back

    def value(self, key: str) -> list[Any] | None:
        """[shown, raw] of a control as the desk last saw it."""
        with self.lock:
            v = self.cur.get(key)
            return None if v is None else list(v)

    def forget(self, entry: dict[str, Any] | None) -> None:
        """Take back an entry `record` just made when the write it stood for failed: the values go back too."""
        if entry is None:
            return
        with self.lock:
            if self.entries and self.entries[-1] is entry:
                self.entries.pop()
                self.pos = len(self.entries)
                for m in entry["moves"]:
                    if m["from"] is not None:
                        self.cur[m["key"]] = list(m["from"])
                    self.expect.pop(m["key"], None)
                self._save()

    def awaiting(self, key: str) -> bool:
        """True while a value the desk wrote itself is still due back from Live for `key`."""
        with self.lock:
            now = self.clock()
            waiting = [w for w in self.expect.get(key, []) if now < w[1]]
            if waiting:
                self.expect[key] = waiting
            else:
                self.expect.pop(key, None)
            return bool(waiting)

    def rebase(self, key: str, value: list[Any]) -> None:
        """Say a control was at `value` (not what it reads now) before its next move: a move made while the pinned
        version was heard counts from where Now was."""
        with self.lock:
            self.cur[key] = list(value)

    # ---- the change stream -----------------------------------------------------------------------------------------
    def flush_changes(self, force: bool = False) -> int:
        """Write the settled entries (not moved for COALESCE_S, or all when `force`) to the change stream: one Change
        per control, from where the gesture started to where it ended. Returns how many Changes were written."""
        if self.changes is None:
            return 0
        with self.lock:
            now = self.clock()
            written: list[live_changes.Change] = []
            for i, e in enumerate(self.entries):
                if e["id"] in self._streamed or e["k"] == "checkpoint":
                    self._streamed.add(e["id"])
                    continue
                last = i == len(self.entries) - 1
                if not force and last and now - e["at"] < COALESCE_S:
                    continue
                self._streamed.add(e["id"])
                written += self._changes_of(e)
            for e in self.entries:  # a step that grew after it was streamed: the rest of it, once it has settled
                tail = self._tail.get(e["id"])
                if tail is None or (not force and e is self.entries[-1] and now - e["at"] < COALESCE_S):
                    continue
                del self._tail[e["id"]]
                at = live_changes.stamp(e["at"])
                written += [
                    live_changes.change(m["key"], tail[m["key"]], m["to"], who_of(e), at, group_of(e))  # type: ignore[arg-type]
                    for m in e["moves"]
                    if m["key"] in tail and not same(tail[m["key"]][1], m["to"][1])
                ]
            if written:
                self.changes.append(written)
            return len(written)

    def _changes_of(
        self, entry: dict[str, Any], undo: bool = False, who: str | None = None, step: str = ""
    ) -> list[live_changes.Change]:
        at = live_changes.stamp(entry["at"])
        mover = who or who_of(entry)
        group = f"{step}-of-{group_of(entry)}" if step else group_of(entry)
        return [
            live_changes.change(
                m["key"],
                m["to"] if undo else m["from"],
                m["from"] if undo else m["to"],
                mover,  # type: ignore[arg-type]
                at,
                group,
            )
            for m in entry["moves"]
        ]

    def _stream_step(self, entry: dict[str, Any], undo: bool, who: str) -> None:
        """An undo or redo is its own Change per control, by the one who asked for it."""
        self.flush_changes(force=True)
        if self.changes is not None:
            self.changes.append(
                self._changes_of({**entry, "at": self.clock()}, undo=undo, who=who, step="undo" if undo else "redo")
            )

    # ---- undo, redo -----------------------------------------------------------------------------------------------
    def _push(self, entry: dict[str, Any], keep_redo: bool = False) -> dict[str, Any]:
        """A new entry at the place undo stands. A step drops what could be redone; a checkpoint (`keep_redo`)
        changes nothing in the mix, so the undone steps after it stay and can still be redone."""
        if not keep_redo:
            del self.entries[self.pos :]
        self.seq += 1
        entry.update(id=self.seq, at=self.clock())
        self.entries.insert(self.pos, entry)
        self.pos += 1
        if len(self.entries) > KEEP:
            cut = len(self.entries) - KEEP
            self.entries = self.entries[cut:]
            self.pos = max(0, self.pos - cut)
        return entry

    def _writes(self, moves: list[dict[str, Any]], side: str) -> list[list[Any]]:
        until = self.clock() + EXPECT_S
        out = []
        for m in moves:
            if m.get(side) is None:  # a control first heard in this step: there is no value before it to go back to
                continue
            raw = m[side][1]
            self._expect(m["key"], raw, until)
            self.cur[m["key"]] = list(m[side])  # what Live will have: counts are right before its echo comes back
            out.append([m["key"], raw])
        return out

    def undo(
        self, who: protocol.Who | str = protocol.DEFAULT_WHO, expect: int | None = None
    ) -> tuple[list[list[Any]], dict[str, Any] | None]:
        """[[key, raw], ...] to write, and the entry undone; checkpoints are passed over. `expect` is the id of the
        row the asker saw on top: when History has moved on since, nothing is undone (`Moved`)."""
        with self.lock:
            i = self.pos - 1
            while i >= 0 and self.entries[i]["k"] == "checkpoint":
                i -= 1
            if i < 0:
                return [], None
            e = self.entries[i]
            if expect is not None and e["id"] != expect:
                raise Moved(self.preview(e, "from"))
            self.pos = i
            self._save()
            self._stream_step(e, True, str(who))
            return self._writes(list(reversed(e["moves"])), "from"), e

    def redo(
        self, who: protocol.Who | str = protocol.DEFAULT_WHO, expect: int | None = None
    ) -> tuple[list[list[Any]], dict[str, Any] | None]:
        with self.lock:
            i = self.pos
            while i < len(self.entries) and self.entries[i]["k"] == "checkpoint":
                i += 1
            if i >= len(self.entries):
                return [], None
            e = self.entries[i]
            if expect is not None and e["id"] != expect:
                raise Moved(self.preview(e, "to"))
            self.pos = i + 1
            self._save()
            self._stream_step(e, False, str(who))
            return self._writes(e["moves"], "to"), e

    def revert(
        self, name: str, keys: list[str] | None = None, who: protocol.Who = protocol.DEFAULT_WHO
    ) -> tuple[list[list[Any]], dict[str, Any] | None]:
        """Every desk control (or only `keys`) back to checkpoint `name`, as one undoable entry."""
        with self.lock:
            moves = [
                {"key": k, "label": self.labels.get(k, k), "from": self.cur[k], "to": v["a"]}
                for k, v in self.compare(name, "now").items()
                if keys is None or k in keys
            ]
            if not moves:
                if keys is None:
                    self._rebase(name)  # already there: "changed" counts from this checkpoint all the same
                return [], None
            pairs, e = self._go({"k": "revert", "to": name, "moves": moves, "who": who})
            if keys is None:
                self._rebase(name)
            return pairs, e

    def _go(self, entry: dict[str, Any]) -> tuple[list[list[Any]], dict[str, Any]]:
        """Push a going-back entry (its moves' "to" are where the controls go) and hand over the writes."""
        e = self._push(entry)
        self._save()
        self._streamed.add(e["id"])
        if self.changes is not None:
            self.changes.append(self._changes_of(e))
        return self._writes(e["moves"], "to"), e

    def back(self, entry_id: int, who: protocol.Who | str = protocol.DEFAULT_WHO) -> tuple[list[list[Any]], Any]:
        """Every control back to where it was just before the entry `entry_id` (a step still in effect), as one
        undoable entry: that step and every later one are taken back together. KeyError when there is no such
        step, or it is undone already."""
        with self.lock:
            at = next(
                (i for i, e in enumerate(self.entries[: self.pos]) if e["id"] == entry_id and e["k"] != "checkpoint"),
                None,
            )
            if at is None:
                raise KeyError(entry_id)
            target: dict[str, list[Any]] = {}
            for e in reversed(self.entries[at : self.pos]):  # newest first: the oldest "from" of a control wins
                for m in e.get("moves", []):
                    if m["from"] is not None:
                        target[m["key"]] = list(m["from"])
            moves = [
                {"key": k, "label": self.labels.get(k, k), "from": self.cur[k], "to": v}
                for k, v in target.items()
                if k in self.cur and not same(self.cur[k][1], v[1])
            ]
            steps = [s for e in self.entries[at : self.pos] for s in e.get("devices", [])]
            run = next((e["run"] for e in self.entries[at : self.pos] if (e.get("run") or [""])[0] == "fx"), None)
            spans = self._spans_back(self.entries[at : self.pos])  # step patterns: put back by the caller (`swap`)
            lanes = self._lanes_back(self.entries[at : self.pos])  # the collage: put back by the caller, too
            line = self._line_back(self.entries[at : self.pos])  # the timeline's state: put back by the caller
            if not moves and not steps and not spans and not lanes and not line:
                return [], None
            first = self.entries[at]
            named = (
                first.get("compare", {}).get("name")
                or first.get("why")
                or (first["moves"][0]["label"] if first["moves"] else "")
                or first.get("track", "")
                or first.get("words", "")
            )
            what = {"id": entry_id, "label": named, "key": first["moves"][0]["key"] if first["moves"] else ""}
            entry: dict[str, Any] = {"k": "revert", "before": what, "moves": moves, "who": who}
            if steps:
                entry["devices"] = turned(steps)
            if run:  # a lane's effect is among them: the collage page reads its lanes again
                entry["run"] = list(run)
            if spans:
                entry["spans"] = spans
            if lanes:
                entry["lanes"] = lanes
            if line:
                entry["line"] = line
            return self._go(entry)

    # ---- what "changed" counts from --------------------------------------------------------------------------------
    def _rebase(self, name: str) -> None:
        self.base = {k: list(v) for k, v in self.cur.items()}
        self.base_name = name

    def _ensure_base(self) -> dict[str, list[Any]]:
        """The base, found on first use: the last checkpoint saved or gone back to, if its file is still there;
        else the mix as the desk first saw it."""
        if self.base is None:
            if not self.first:
                return {}  # nothing seen yet: asked again once the pager has reported
            last = next(
                (
                    e.get("name") or e.get("to")
                    for e in reversed(self.entries[: self.pos])
                    if e["k"] == "checkpoint" or (e["k"] == "revert" and e.get("to"))
                ),
                None,
            )
            base = {k: list(v) for k, v in self.first.items()}
            name = ""
            if last and self.has_checkpoint(last):
                with contextlib.suppress(OSError, ValueError, KeyError):
                    saved = self.load(last)
                    base.update({k: list(saved[k]) for k in base if k in saved})
                    name = last
            self.base, self.base_name = base, name
        return self.base

    def changed(self, now: dict[str, list[Any]] | None = None) -> list[str]:
        """The keys whose value (in `now`, default the desk's) differs from the base."""
        with self.lock:
            base = self._ensure_base()
            values = self.cur if now is None else now
            return sorted(
                k for k, v in values.items() if k in base and k not in self.quiet and not same(v[1], base[k][1])
            )

    # ---- checkpoints ----------------------------------------------------------------------------------------------
    def folder(self) -> Path:
        return self.checkpoints_dir or live_state.folder(self.set_name)

    def checkpoints(self) -> list[dict[str, Any]]:
        d = self.folder()
        out = []
        for p in sorted(d.glob("*.json"), key=lambda p: p.stat().st_mtime) if d.exists() else []:
            out.append({"name": p.stem, "at": p.stat().st_mtime})
        return out

    def has_checkpoint(self, name: str) -> bool:
        return bool(NAME_RE.match(name)) and (self.folder() / f"{name}.json").exists()

    def free_name(self, name: str) -> str:
        """`name`, or `name 2`, `name 3`... when a checkpoint already has it: a new one never overwrites an old one."""
        check_name(name)
        if not self.has_checkpoint(name):
            return name
        n = 2
        while self.has_checkpoint(f"{name[:56]} {n}"):
            n += 1
        return f"{name[:56]} {n}"

    def load(self, name: str) -> dict[str, live_state.ShownRaw]:
        """A checkpoint's values for the desk's keys (all the keys it has)."""
        if not NAME_RE.match(name):
            raise ValueError(f"bad checkpoint name {name!r}")
        return live_state.flatten(live_state.load(self.folder() / f"{name}.json"))

    def checkpoint(
        self,
        name: str,
        full: live_state.State,
        main_saved: dict[str, Any] | None,
        who: protocol.Who = protocol.DEFAULT_WHO,
    ) -> dict[str, Any]:
        """Save `full` (a state just taken) as checkpoint `name`, with the desk's own values on top (they are what
        the history knows), the monitor tracks as the desk leaves them (muted, not soloed) and Main's desk devices
        as they are when nothing is monitored. Adds a checkpoint entry to the history."""
        check_name(name)
        with self.lock:
            for tname, body in full["tracks"].items():
                mix = body["mixer"]
                if tname.startswith("mon "):
                    mix["mute"], mix["solo"] = (
                        live_state.ShownRaw.of("True", True),
                        live_state.ShownRaw.of("False", False),
                    )
                if tname == "Main" and main_saved:
                    for d in body["devices"]:
                        if d["name"] in main_saved and "Device On" in d["params"]:
                            on = main_saved[d["name"]]
                            d["params"]["Device On"] = live_state.ShownRaw.of("On" if on else "Off", on)
            # zpkt.ableton_live's State does not list a checkpoint's "name" and "made_by"; its readers keep unknown keys
            marked: Any = {**full, "name": name, "made_by": "mixdesk"}
            live_state.save(marked, self.folder() / f"{name}.json", self.set_name)
            e = self._push({"k": "checkpoint", "name": name, "moves": [], "who": who}, keep_redo=True)
            self._save()
            self._rebase(name)
            return e

    # ---- what changed ----------------------------------------------------------------------------------------------
    def compare(self, a: str, b: str = "now") -> dict[str, dict[str, Any]]:
        """{key: {"a": [shown, raw], "b": [shown, raw]}} for the desk's controls that differ between checkpoint `a`
        and `b` (a checkpoint, or "now"). Keys a checkpoint does not hold (a recipe holds only part) are left out."""
        with self.lock:
            va = self.load(a)
            vb = dict(self.cur) if b == "now" else self.load(b)
            out = {}
            for k in self.cur:
                x, y = va.get(k), vb.get(k)
                if x is not None and y is not None and not same(x[1], y[1]):
                    out[k] = {"a": x, "b": y}
            return out

    # ---- disk, and what the page shows -----------------------------------------------------------------------------
    def _save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_name(f".{self.file.name}.tmp")
        tmp.write_text(json.dumps({"entries": self.entries, "pos": self.pos, "seq": self.seq}))
        os.replace(tmp, self.file)

    def preview(self, entry: dict[str, Any] | None, side: str) -> dict[str, Any] | None:
        """What undoing (`side` "from") or redoing ("to") `entry` does: its id and, per control, the key, the place
        it goes to (None when the desk does not know the control's range) and the value as Live showed it."""
        if entry is None:
            return None
        moves = [m for m in entry.get("moves", []) if m[side] is not None]
        return {
            "id": entry["id"],
            "count": len(moves),
            "values": [[m["key"], self.place(m["key"], m[side][1]), m[side][0]] for m in moves[:32]],
            "words": self._words(entry, moves),
        }

    @staticmethod
    def _words(entry: dict[str, Any], moves: list[dict[str, Any]]) -> str:
        """The row in a few words, as /app/'s History names it ("mark 1", "warmer kick", "Kick volume +2"): what a
        page without the rows (the timeline) puts after "Undo" and "Redo"."""
        if entry.get("compare"):
            return str(entry["compare"].get("name") or "")
        k = entry.get("k")
        if k == "change":
            return str(entry.get("why") or "Change")
        if k == "steps":
            return str(entry.get("track") or "Steps")
        if k == "collage":
            return str(entry.get("words") or "Collage")
        if k == "line":
            return str(entry.get("words") or "Timeline")
        if k == "revert":
            return "Going back"
        if moves:
            label = str(moves[0].get("label") or moves[0].get("key") or "")
            return f"{label} +{len(moves) - 1}" if len(moves) > 1 else label
        return str(entry.get("words") or entry.get("why") or "")

    def view(self, last: int = 150) -> dict[str, Any]:
        with self.lock:
            start = max(0, len(self.entries) - last)
            undo = next((e for e in reversed(self.entries[: self.pos]) if e["k"] != "checkpoint"), None)
            redo = next((e for e in self.entries[self.pos :] if e["k"] != "checkpoint"), None)
            return {
                "t": "hist",
                "entries": self.entries[start:],
                "pos": self.pos - start,
                "can_undo": undo is not None,
                "can_redo": redo is not None,
                "undo": self.preview(undo, "from"),
                "redo": self.preview(redo, "to"),
                "checkpoints": self.checkpoints(),
            }
