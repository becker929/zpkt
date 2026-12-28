"""The `clips` step of live.propose: move the clips of some lanes of a group to a bar, and shift the others.

{"clips": "<group>", "lanes": ["Synths"], "to_bar": 1} moves every clip on the group's lanes whose names are or
begin with "Synths" so the first of them starts at bar 1. They move as one block and keep their spacing. With
"shift" (the default), the others make room: the gap the block leaves closes, and the clips from the new place on
move later by the block's length. {"after": "Voices"} instead of "to_bar" puts the block where the last clip of
those lanes ends (after they have shifted).

It costs two calls to Live: one read of the group's lanes, one call that moves the clips. The plan itself is
worked out here (`plan`), so a test needs no Live. A clip is moved by copying it to its new place and deleting the
old one (Live has no move), through a parking place past the song's end, so no clip lands on one that has not
moved yet. Undo in History does not take it back: Live's own undo does.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from zpkt.app import change
from zpkt.app.change import Batch, Step, StepFailed

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

EPS = 1e-6
PARK_GAP_BARS = 16  # clips wait this far past the song's last clip while they move


@dataclass(frozen=True)
class Clip:
    lane: str
    start: float  # beats
    end: float


# ---- reading the step ----------------------------------------------------------------------------------------------


def read_step(n: int, step: dict[str, Any]) -> Step | str:
    """{"clips": group, "lanes": [...], "to_bar": n | "after": lane, "shift": bool} as a Step, or what is wrong."""
    group = step.get("clips")
    if not isinstance(group, str) or not group.strip():
        return '"clips" is the group\'s name: the folder track whose lanes hold the clips'
    group = group.strip()
    lanes = step.get("lanes")
    if isinstance(lanes, str):
        lanes = [lanes]
    if not isinstance(lanes, list) or not lanes or not all(isinstance(x, str) and x.strip() for x in lanes):
        return f'clips "{group}" needs "lanes": the lanes to move, by name or the start of their names'
    lanes = [x.strip() for x in lanes]
    to_bar, after = step.get("to_bar"), step.get("after")
    if (to_bar is None) == (after is None):
        return f'clips "{group}" needs exactly one of "to_bar" (a bar, from 1) or "after" (a lane)'
    if to_bar is not None and (isinstance(to_bar, bool) or not isinstance(to_bar, int) or to_bar < 1):
        return f'clips "{group}": "to_bar" is a whole bar number, 1 or more'
    if after is not None and (not isinstance(after, str) or not after.strip()):
        return f'clips "{group}": "after" is a lane\'s name or the start of it'
    shift = step.get("shift", True)
    if not isinstance(shift, bool):
        return f'clips "{group}": "shift" is true or false'
    after = after.strip() if isinstance(after, str) else None
    where = f"to bar {to_bar}" if to_bar is not None else f'after "{after}"'
    words = f'move the {" + ".join(lanes)} clips in "{group}" {where}' + ("" if shift else " (no shift)")
    args = {"lanes": lanes, "to_bar": to_bar, "after": after, "shift": shift}
    return Step(n, "clips", group, words, args=args)


def card_line(s: Step) -> str:
    a = s.args
    where = f"to bar {a['to_bar']}" if a["to_bar"] is not None else f"after {a['after']}"
    rest = ", the other clips shift to make room" if a["shift"] else ""
    return f"Move the {' + '.join(a['lanes'])} clips in {s.track} {where}{rest}"


# ---- the plan --------------------------------------------------------------------------------------------------------


def matches(name: str, wanted: list[str]) -> bool:
    low = name.casefold()
    return any(low == w.casefold() or low.startswith(w.casefold()) for w in wanted)


def plan(
    clips: list[Clip], lanes: list[str], beats_per_bar: float, to_bar: int | None, after: str | None, shift: bool
) -> tuple[dict[Clip, float], float] | str:
    """{clip: its new start} for every clip that moves, and where the block starts; or why it cannot be done."""
    block = [c for c in clips if matches(c.lane, lanes)]
    if not block:
        return f"no clips on lanes named {' or '.join(lanes)}"
    others = [c for c in clips if c not in block]
    s0, e0 = min(c.start for c in block), max(c.end for c in block)
    length = e0 - s0
    now: dict[Clip, float] = {c: c.start for c in others}
    if shift:  # close the gap the block leaves
        for c in others:
            if c.start >= e0 - EPS:
                now[c] = c.start - length
    if after is not None:
        ref = [c for c in others if matches(c.lane, [after])]
        if not ref:
            return f'no clips on a lane named "{after}" other than the ones that move'
        at = max(now[c] + (c.end - c.start) for c in ref)
    else:
        at = (to_bar - 1) * beats_per_bar  # type: ignore[operator]
    if shift:
        for c in others:  # a clip the new place falls inside keeps playing whole: the block comes after it
            if now[c] < at - EPS < now[c] + (c.end - c.start) - 2 * EPS:
                at = now[c] + (c.end - c.start)
        for c in others:
            if now[c] >= at - EPS:
                now[c] += length
    new = {c: at + (c.start - s0) for c in block}
    moves = {c: t for c, t in {**now, **new}.items() if abs(t - c.start) > EPS}
    if any(t < -EPS for t in moves.values()):
        return "a clip would start before bar 1"
    return moves, at


def bar(beats: float, beats_per_bar: float) -> int | float:
    b = beats / beats_per_bar + 1
    return round(b) if abs(b - round(b)) < 1e-6 else round(b, 2)


# ---- Live --------------------------------------------------------------------------------------------------------------

READ = """_g = {group!r}
_lanes = [t for t in tracks if not t.is_foldable and t.is_grouped and t.group_track.name == _g]
result = {{"found": any(t.is_foldable and t.name == _g for t in tracks),
  "bar": song.signature_numerator * 4.0 / song.signature_denominator,
  "end": max([c.end_time for t in tracks if not t.is_foldable for c in t.arrangement_clips] or [0.0]),
  "lanes": [[t.name, [[c.start_time, c.end_time] for c in t.arrangement_clips]] for t in _lanes]}}"""

MOVE = """_g = {group!r}
_moves = {moves}
_by = {{t.name: t for t in tracks if not t.is_foldable and t.is_grouped and t.group_track.name == _g}}
def _at(t, s):
    for c in t.arrangement_clips:
        if abs(c.start_time - s) < 1e-4:
            return c
    raise RuntimeError("no clip at beat %g on %s any more" % (s, t.name))
