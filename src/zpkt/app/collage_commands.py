"""Collage: sounds placed on lanes by role, the bed of a Short. The app's commands for the Song tab's Collage mode.

A collage lane is an audio track inside a group track whose name starts with "Collage" (zpkt.live.collage). The
sounds to place are the tray: `<sets_dir>/collage/<song>/tray.json`, `{"sounds": [{"id", "name", "role", "file",
"seconds"}]}` (other keys are let be; a file named without a folder is in the tray's folder). The page makes no sound:
every edit changes Live, Live plays, and Listen streams it.

    collage.read                               the lanes, their clips, tempo, beats_per_bar, bars, has_collage (read)
    collage.tray                               the tray's sounds (read)
    collage.peaks {file, n?}                   min/max pairs to draw a tray sound or a clip (read; no Live)
    collage.add {track, sound, at}             the tray's sound `sound` at beat `at` of lane `track`
    collage.move {track, start, to, to_track?} the clip that starts at `start` to beat `to` (on lane `to_track`)
    collage.delete {track, start}              the clip that starts at `start` goes

A lane is its track's index among the set's tracks; a clip is its lane and its start in beats. The changing ones
are moves (zpkt.app.effects): the bus holds them to the page's set and to the lock, and refuses them from an agent.
An add or a move that would lie over another clip is 409 with "blocked", and nothing has changed: Live would cut
the clip that was there.

Undo: every change is one History row, an entry of kind "collage" (zpkt.app.history) that keeps a snapshot of the
lanes it touched from before and after (`lanes`: {"from", "to"}). Undo puts "from" back, redo "to"
(zpkt.live.collage.restore). Moves of one clip by one hand within a few seconds are one row.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from zpkt.app import deskstate, effects
from zpkt.app.bus import BadRequest, Bus, Command, Refused, Reply
from zpkt.live import collage as live_collage
from zpkt.live import config
from zpkt.live.transport import LiveError

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

IN_THE_WAY = 409
AUDIO = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg")
MAX_TRAY = 400  # sounds the tray gives at most


@contextlib.contextmanager
def asking() -> Iterator[None]:
    """Around a zpkt.live.collage call: a value it refuses (no such lane or clip) is the caller's 400."""
    try:
        yield
    except ValueError as exc:
        raise BadRequest(str(exc)) from None


# ---- the arguments -------------------------------------------------------------------------------------------------


def lane_arg(args: Any, name: str = "track") -> int:
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadRequest(f"the body needs {name!r}, a lane's track index")
    return value


def beat_arg(args: Any, name: str) -> float:
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < 0:
        raise BadRequest(f"the body needs {name!r}, a beat from 0")
    return float(value)


def per_bar(desk: Desk) -> float:
    return float(deskstate.song_facts(desk.snapshot())["beats_per_bar"] or 4.0)


def where(beat: float, per: float) -> str:
    """A beat as the History says it: "bar 9.2" (bar 9, beat 2), "bar 9.2.37" off the beat."""
    bar = int(beat // per + 1e-9)
    into = beat - bar * per + 1
    text = f"{into:.2f}".rstrip("0").rstrip(".")
    return f"bar {bar + 1}.{text}"


# ---- the tray ------------------------------------------------------------------------------------------------------


def tray_file(desk: Desk) -> Path:
    """The tray of the song the desk is on: `<sets_dir>/collage/<song>/tray.json`."""
    return config.rig().sets_dir / "collage" / desk.settings.set_name / "tray.json"


def seconds_of(path: Path) -> float | None:
    import soundfile as sf

    try:
        return float(sf.info(str(path)).duration)
    except Exception:
        return None


def tray_sounds(desk: Desk) -> list[dict[str, Any]]:
    """The tray's sounds, each with its file as an absolute path and its length in seconds. Missing file: none."""
    path = tray_file(desk)
    try:
        found = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise BadRequest(f"the tray ({path.name}) could not be read: {exc}") from None
    sounds = found.get("sounds") if isinstance(found, dict) else None
    out = []
    for s in sounds if isinstance(sounds, list) else []:
        if not isinstance(s, dict) or not s.get("file") or s.get("id") in (None, ""):
            continue
        file = Path(os.path.expanduser(str(s["file"])))
        file = file if file.is_absolute() else path.parent / file
        seconds = s.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int | float) or seconds <= 0:
            seconds = seconds_of(file)
        out.append(
            {
                "id": str(s["id"]),
                "name": str(s.get("name") or file.stem),
                "role": str(s.get("role") or ""),
                "file": str(file),
                "seconds": seconds,
            }
        )
        if len(out) >= MAX_TRAY:
            break
    return out


