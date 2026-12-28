"""Tidying a MIDI clip (Anthony, 7 December 2026: "Build some clean up tools"; the purpose: "clean up messy midi:
I can see that the timing is strange by inspecting the notation, talk to agent to update it").

    midi.look {track, bar?, ops?}        the clip on `track` that plays at `bar` (or the track's only clip): its
                                         notes as lines, the figure they repeat, and what is messy (zpkt.ableton_live.tidy).
                                         With `ops`, also what the moves would make of it and what is left: a
                                         preview, nothing changes (a read)
    midi.tidy {track, bar?, ops, why?}   run the moves on that clip's notes: one History row, which undo takes
                                         back exactly (a move)

`midi.tidy` is the fourth move an agent may make with no word of yours (zpkt.app.effects, AGENT_MAY), on the rule
of 26 November 2026, "act, then undo": it changes the notes of one clip and nothing else, and undo puts them back.
The clip must start and end on whole bars and play its notes once through (not a short loop drawn out), because
undo writes the notes back over exactly that span (zpkt.ableton_live.steps.restore, the step sequencer's own undo). The
row is of kind "steps" with what "tidy".
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from zpkt.ableton_live import steps as live_steps
from zpkt.ableton_live import tidy
from zpkt.ableton_live.inlive import with_source
from zpkt.app import effects, steps_commands
from zpkt.app.bus import BadRequest, Bus, Command, Reply

if TYPE_CHECKING:
    from zpkt.ableton_live.transport import McpTransport
    from zpkt.app.desk import Desk

EPS = 1e-6

READ = """import json
_a = json.loads(ARGS)
_t = find_track(song, _a["track"])
_bpb = bar_beats(song)
_out = {"midi": bool(_t.has_midi_input), "bpb": _bpb, "clips": []}
if _t.has_midi_input:
    _cs = list(_t.arrangement_clips)
    if _a["bar"] is not None:
        _at = (_a["bar"] - 1) * _bpb
        _cs = [c for c in _cs if c.start_time <= _at + 1e-6 < c.end_time]
    for _c in _cs:
        _d = {"name": _c.name, "start": float(_c.start_time), "end": float(_c.end_time), "straight": plays_straight(_c)}
        if len(_cs) == 1:
            _d["notes"] = notes_in(_c, _c.start_time, _c.end_time)
        _out["clips"].append(_d)
result = json.dumps(_out)"""


def clip(live: McpTransport, track: str, bar: int | None) -> dict[str, Any]:
    """The one clip asked for, with its notes (beats from its start) and the song's bar it starts on. BadRequest
    says what is in the way: no such track, not MIDI, no clip there, more than one."""
    with steps_commands.asking():
        got = json.loads(
            live.run(
                with_source(READ.replace("ARGS", repr(json.dumps({"track": track, "bar": bar}))), "tracks", "steps")
            )
        )
    if not got["midi"]:
        raise BadRequest(f"{track!r} is not a MIDI track")
    where = f" at bar {bar}" if bar else ""
    clips = got["clips"]
    if not clips:
        raise BadRequest(f"{track!r} has no clip{where}")
    bpb = float(got["bpb"])
    if len(clips) > 1:
        bars = ", ".join(str(round(float(c["start"]) / bpb) + 1) for c in clips[:12])
        raise BadRequest(f"{track!r} has {len(clips)} clips (at bars {bars}): say which with 'bar'")
    c = clips[0]
    start, end = float(c["start"]), float(c["end"])
    return {
        "track": track,
        "name": str(c["name"]),
        "start": start,
        "end": end,
        "length": end - start,
        "bpb": bpb,
        "bar1": int(start // bpb) + 1,
        "whole_bars": abs(start / bpb - round(start / bpb)) < EPS and abs(end / bpb - round(end / bpb)) < EPS,
        "straight": bool(c["straight"]),
        "notes": [[int(p), float(s), float(d), int(v)] for p, s, d, v in c["notes"]],
    }


def _where(args: Any) -> tuple[str, int | None]:
    track = steps_commands.the_track(args)
    bar = args.get("bar")
    if bar is not None:
        bar = steps_commands.whole(args, "bar")
    return track, bar


def _ops(args: Any) -> list[dict[str, Any]]:
    try:
        return tidy.check_ops(args.get("ops"))
    except ValueError as exc:
        raise BadRequest(str(exc)) from None


def _summary(c: dict[str, Any]) -> dict[str, Any]:
    a, z = c["bar1"], c["bar1"] + max(1, round(c["length"] / c["bpb"])) - 1
    return {"track": c["track"], "name": c["name"], "bars": [a, z], "beats": round(c["length"], 4)}


def look(live: McpTransport, cmd: Command) -> Reply:
    track, bar = _where(cmd.args)
    c = clip(live, track, bar)
    seen = tidy.look(c["notes"], c["length"], c["bpb"], c["bar1"])
    reply: dict[str, Any] = {"ok": True, "clip": _summary(c), **seen}
    if cmd.args.get("ops") is not None:
        after, said = tidy.apply(c["notes"], _ops(cmd.args), c["length"], c["bpb"], c["bar1"])
        left = tidy.look(after, c["length"], c["bpb"], c["bar1"])
        reply["preview"] = {"did": said, "findings": left["findings"], "lines": left["lines"]}
    return 200, reply


def tidy_clip(desk: Desk, cmd: Command) -> Reply:
    track, bar = _where(cmd.args)
    ops = _ops(cmd.args)
    c = clip(desk.conn, track, bar)
    if not c["whole_bars"]:
        return 409, {"error": "the clip does not start and end on whole bars, so undo could not put it back: move it"}
    if not c["straight"]:
        return 409, {"error": "the clip loops over less than its length: its notes repeat, so tidy the loop in Live"}
    after, said = tidy.apply(c["notes"], ops, c["length"], c["bpb"], c["bar1"])
    if sorted(map(tuple, after)) == sorted(tuple(n) for n in tidy.notes_of(c["notes"])):
        return 200, {"ok": True, "clip": _summary(c), "did": said, "changed": False}
    first, bars = c["bar1"], round(c["length"] / c["bpb"])
    with steps_commands.asking():
        did = steps_commands.plain(live_steps.restore(desk.conn, track, first, bars, after, None))
    if (refused := steps_commands.in_the_way(did)) is not None:
        return refused
    was = did["was"]
    why = str(cmd.args.get("why") or "")[:80] or "; ".join(said)[:80]
    steps_commands.edited(desk, (track, first, bars), "write", steps_commands.source_of(cmd.args), clips=False)
    desk.forget_arrangement()  # the timeline's clip contents are read again
    entry = steps_commands.row(
        desk,
        cmd,
        track,
        "tidy",
        (first, bars),
        [(first, bars, None if was is None else steps_commands.held(was["notes"], was["name"]))],
        more={"words": f"Tidied {c['name'] or 'the clip'} on {track}: {why}"},
    )
    left = tidy.look(after, c["length"], c["bpb"], c["bar1"])
    return 200, {
        "ok": True,
        "entry": entry,
        "clip": _summary(c),
        "did": said,
        "changed": True,
        "left": left["findings"],
        "undo": "History's undo puts the notes back",
    }


def register(bus: Bus, desk: Desk) -> None:
    effects.register(bus, "midi.look", lambda cmd: look(desk.conn, cmd), touches_live=True)
    effects.register(bus, "midi.tidy", lambda cmd: tidy_clip(desk, cmd), touches_live=True)