_parked = []
_p = {park}
for _lane, _s, _e, _to in _moves:
    _t = _by[_lane]
    _t.duplicate_clip_to_arrangement(_at(_t, _s), _p)
    _parked.append((_t, _p, _to))
    _p += (int((_e - _s) / {bar}) + 2) * {bar}
for _lane, _s, _e, _to in _moves:
    _t = _by[_lane]
    _t.delete_clip(_at(_t, _s))
for _t, _pp, _to in sorted(_parked, key=lambda x: x[2]):
    _c = _at(_t, _pp)
    _t.duplicate_clip_to_arrangement(_c, _to)
    _t.delete_clip(_c)
result = len(_moves)"""


def run(desk: Desk, batch: Batch, s: Step) -> None:
    """The step's runner: read the lanes, plan, move. Nothing is written when the plan finds a problem."""
    a = s.args
    got = desk.conn.run(READ.format(group=s.track))
    if not got["found"]:
        raise StepFailed(f'the set has no group track named "{s.track}"')
    clips = [Clip(name, float(st), float(en)) for name, cs in got["lanes"] for st, en in cs]
    beats_per_bar = float(got["bar"])
    made = plan(clips, a["lanes"], beats_per_bar, a["to_bar"], a["after"], a["shift"])
    if isinstance(made, str):
        raise StepFailed(made)
    moves, at = made
    where = f"bar {bar(at, beats_per_bar)}"
    words = f"Moved the {' + '.join(a['lanes'])} clips in {s.track} to {where}"
    if moves:
        park = (int(got["end"] / beats_per_bar) + PARK_GAP_BARS) * beats_per_bar
        rows = [[c.lane, c.start, c.end, to] for c, to in moves.items()]
        program = MOVE.format(group=s.track, moves=json.dumps(rows), park=park, bar=beats_per_bar)
        desk.history.change_stays(batch.entry, {"op": "clips", "words": words})  # sent: it may have run
        res = desk.conn.execute(program)
        if res.status != "ok":
            raise StepFailed(f"Live reported an error, and some clips may have moved: {res.error or 'no message'}")
    batch.extra.setdefault("clips", []).append(
        {"step": s.n, "moved": len(moves), "block_at_bar": bar(at, beats_per_bar)}
    )


RUNNER: change.Runner = run