# ---- reads ---------------------------------------------------------------------------------------------------------


def look(desk: Desk) -> live_collage.Collage:
    found = live_collage.read(desk.conn)
    with desk.lock:
        desk.collage_files = {c["file"] for lane in found["lanes"] for c in lane["clips"]}
    return found


def read(desk: Desk, cmd: Command) -> Reply:
    """Everything the Collage mode draws: {"has_collage", "tempo", "beats_per_bar", "bars" (the song's length in
    bars), "lanes": [{"index", "name", "role", "color", "clips": [{"id", "start", "end", "name", "file", ...}]}]}.
    One call to Live."""
    found = look(desk)
    per = found["beats_per_bar"] or 4.0
    bars = max(1, math.ceil(found["song_beats"] / per - 1e-6))
    return 200, {"ok": True, **found, "bars": bars}


def tray(desk: Desk, cmd: Command) -> Reply:
    """The tray: {"sounds": [{"id", "name", "role", "file", "seconds"}], "file": where it is kept}. No Live."""
    return 200, {"ok": True, "sounds": tray_sounds(desk), "file": str(tray_file(desk))}


def peaks(desk: Desk, cmd: Command) -> Reply:
    """{"file", "n"?}: [min, max] pairs across the file ("peaks"), to draw it, and its length ("seconds"). Only a tray sound's file or a collage clip's
    file is read: any other path is refused (403). No Live, unless the file is not yet known: then the lanes are
    read once more."""
    file = cmd.args.get("file")
    if not isinstance(file, str) or not file:
        raise BadRequest("the body needs 'file', a tray sound's or a clip's file")
    n = cmd.args.get("n", live_collage.PEAKS)
    known = {s["file"] for s in tray_sounds(desk)}
    with desk.lock:
        known |= desk.collage_files
    if file not in known:
        look(desk)
        with desk.lock:
            known |= desk.collage_files
    if file not in known:
        raise Refused("only the tray's sounds and the collage's clips are drawn")
    path = Path(file)
    if path.suffix.lower() not in AUDIO or not path.is_file():
        return 404, {"error": f"{path.name} is not there"}
    try:
        got = live_collage.peaks(path, n)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    except RuntimeError as exc:  # soundfile's: not a file it can read
        return 422, {"error": f"{path.name} could not be read: {exc}"}
    return 200, {"ok": True, "file": file, "peaks": got, "seconds": seconds_of(path)}


# ---- History -------------------------------------------------------------------------------------------------------


def row(
    desk: Desk,
    cmd: Command,
    what: str,
    words: str,
    before: list[live_collage.LaneSnap],
    after: list[live_collage.LaneSnap],
    clip: dict[str, Any] | None = None,
) -> int:
    """Write the History row of a change Live has made; returns the entry's id. `clip` is the clip's place before
    and after ({"from": [track, start], "to": [track, start]}): a move of it by the same hand soon after joins the
    row."""
    entry = desk.history.collage_change(cmd.who, what, words, [dict(b) for b in before], [dict(a) for a in after], clip)
    desk.push(desk.history.view())
    return int(entry["id"])


def changed(desk: Desk) -> None:
    """A clip came, went or moved: what the app read of the song is stale, and the pages read it again."""
    desk.forget_arrangement()
    desk.push({"t": "arr"})


def swap(desk: Desk, entry: dict[str, Any], forward: bool) -> list[str]:
    """Undo (`forward` false) or redo a History entry's collage lanes: they hold what the entry keeps from before
    (`lanes.from`) or after (`lanes.to`). A lane that is gone is named in the answer. One call to Live."""
    lanes = entry.get("lanes") or {}
    snap = lanes.get("to" if forward else "from") or []
    try:
        did = live_collage.restore(desk.conn, snap)
    except LiveError as exc:
        if exc.result is None:
            raise
        return ["the collage: Live did not put it back"]
    changed(desk)
    return [f"{name}: the lane is gone" for name in did["missing"]]


# ---- moves ---------------------------------------------------------------------------------------------------------


