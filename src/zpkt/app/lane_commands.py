"""The lane editor (Anthony, 7 December 2026: "I need an audio lane editor ... accessed via the clip detail view"):
one collage lane's clips as regions the page may split, drag, fade and give a gain, overlapping ones crossfaded.

    lane.read {track}                         the lane as regions (zpkt.live.lane), the sounds' outlines, a rev (read)
    lane.put {track, regions, rev, words?}    the lane holds exactly these regions (a move)

The page edits the regions in hand and sends the whole lane back: zpkt.live.lane.plan cuts and mixes the files
that play them (offline, as collage edits always have), and zpkt.live.collage.put_lane makes the lane hold exactly
those clips, in one call to Live. A region may only play a sound the lane already plays, and a page that edited an
older lane (its `rev` differs) is refused with 409, so it reads again. Regions at two tempos that overlap are 409
too: a crossfade of them would need a stretch outside Live.

Undo: each put is one History row of kind "collage" (what "lane"), which keeps the lane from before and after, so
undo and redo are the collage's own. The page makes no sound: Live plays the lane and Listen streams it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.app import clipview, collage_commands, effects
from zpkt.app.bus import BadRequest, Bus, Command, Reply
from zpkt.live import collage as live_collage
from zpkt.live import lane as live_lane

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

STALE = 409


def _lane(desk: Desk, args: Any) -> tuple[live_collage.Collage, live_collage.Lane, list[dict[str, Any]]]:
    track = collage_commands.lane_arg(args)
    found = collage_commands.look(desk)
    lane = next((x for x in found["lanes"] if x["index"] == track), None)
    if lane is None:
        raise BadRequest(f"track {track} is not a collage lane")
    try:
        regions = live_lane.regions_of(lane["clips"], found["tempo"], collage_commands.clips_dir(desk))
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    return found, lane, regions


def _sources(regions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What the lane's sounds are, by file, as `check` takes them."""
    out: dict[str, dict[str, Any]] = {}
    for r in regions:
        out.setdefault(
            r["source"],
            {k: r[k] for k in ("seconds", "bpm", "mode", "color", "muted", "name")},
        )
    return out


def read(desk: Desk, cmd: Command) -> Reply:
    """{"track", "name", "role", "color", "tempo", "beats_per_bar", "song_beats", "rev", "regions": [...],
    "outlines": {source: {"rate", "seconds", "peaks"}}}. One call to Live."""
    found, lane, regions = _lane(desk, cmd.args)
    outlines = {}
    for source in {r["source"] for r in regions}:
        path = Path(source)
        if path.is_file():
            outlines[source] = clipview.outline(path)
    return 200, {
        "ok": True,
        "track": lane["index"],
        "name": lane["name"],
        "role": lane["role"],
        "color": lane["color"],
        "tempo": found["tempo"],
        "beats_per_bar": found["beats_per_bar"],
        "song_beats": found["song_beats"],
        "rev": live_lane.rev(lane["clips"]),
        "regions": regions,
        "outlines": outlines,
    }


def _db(v: float) -> str:
    return f"{v:+.1f} dB".replace("+0.0", "0.0")


def words(role: str, old: list[dict[str, Any]], new: list[dict[str, Any]], per: float) -> str:
    """The History row's words: the first thing the put changed."""
    was, now = {r["id"]: r for r in old}, {r["id"]: r for r in new}
    came, went = [i for i in now if i not in was], [i for i in was if i not in now]

    def name(r: dict[str, Any]) -> str:
        return str(r.get("name") or role)

    if len(came) == 2 and len(went) == 1:
        cut = max(now[i]["at"] for i in came)
        return f"Split {name(was[went[0]])} at {collage_commands.where(cut, per)}"
    if went and not came:
        return f"Removed {name(was[went[0]])}"
    for i, r in now.items():
        o = was.get(i)
        if o is None:
            continue
        if abs(o["at"] - r["at"]) > 1e-6:
            return f"Moved {name(r)} to {collage_commands.where(r['at'], per)}"
        if abs(o["gain_db"] - r["gain_db"]) > 1e-6:
            return f"{name(r)} gain {_db(r['gain_db'])}"
        if abs(o["fade_in"] - r["fade_in"]) > 1e-6:
            return f"{name(r)} fade in {r['fade_in']:.2f} s"
        if abs(o["fade_out"] - r["fade_out"]) > 1e-6:
            return f"{name(r)} fade out {r['fade_out']:.2f} s"
    return f"Edited the {role} lane"


def put(desk: Desk, cmd: Command) -> Reply:
    """{"track", "regions" (as lane.read gave them, changed), "rev" (lane.read's)}: the lane plays these regions.
    {"entry", "changed", "rev"}; 409 when the lane changed since the page read it, or regions at two tempos
    overlap."""
    found, lane, old = _lane(desk, cmd.args)
    if cmd.args.get("rev") != live_lane.rev(lane["clips"]):
        return STALE, {"error": "the lane changed in Live since it was drawn: drawn again", "stale": True}
    tempo, folder = found["tempo"], collage_commands.clips_dir(desk)
    try:
        regions = live_lane.check(cmd.args.get("regions"), _sources(old), tempo)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    try:
        pieces = live_lane.plan(regions, tempo, folder)
        before = live_lane.plan(old, tempo, folder)
    except live_lane.Unmixable as exc:
        return STALE, {"error": str(exc)}
    if pieces == before:
        return 200, {"ok": True, "changed": False, "rev": live_lane.rev(lane["clips"])}
    with collage_commands.asking():
        did = live_collage.put_lane(desk.conn, lane["index"], pieces)
    with desk.lock:
        desk.collage_files |= {c["file"] for snap in did["after"] for c in snap["clips"]}
    collage_commands.changed(desk)
    per = float(found["beats_per_bar"] or 4.0)
    said = words(lane["role"], old, regions, per)
    entry = collage_commands.row(desk, cmd, "lane", said, did["before"], did["after"])
    after = did["after"][0]["clips"] if did["after"] else []  # a snapshot's clips carry what rev reads
    return 200, {"ok": True, "changed": True, "entry": entry, "words": said, "rev": live_lane.rev(after)}


def register(bus: Bus, desk: Desk) -> None:
    effects.register(bus, "lane.read", lambda cmd: read(desk, cmd), touches_live=True)
    effects.register(bus, "lane.put", lambda cmd: put(desk, cmd), touches_live=True)