def lane_name(snap: list[live_collage.LaneSnap], track: int) -> str:
    return next((s["name"] for s in snap if s["index"] == track), f"track {track}")


def add(desk: Desk, cmd: Command) -> Reply:
    """Put a tray sound on a lane: {"track", "sound" (a tray id), "at" (beat)}. The clip is the whole file, unwarped,
    named after the sound. 409 with "blocked" when it would lie over another clip; nothing has changed."""
    track, at = lane_arg(cmd.args), beat_arg(cmd.args, "at")
    sound_id = cmd.args.get("sound")
    sound = next((s for s in tray_sounds(desk) if s["id"] == str(sound_id)), None)
    if sound is None:
        raise BadRequest(f"the tray has no sound {sound_id!r}")
    if not sound["seconds"]:
        return 422, {"error": f"{sound['name']}: its file could not be read"}
    with asking():
        tempo = look(desk)["tempo"]
        before = live_collage.snapshot(desk.conn, [track])
        did = live_collage.add(desk.conn, track, sound["file"], at, sound["seconds"] * tempo / 60.0, sound["name"])
    if "error" in did:
        refused = cast(live_collage.Blocked, did)
        return IN_THE_WAY, {"error": refused["error"], "blocked": refused["blocked"]}
    clip = did["clip"]
    after = live_collage.snapshot(desk.conn, [track])
    with desk.lock:
        desk.collage_files.add(clip["file"])
    changed(desk)
    role = live_collage.role_of(lane_name(after, track))
    words = f"Placed {sound['name']} on {role} at {where(at, per_bar(desk))}"
    entry = row(desk, cmd, "add", words, before, after)
    return 200, {"ok": True, "clip": clip, "entry": entry}


def move(desk: Desk, cmd: Command) -> Reply:
    """Move a clip: {"track", "start", "to", "to_track"?}. 409 with "blocked" when the new place has another clip;
    nothing has changed. The answer has the clip where it is now."""
    track, start, to = lane_arg(cmd.args), beat_arg(cmd.args, "start"), beat_arg(cmd.args, "to")
    dest = lane_arg(cmd.args, "to_track") if cmd.args.get("to_track") is not None else track
    with asking():
        before = live_collage.snapshot(desk.conn, [track, dest])
        did = live_collage.move(desk.conn, track, start, to, dest)
    if "error" in did:
        refused = cast(live_collage.Blocked, did)
        return IN_THE_WAY, {"error": refused["error"], "blocked": refused["blocked"]}
    clip = did["clip"]
    after = live_collage.snapshot(desk.conn, [track, dest])
    changed(desk)
    role = live_collage.role_of(lane_name(after, dest))
    lane_words = "" if dest == track else f" on {lane_name(after, dest)}"
    words = f"Moved {role} clip to {where(clip['start'], per_bar(desk))}{lane_words}"
    entry = row(desk, cmd, "move", words, before, after, {"from": [track, start], "to": [dest, clip["start"]]})
    return 200, {"ok": True, "clip": clip, "entry": entry}


def delete(desk: Desk, cmd: Command) -> Reply:
    """Delete a clip: {"track", "start"}. The answer has the clip as it was."""
    track, start = lane_arg(cmd.args), beat_arg(cmd.args, "start")
    with asking():
        before = live_collage.snapshot(desk.conn, [track])
        gone = live_collage.delete(desk.conn, track, start)
    after = live_collage.snapshot(desk.conn, [track])
    changed(desk)
    words = f"Deleted {gone['name'] or 'a clip'} from {lane_name(before, track)} at {where(start, per_bar(desk))}"
    entry = row(desk, cmd, "delete", words, before, after)
    return 200, {"ok": True, "clip": gone, "entry": entry}


# ---- the table -----------------------------------------------------------------------------------------------------

COMMANDS = {
    "collage.read": read,
    "collage.tray": tray,
    "collage.peaks": peaks,
    "collage.add": add,
    "collage.move": move,
    "collage.delete": delete,
}
NO_LIVE = ("collage.tray",)  # reads only the tray's file


def register(bus: Bus, desk: Desk) -> None:
    """Put the collage's commands on the bus."""
    for kind, handler in COMMANDS.items():

        def run(cmd: Command, handler: Any = handler) -> Reply:
            reply: Reply = handler(desk, cmd)
            return reply

        effects.register(bus, kind, run, touches_live=kind not in NO_LIVE)
