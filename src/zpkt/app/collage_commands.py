"""Collage: sounds placed on lanes by role, the bed of a Short. The app's commands for the Song tab's Collage mode.

A collage lane is an audio track inside a group track whose name starts with "Collage" (zpkt.ableton_live.collage). The
sounds to place are the tray: `<step folder>/tray.json` (zpkt.app.projects.step_dir: the step's folder of the
set's project, else `<sets_dir>/collage/<song>`), `{"sounds": [{"id", "name", "role", "file",
"seconds"}]}` (other keys are let be; a file named without a folder is in the tray's folder). The page makes no sound:
every edit changes Live, Live plays, and Listen streams it.

    collage.read                               the lanes, their clips, tempo, beats_per_bar, bars, has_collage (read)
    collage.tray                               the tray's sounds (read)
    collage.peaks {file, n?}                   min/max pairs to draw a tray sound or a clip (read; no Live)
    collage.add {track, sound, at}             the tray's sound `sound` at beat `at` of lane `track`
    collage.move {track, start, to, to_track?} the clip that starts at `start` to beat `to` (on lane `to_track`)
    collage.delete {track, start}              the clip that starts at `start` goes
    collage.edit {track, start, in?, out?, fade_in?, fade_out?, reversed?, gain_db?}   slice, fade, reverse, gain
    collage.split {track, start, at}           the clip is two clips, cut at beat `at`
    collage.duplicate {track, start, to_track?}  a copy right after the clip (on lane `to_track`)
    collage.own_lane {track, start}            the clip goes to the first empty lane of its role
    collage.fx {track, move, amount, character?}  an effect on the lane: one stock device, one amount (0..100)

An edited clip plays a prepared file: the app cuts `source[in:out]` (seconds), reversed and faded as asked, into
`<sets_dir>/collage/<song>/clips/<sha1>.wav` with a sidecar that says how (zpkt.ableton_live.collage.prepare), and the clip
in Live is replaced by a clip of that whole file. Live has no clip fades the LOM can reach, and trimming a clip in
Live crashed it, so nothing is ever trimmed there. A clip's gain is Live's own clip gain. An effect is a move
(zpkt.app.collage_moves): a stock device on the lane's track, written as a batch like `live.change`'s and undone as
one.

A lane is its track's index among the set's tracks; a clip is its lane and its start in beats. The changing ones
are moves (zpkt.app.effects): the bus holds them to the page's set and to the lock, and refuses them from an agent.
An add or a move that would lie over another clip is 409 with "blocked", and nothing has changed: Live would cut
the clip that was there.

Undo: every change is one History row, an entry of kind "collage" (zpkt.app.history) that keeps a snapshot of the
lanes it touched from before and after (`lanes`: {"from", "to"}). Undo puts "from" back, redo "to"
(zpkt.ableton_live.collage.restore): prepared files stay on disk, so a clip that goes back to one finds it. Moves of one
clip by one hand within a few seconds are one row, and so are edits of one clip, and changes of one effect on one
lane (an entry of kind "change": its values and the device it added, as a batch's).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import time
from collections.abc import Iterator, Sequence
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from zpkt.ableton_live import chain
from zpkt.ableton_live import collage as live_collage
from zpkt.ableton_live.inlive.keys import device_key
from zpkt.ableton_live.transport import LiveError
from zpkt.app import change, collage_moves, deskstate, effects, projects
from zpkt.app.bus import BadRequest, Bus, Command, Refused, Reply
from zpkt.app.history import Entry, Part, same

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

IN_THE_WAY = 409
RUNS = ("move", "edit")  # the changes that join into one row when they follow one clip
AUDIO = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg")
MAX_TRAY = 400  # sounds the tray gives at most
UNREADABLE = 422
FAILED = 502  # Live did not do what the checks let through
SURE_PULSE = 0.1  # zpkt.audio's PULSE_MIN: under it a sound has no clear beat, and its tempo is a guess
SEEN_S = 60.0  # how long the lanes as last read may stand in for a read before an edit


@contextlib.contextmanager
def asking() -> Iterator[None]:
    """Around a zpkt.ableton_live.collage call: a value it refuses (no such lane or clip) is the caller's 400."""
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
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise BadRequest(f"the body needs {name!r}, a beat from 0")
    if value < 0:
        raise BadRequest(f"{name!r} is {value:g}: a beat from 0, the song's start")
    return float(value)


# How far past the song's end a clip may start: room to grow the song, never a clip a thousand bars out that nobody
# hears or sees (the monkey's run of 8 December 2026 put one at bar 1251 of a 194-bar song).
ROOM_BARS = 16
# A Moves piece lies far behind the song on purpose (static/shell/moves.js): from bar 101, or from the first of the next
# hundred past every clip. The page says so ("piece": true), and may then go to the end of that hundred.
PIECE_BARS = 100
MIN_BARS = 1
MAX_BARS = 512


def length_file(desk: Desk) -> Path:
    """Per-set target working length in bars (`length.json`), beside the tray."""
    return projects.step_dir(desk.settings.set_name) / "length.json"


def saved_bars(desk: Desk) -> int | None:
    """Target bar count chosen for this set, or None when following Live's own length."""
    try:
        raw = json.loads(length_file(desk).read_text())
    except (OSError, ValueError):
        return None
    bars = raw.get("bars") if isinstance(raw, dict) else None
    if isinstance(bars, bool) or not isinstance(bars, int) or not MIN_BARS <= bars <= MAX_BARS:
        return None
    return bars


def effective_bars(desk: Desk, song_beats: float, per: float, clip_ends: list[float]) -> tuple[int, int | None]:
    """(working bars to show and edit within, explicit saved target or None)."""
    live_bars = max(1, math.ceil(song_beats / per - 1e-6))
    target = saved_bars(desk)
    if target is None:
        return live_bars, None
    clip_bars = max([1, *(math.ceil(end / per - 1e-6) for end in clip_ends)])
    return max(clip_bars, target), target


def length(desk: Desk, cmd: Command) -> Reply:
    """Set or clear the working song duration in bars: {"bars": 1..512 | null}. Stored per set; Live stays as it is."""
    raw = cmd.args.get("bars") if isinstance(cmd.args, dict) else None
    path = length_file(desk)
    if raw is None:
        with contextlib.suppress(OSError):
            path.unlink()
        changed(desk)
        return 200, {"ok": True, "bars": None}
    if isinstance(raw, bool) or not isinstance(raw, int) or not MIN_BARS <= raw <= MAX_BARS:
        raise BadRequest(f"'bars' is a whole number of bars, {MIN_BARS} to {MAX_BARS}, or null")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"bars": raw}))
    tmp.replace(path)
    changed(desk)
    return 200, {"ok": True, "bars": raw}


def within_song(desk: Desk, at: float, piece: bool = False) -> None:
    """Refuse (400) a clip start more than ROOM_BARS past the song's end; a song Live gave no length for is not held.
    A clip of a Moves `piece` may lie in the hundred bars that Moves keeps for one."""
    facts = deskstate.song_facts(desk.snapshot())
    per = float(facts["beats_per_bar"] or 4.0)
    if facts["bars"] is None:
        return
    target = saved_bars(desk)
    base = max(facts["bars"], target) if target is not None else facts["bars"]
    last = base + ROOM_BARS
    if piece:
        last = (int(base) // PIECE_BARS + 2) * PIECE_BARS
    if at >= last * per:
        from zpkt.app import round_strip

        if round_strip.holds(desk.settings.set_name, at):  # a round's copies lie past the song's end on purpose
            return
        raise BadRequest(f"bar {int(at // per) + 1} is past the song's end (bar {base}): a clip starts by bar {last}")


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
    return projects.step_dir(desk.settings.set_name) / "tray.json"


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


def clips_dir(desk: Desk) -> Path:
    """Where the song's prepared files are kept: `<sets_dir>/collage/<song>/clips`."""
    return projects.step_dir(desk.settings.set_name) / "clips"


def look(desk: Desk) -> live_collage.Collage:
    """Read the lanes, their clips and their moves' devices from Live (one call), and keep what was read: the
    files `collage.peaks` may draw (every clip's file and the source it was cut from), and the lanes themselves,
    which stand in for a read before the next edit."""
    found = live_collage.read(desk.conn, collage_moves.spec())
    folder = clips_dir(desk)
    files = {c["file"] for lane in found["lanes"] for c in lane["clips"] if c["file"]}  # a MIDI clip plays none
    files |= {str(live_collage.edit_of(f, folder)["source"]) for f in files}
    with desk.lock:
        desk.collage_files = files
        desk.collage_seen = (time.monotonic(), found)
    return found


def seen(desk: Desk) -> live_collage.Collage:
    """The lanes as last read, when that was not long ago; else a read. An edit that finds its clip playing
    another file than this says reads again (zpkt.ableton_live.collage.Stale)."""
    with desk.lock:
        kept = desk.collage_seen
    if kept is not None and time.monotonic() - kept[0] < SEEN_S:
        return kept[1]
    return look(desk)


def clip_in(found: live_collage.Collage, track: int, start: float) -> live_collage.Clip | None:
    lane = next((x for x in found["lanes"] if x["index"] == track), None)
    return next((c for c in (lane or {"clips": []})["clips"] if abs(c["start"] - start) < live_collage.NEAR), None)


def lane_fx(lane: live_collage.Lane) -> dict[str, Any]:
    """A lane's moves as its devices say them: {move: {"amount", "character", "on"}}, only the moves it has."""
    out = {}
    for m in collage_moves.MOVES:
        got = collage_moves.state(m, lane["devices"].get(m["device"]))
        if got is not None:
            out[m["id"]] = got
    return out


def read(desk: Desk, cmd: Command) -> Reply:
    """Everything the Collage mode draws: {"has_collage", "tempo", "beats_per_bar", "bars" (the song's length in
    bars), "moves" (the effects table, as the page draws it), "lanes": [{"index", "name", "role", "color", "fx":
    {move: {"amount", "character", "on"}}, "clips": [{"id", "start", "end", "name", "file", "gain_db", "edit":
    {"source", "in", "out", "fade_in", "fade_out", "reversed", "source_seconds"}, ...}]}]}. One call to Live."""
    found = look(desk)
    per = found["beats_per_bar"] or 4.0
    clip_ends = [float(c["end"]) for lane in found["lanes"] for c in lane["clips"]]
    bars, target_bars = effective_bars(desk, float(found["song_beats"]), per, clip_ends)
    folder = clips_dir(desk)
    lanes = [
        {
            **{k: v for k, v in lane.items() if k not in ("devices", "clips")},
            "fx": lane_fx(lane),
            "clips": [{**c, "edit": live_collage.edit_of(c["file"], folder)} for c in lane["clips"]],
        }
        for lane in found["lanes"]
        if not lane.get("midi")  # the Collage mode places sounds: a MIDI lane is edited in the lane editor
    ]
    return 200, {
        "ok": True,
        **found,
        "lanes": lanes,
        "bars": bars,
        "target_bars": target_bars,
        "moves": collage_moves.public(),
    }


def tray(desk: Desk, cmd: Command) -> Reply:
    """The tray: {"sounds": [{"id", "name", "role", "file", "seconds"}], "file": where it is kept}. No Live."""
    return 200, {"ok": True, "sounds": tray_sounds(desk), "file": str(tray_file(desk))}


def peaks(desk: Desk, cmd: Command) -> Reply:
    """{"file", "n"?}: [min, max] pairs across the file ("peaks"), to draw it, and its length ("seconds"). Only a
    tray sound's file, a collage clip's file or the source an edited clip was cut from is read: any other path is
    refused (403). No Live, unless the file is not yet known: then the lanes are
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
    and after ({"from": [track, start], "to": [track, start]}): a move (or an edit) of it by the same hand soon after
    joins the row."""
    was, now = [dict(b) for b in before], [dict(a) for a in after]

    def grow(top: Entry) -> bool:
        """A move of the clip the row on top moved last joins it (an edit joins an edit). The row's words say where
        the clip is now, and its "from" lanes stay: they hold what was there before the first move of the run."""
        if what not in RUNS or clip is None or top["k"] != "collage" or top.get("what") != what:
            return False
        last = (top.get("clip") or {}).get("to")
        if last is None or last[0] != clip["from"][0] or abs(float(last[1]) - float(clip["from"][1])) >= 1e-6:
            return False
        lanes, names = top["lanes"], {lane["name"] for lane in was}
        known = {lane["name"] for lane in lanes["from"]}
        lanes["from"] = [*lanes["from"], *(lane for lane in was if lane["name"] not in known)]
        lanes["to"] = [*now, *(lane for lane in lanes["to"] if lane["name"] not in names)]
        top.update(count=int(top.get("count", 1)) + 1, words=words, clip={**top["clip"], "to": clip["to"]})
        return True

    entry: Entry = {"k": "collage", "what": what, "words": words, "count": 1, "lanes": {"from": was, "to": now}}
    if clip is not None:
        entry["clip"] = clip
    entry = desk.history.keep(cmd.who, entry, grow)
    desk.push(desk.history.view())
    return int(entry["id"])


def half_done(desk: Desk, cmd: Command, role: str, half: live_collage.HalfDone) -> Reply:
    """The answer when Live refused a change partway and the lane is not as it was: a row, so one undo puts it back."""
    changed(desk)
    entry = row(desk, cmd, "lane", f"{role} left half changed by Live", half.before, half.after)
    return 500, {"error": f"{half} Undo puts {role} back.", "entry": entry, "half": True}


def changed(desk: Desk) -> None:
    """A clip came, went or moved: what the app read of the song is stale, and the pages read it again."""
    with desk.lock:
        desk.collage_seen = None
    desk.forget_arrangement()
    desk.push({"t": "arr"})


def lanes_back(rows: Sequence[Entry]) -> dict[str, list[dict[str, Any]]] | None:
    """What takes the collage changes of `rows` (oldest first, all in effect) back as one act: each lane they touched
    as the oldest of them found it ("to"), and as the newest left it ("from"), for an undo of that."""
    to: dict[str, dict[str, Any]] = {}
    now: dict[str, dict[str, Any]] = {}
    for e in rows:
        lanes = e.get("lanes") or {}
        for lane in lanes.get("from") or []:
            to.setdefault(lane["name"], lane)
        for lane in lanes.get("to") or []:
            now[lane["name"]] = lane
    return deepcopy({"from": list(now.values()), "to": list(to.values())}) if to or now else None


def swap(desk: Desk, entry: Entry, forward: bool) -> list[str]:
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
    lost = [f"{name}: it would lie over another clip, so it was not put back" for name in did["lost"]]
    return [*(f"{name}: the lane is gone" for name in did["missing"]), *lost]


def fx_back(rows: Sequence[Entry]) -> list[Any] | None:
    """Which lane's effect is among `rows` (the "run" of the first). Its values and device go back by themselves."""
    return next((list(e["run"]) for e in rows if (e.get("run") or [""])[0] == "fx"), None)


def fx_put(desk: Desk, entry: Entry, forward: bool) -> list[str]:
    """A lane's effect went back or forward: the collage page reads its lanes again (`swap` says so by itself)."""
    if entry["run"][0] == "fx" and not entry.get("lanes"):
        changed(desk)
    return []


LANES = Part("lanes", lanes_back, swap)
FX = Part("run", fx_back, fx_put, follows=True)


# ---- moves ---------------------------------------------------------------------------------------------------------


def lane_name(snap: list[live_collage.LaneSnap], track: int) -> str:
    return next((s["name"] for s in snap if s["index"] == track), f"track {track}")


def add(desk: Desk, cmd: Command) -> Reply:
    """Put a tray sound on a lane: {"track", "sound" (a tray id), "at" (beat), "piece"? (true from the Moves page)}. The
    clip is the whole file, unwarped, named after the sound. 409 with "blocked" when it would lie over another clip;
    nothing has changed."""
    track, at = lane_arg(cmd.args), beat_arg(cmd.args, "at")
    within_song(desk, at, cmd.args.get("piece") is True)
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
    """Move a clip: {"track", "start", "to", "to_track"?, "piece"? (as in add)}. 409 with "blocked" when the new place
    has another clip; nothing has changed. The answer has the clip where it is now."""
    track, start, to = lane_arg(cmd.args), beat_arg(cmd.args, "start"), beat_arg(cmd.args, "to")
    dest = lane_arg(cmd.args, "to_track") if cmd.args.get("to_track") is not None else track
    within_song(desk, to, cmd.args.get("piece") is True)
    with asking():
        before = live_collage.snapshot(desk.conn, [track, dest])
        did = live_collage.move(desk.conn, track, start, to, dest)
    if "error" in did:
        refused = cast(live_collage.Blocked, did)
        return IN_THE_WAY, {"error": refused["error"], "blocked": refused["blocked"]}
    clip = did["clip"]
    after = live_collage.snapshot(desk.conn, [track, dest])
    if after == before:  # a move to where the clip already is: nothing to undo, no History row
        return 200, {"ok": True, "clip": clip, "entry": None}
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


# ---- the clip sheet: slice, fade, reverse, gain, split, copy --------------------------------------------------------


def blocked_reply(did: Any) -> Reply:
    refused = cast(live_collage.Blocked, did)
    return IN_THE_WAY, {"error": refused["error"], "blocked": refused["blocked"]}


def edit_args(args: Any) -> tuple[dict[str, Any], float | None]:
    """What a `collage.edit` asks: (the edit's values it names, the gain in dB or None)."""
    asked: dict[str, Any] = {}
    for key in ("in", "out", "fade_in", "fade_out"):
        v = args.get(key)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or v < 0:
            raise BadRequest(f"{key!r} is seconds from 0, not {v!r}")
        asked[key] = round(float(v), 6)
    if args.get("reversed") is not None:
        if not isinstance(args["reversed"], bool):
            raise BadRequest("'reversed' is true or false")
        asked["reversed"] = args["reversed"]
    gain = args.get("gain_db")
    if gain is not None:
        lo, hi = live_collage.GAIN_DB
        if (
            isinstance(gain, bool)
            or not isinstance(gain, int | float)
            or not math.isfinite(gain)
            or not lo <= gain <= hi
        ):
            raise BadRequest(f"'gain_db' is {lo:g} to +{hi:g} decibels, not {gain!r}")
        gain = float(gain)
    if not asked and gain is None:
        raise BadRequest("the body needs one of 'in', 'out', 'fade_in', 'fade_out', 'reversed' or 'gain_db'")
    return asked, gain


def cut(desk: Desk, edit: dict[str, Any]) -> str:
    """The file that plays `edit`: the source itself when the edit is the whole of it, else its prepared file."""
    if live_collage.is_whole(edit):
        return str(edit["source"])
    return str(
        live_collage.prepare(
            edit["source"],
            clips_dir(desk),
            edit["in"],
            edit["out"],
            edit["fade_in"],
            edit["fade_out"],
            edit["reversed"],
        )
    )


class Unreadable(Exception):
    """A clip's source file cannot be read (it is gone, or no sound file)."""


def source_edit(desk: Desk, clip: live_collage.Clip) -> dict[str, Any]:
    """How the clip is cut now; Unreadable when its source is not there to cut again."""
    old = live_collage.edit_of(clip["file"], clips_dir(desk))
    if not old["source_seconds"] or not Path(old["source"]).is_file():
        raise Unreadable(f"{clip['name'] or 'the clip'}: its sound file ({Path(old['source']).name}) is not there")
    return old


def with_clip(desk: Desk, cmd: Command, track: int, start: float, act: Any) -> Reply:
    """Run `act(found, clip)` on the clip at `start` of lane `track`, as the lanes were last read; when the clip is
    not there, or Live says it plays another file by now, the lanes are read once more and it is run again."""
    for fresh in (False, True):
        found = look(desk) if fresh else seen(desk)
        clip = clip_in(found, track, start)
        if clip is None:
            continue
        try:
            reply: Reply = act(found, clip)
            return reply
        except live_collage.Stale:
            continue
        except live_collage.HalfDone as half:
            return half_done(desk, cmd, live_collage.role_of(lane_name(half.after, track)), half)
        except ValueError as exc:  # zpkt.ableton_live.collage's: numbers that do not fit, a track that is no lane
            raise BadRequest(str(exc)) from None
        except Unreadable as exc:
            return UNREADABLE, {"error": str(exc)}
        except (OSError, RuntimeError) as exc:  # soundfile's, cutting a file
            if isinstance(exc, LiveError | BadRequest | Refused):
                raise
            return UNREADABLE, {"error": f"the sound file could not be cut: {exc}"}
    raise BadRequest(f"no clip starts at beat {start:g} on that lane")


def db_words(db: float) -> str:
    return f"{db:+.1f}".rstrip("0").rstrip(".") if abs(db) > 1e-9 else "0"


def edit_words(role: str, old: dict[str, Any], new: dict[str, Any], gain: float | None) -> str:
    """The History row of an edit: the first thing it changed."""
    if old["reversed"] != new["reversed"]:
        return f"Reversed {role} clip" if new["reversed"] else f"{role} clip plays forwards again"
    if abs(old["in"] - new["in"]) > 1e-6 or abs(old["out"] - new["out"]) > 1e-6:
        return f"Trimmed {role} clip"
    for key, word in (("fade_in", "in"), ("fade_out", "out")):
        if abs(old[key] - new[key]) > 1e-6:
            return f"Faded {word} {role} clip {new[key]:.2f} s" if new[key] else f"No fade {word} on {role} clip"
    return f"{role} clip to {db_words(gain or 0.0)} dB"


def edit(desk: Desk, cmd: Command) -> Reply:
    """Slice, fade, reverse or set the gain of a clip: {"track", "start", "in"?, "out"?, "fade_in"?, "fade_out"?,
    "reversed"? (seconds into the clip's source; what is left out stays as it is), "gain_db"?}. When the cut
    changes, the clip is replaced by a clip of the prepared file, in one call to Live; when "in" moves (the end,
    for a reversed clip), the clip starts as much later, so the sound stays where it was on the timeline. A longer
    clip that would lie over its neighbour is 409 with "blocked"; nothing has changed. Only "gain_db": only the
    gain is set."""
    track, start = lane_arg(cmd.args), beat_arg(cmd.args, "start")
    asked, gain = edit_args(cmd.args)

    def act(found: live_collage.Collage, clip: live_collage.Clip) -> Reply:
        old = source_edit(desk, clip)
        new = {**old, **asked}
        live_collage.check_edit(new)
        recut = any(
            old[k] != new[k] if k == "reversed" else abs(old[k] - new[k]) > 1e-6 for k in live_collage.EDIT_KEYS
        )
        if not recut and gain is None:
            return 200, {"ok": True, "clip": clip, "entry": None}
        did: Any
        if recut:
            per_s = beats_per_second(found, clip)
            later = (old["out"] - new["out"]) if new["reversed"] else (new["in"] - old["in"])
            to = start + later * per_s
            if to < -1e-6:
                raise BadRequest("the clip would start before the song does")
            length = (new["out"] - new["in"]) * per_s
            did = live_collage.swap(desk.conn, track, start, cut(desk, new), max(0.0, to), length, clip["file"], gain)
            if "error" in did:
                return blocked_reply(did)
        else:
            assert gain is not None
            did = live_collage.set_gain(desk.conn, track, start, gain, clip["file"])
        now = did["clip"]
        with desk.lock:
            desk.collage_files |= {now["file"], str(old["source"])}
        changed(desk)
        role = live_collage.role_of(lane_name(did["after"], track))
        words = edit_words(role, old, new, gain)
        place = {"from": [track, start], "to": [track, now["start"]]}
        entry = row(desk, cmd, "edit", words, did["before"], did["after"], place)
        return 200, {"ok": True, "clip": {**now, "edit": {**new}}, "entry": entry}

    return with_clip(desk, cmd, track, start, act)


# ---- warp and the metronome -----------------------------------------------------------------------------------------

_TEMPOS: dict[tuple[str, float], dict[str, float]] = {}  # (file, its mtime): what `sound_tempo` found


def beats_per_second(found: live_collage.Collage, clip: live_collage.Clip) -> float:
    """How many beats of the song one second of the clip's file takes: the song's tempo for an unwarped clip, the
    sound's own tempo for a warped one."""
    bpm = clip["bpm"] if clip["warping"] and clip["bpm"] else found["tempo"]
    return float(bpm) / 60.0


def sound_tempo(file: str) -> dict[str, float]:
    """An estimate of a sound file's own tempo: {"bpm", "pulse"} (zpkt.audio's tempo, and how sure it is of a
    pulse, 0 to 1). Kept per file. A voice or a pad has little pulse: the estimate is then a guess."""
    path = Path(file)
    key = (str(path), path.stat().st_mtime)
    if key not in _TEMPOS:
        import soundfile

        from zpkt.audio.meters import sections

        x, sr = soundfile.read(str(path), always_2d=True)
        found = sections.tempo_detail(x, sr)
        _TEMPOS[key] = {"bpm": float(found["bpm"]), "pulse": float(found["pulse"])}
    return _TEMPOS[key]


def near(bpm: float, tempo: float) -> float:
    """`bpm`, doubled or halved until it is the closest it gets to the song's tempo: an estimate cannot tell a
    tempo from its double, and the closest needs the least stretch."""
    while bpm < tempo / math.sqrt(2.0):
        bpm *= 2.0
    while bpm >= tempo * math.sqrt(2.0):
        bpm /= 2.0
    return bpm


def warp_args(args: Any) -> dict[str, Any]:
    asked: dict[str, Any] = {}
    on = args.get("on")
    if on is not None:
        if not isinstance(on, bool):
            raise BadRequest("'on' is true or false")
        asked["on"] = on
    bpm = args.get("bpm")
    if bpm is not None and bpm != "auto":
        lo, hi = live_collage.BPM
        if isinstance(bpm, bool) or not isinstance(bpm, int | float) or not math.isfinite(bpm) or not lo <= bpm <= hi:
            raise BadRequest(f"'bpm' is the sound's tempo, {lo:g} to {hi:g}, or \"auto\", not {bpm!r}")
    if bpm is not None:
        asked["bpm"] = bpm
    for key in ("beats", "times"):
        v = args.get(key)
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or v <= 0:
            raise BadRequest(f"{key!r} is a number above 0, not {v!r}")
        asked[key] = float(v)
    mode = args.get("mode")
    if mode is not None:
        if mode not in live_collage.WARP_MODES:
            raise BadRequest(f"'mode' is one of {', '.join(live_collage.WARP_MODES)}, not {mode!r}")
        asked["mode"] = mode
    if sum(k in asked for k in ("bpm", "beats", "times")) > 1:
        raise BadRequest("give one of 'bpm', 'beats' or 'times'")
    if asked.get("on") is False and len(asked) > 1:
        raise BadRequest("'on' false takes the warp off: nothing else goes with it")
    if not asked:
        raise BadRequest("the body needs one of 'on', 'bpm', 'beats', 'times' or 'mode'")
    return asked


def warp(desk: Desk, cmd: Command) -> Reply:
    """Warp a clip with Live's own warping, or take the warp off: {"track", "start", and one or more of
    "on" (false: unwarped, the file as it is; true alone: warped, playing as before),
    "bpm" (the sound's own tempo: the clip then plays in time with the song; "auto": estimated from the clip's
    source, at the octave closest to the song's tempo),
    "beats" (stretch the clip to that many beats long),
    "times" (the sound's tempo times this: 2 or 0.5 put right an estimate an octave off),
    "mode" (Live's warp mode: beats, tones, texture, repitch, complex, pro)}.
    The clip keeps its start; when it would grow over its neighbour the answer is 409 with "blocked" and nothing
    has changed. "auto" answers with what was found ("auto": {"bpm", "pulse", "sure"})."""
    track, start = lane_arg(cmd.args), beat_arg(cmd.args, "start")
    asked = warp_args(cmd.args)

    def act(found: live_collage.Collage, clip: live_collage.Clip) -> Reply:
        tempo, seconds = found["tempo"], clip["seconds"]
        if not seconds:
            return UNREADABLE, {"error": f"{clip['name'] or 'the clip'}: Live does not say how long its file is"}
        now = clip["bpm"] if clip["warping"] and clip["bpm"] else tempo
        bpm: float | None = None
        auto: dict[str, Any] | None = None
        if asked.get("bpm") == "auto":
            guess = sound_tempo(str(source_edit(desk, clip)["source"]))
            bpm = round(near(guess["bpm"], tempo), 2)
            auto = {"bpm": bpm, "pulse": round(guess["pulse"], 2), "sure": guess["pulse"] >= SURE_PULSE}
        elif "bpm" in asked:
            bpm = float(asked["bpm"])
        elif "beats" in asked:
            bpm = asked["beats"] * 60.0 / seconds
        elif "times" in asked:
            bpm = now * asked["times"]
        lo, hi = live_collage.BPM
        if bpm is not None and not lo <= bpm <= hi:
            raise BadRequest(f"that is a sound of {bpm:.1f} BPM; a warp takes {lo:g} to {hi:g}")
        did = live_collage.warp(
            desk.conn, track, start, on=asked.get("on"), bpm=bpm, mode=asked.get("mode"), expect=clip["file"]
        )
        if "error" in did:
            return blocked_reply(did)
        got = did["clip"]
        changed(desk)
        role = live_collage.role_of(lane_name(did["after"], track))
        if not got["warping"]:
            words = f"Unwarped {role} clip"
        elif bpm is None and "mode" in asked and clip["warping"]:
            words = f"Warp mode {asked['mode']} on {role} clip"
        elif bpm is None:
            words = f"Warped {role} clip"
        else:
            words = f"Warped {role} clip as {got['bpm'] or bpm:.1f} BPM"
        place = {"from": [track, start], "to": [track, got["start"]]}
        entry = row(desk, cmd, "warp", words, did["before"], did["after"], place)
        reply = {
            "ok": True,
            "clip": {**got, "edit": live_collage.edit_of(got["file"], clips_dir(desk))},
            "entry": entry,
        }
        return 200, {**reply, "auto": auto} if auto else reply

    return with_clip(desk, cmd, track, start, act)


def metronome(desk: Desk, cmd: Command) -> Reply:
    """Switch Live's metronome: {"on": true or false}. It is heard where Live is heard (Listen); a render has no
    metronome. No History row: it is no change to the song."""
    on = cmd.args.get("on")
    if not isinstance(on, bool):
        raise BadRequest("the body needs 'on', true or false")
    return 200, {"ok": True, "metronome": live_collage.metronome(desk.conn, on)}


def split(desk: Desk, cmd: Command) -> Reply:
    """Cut a clip in two: {"track", "start", "at" (a beat inside the clip)}. Each half plays a prepared file of its
    own; the cut gets no fade (the fade in stays on the left half, the fade out on the right). The answer has both
    ("clips"), and the right one as "clip"."""
    track, start, at = lane_arg(cmd.args), beat_arg(cmd.args, "start"), beat_arg(cmd.args, "at")

    def act(found: live_collage.Collage, clip: live_collage.Clip) -> Reply:
        old = source_edit(desk, clip)
        t = (at - start) / beats_per_second(found, clip)  # seconds into what the clip plays
        length = old["out"] - old["in"]
        least = live_collage.MIN_SECONDS
        if not least <= t <= length - least:
            raise BadRequest(f"'at' is a beat inside the clip, at least {least:g} s from each end")
        if old["reversed"]:  # it plays from "out" back to "in": the left half is the source's later part
            left, right = {**old, "in": old["out"] - t}, {**old, "out": old["out"] - t}
        else:
            left, right = {**old, "out": old["in"] + t}, {**old, "in": old["in"] + t}
        left.update(fade_in=min(old["fade_in"], t), fade_out=0.0)
        right.update(fade_in=0.0, fade_out=min(old["fade_out"], length - t))
        did = live_collage.split(desk.conn, track, start, at, cut(desk, left), cut(desk, right), clip["file"])
        with desk.lock:
            desk.collage_files |= {c["file"] for lane in did["after"] for c in lane["clips"]}
        changed(desk)
        role = live_collage.role_of(lane_name(did["after"], track))
        entry = row(desk, cmd, "split", f"Split {role} clip at {where(at, per_bar(desk))}", did["before"], did["after"])
        made = [c for c in did["after"][0]["clips"] if start - 1e-6 <= float(c["start"]) <= at + 1e-6]
        return 200, {"ok": True, "clip": did["clip"], "clips": made, "entry": entry}

    return with_clip(desk, cmd, track, start, act)


def duplicate(desk: Desk, cmd: Command) -> Reply:
    """A copy of a clip right after it: {"track", "start", "to_track"? (another lane; the same beat)}. 409 with
    "blocked" when a clip lies there; nothing has changed. The answer has the copy."""
    track, start = lane_arg(cmd.args), beat_arg(cmd.args, "start")
    dest = lane_arg(cmd.args, "to_track") if cmd.args.get("to_track") is not None else track
    with asking():
        did = live_collage.duplicate(desk.conn, track, start, dest)
    if "error" in did:
        return blocked_reply(did)
    done = did
    changed(desk)
    role = live_collage.role_of(lane_name(done["after"], track))
    onto = "" if dest == track else f" onto {lane_name(done['after'], dest)}"
    entry = row(desk, cmd, "duplicate", f"Duplicated {role} clip{onto}", done["before"], done["after"])
    return 200, {"ok": True, "clip": done["clip"], "entry": entry}


def own_lane(desk: Desk, cmd: Command) -> Reply:
    """Move a clip to the first empty lane of its role, at the same beat: {"track", "start"}. So an effect on that
    lane is the clip's own. 409 when the role has no empty lane; nothing has changed. A clip that is alone on its
    lane already stays ("alone": true)."""
    track, start = lane_arg(cmd.args), beat_arg(cmd.args, "start")
    found = look(desk)
    lane = next((x for x in found["lanes"] if x["index"] == track), None)
    clip = clip_in(found, track, start)
    if lane is None or clip is None:
        raise BadRequest(f"no clip starts at beat {start:g} on that lane")
    if len(lane["clips"]) == 1:
        return 200, {"ok": True, "clip": clip, "entry": None, "alone": True}
    free = next((x for x in found["lanes"] if x["role"] == lane["role"] and not x["clips"]), None)
    if free is None:
        return IN_THE_WAY, {"error": f"every {lane['role']} lane has clips: none is empty", "blocked": []}
    dest = free["index"]
    with asking():
        before = live_collage.snapshot(desk.conn, [track, dest])
        did = live_collage.move(desk.conn, track, start, start, dest)
    if "error" in did:
        return blocked_reply(did)
    now = did["clip"]
    after = live_collage.snapshot(desk.conn, [track, dest])
    changed(desk)
    words = f"Moved {lane['role']} clip to its own lane, {free['name']}"
    entry = row(desk, cmd, "move", words, before, after, {"from": [track, start], "to": [dest, now["start"]]})
    return 200, {"ok": True, "clip": now, "entry": entry, "lane": free["name"]}


# ---- effects: a move on a lane -------------------------------------------------------------------------------------


def fx(desk: Desk, cmd: Command) -> Reply:
    """Set a move on a lane: {"track", "move" (zpkt.app.collage_moves: reverb, delay, filter, eq, pump, drive,
    transients), "amount" (0 to 100), "character"? (one of the move's; left out: the one it has, else its first)}.
    The move's stock device is added to the lane's track when it is not there (in the moves' order, Reverb and
    Delay last), its parameters are written, and it is switched off at the move's off amount (0; 50 for a move
    that goes both ways) and on at any other. One History row (kind "change"), which undo takes back: the values,
    and the device if this added it. 422 with a sentence when Live's device lacks a parameter the table names."""
    track = lane_arg(cmd.args)
    move = collage_moves.BY_ID.get(str(cmd.args.get("move")))
    if move is None:
        raise BadRequest(f"'move' is one of {', '.join(collage_moves.BY_ID)}")
    amount = cmd.args.get("amount")
    if isinstance(amount, bool) or not isinstance(amount, int | float) or not 0 <= amount <= 100:
        raise BadRequest("'amount' is a number from 0 to 100")
    amount = float(amount)
    cid = cmd.args.get("character")
    if cid is not None and collage_moves.character(move, str(cid)) is None:
        have = ", ".join(c["id"] for c in move.get("characters") or []) or "none"
        raise BadRequest(f"{move['name']} has no character {cid!r}; it has: {have}")
    with asking():
        found = live_collage.fx_device(desk.conn, track, move["device"])
    lane = str(found["track"])
    if found["same_name"] > 1:
        raise BadRequest(
            f'{found["same_name"]} tracks are named "{lane}": rename one, so the effect lands on this lane'
        )
    device = found["device"]
    now = collage_moves.state(move, device)
    if cid is None and now is not None:
        cid = now["character"]
    char = collage_moves.character(move, None if cid is None else str(cid))
    off = abs(amount - collage_moves.off_at(move)) < 1e-9
    told = {"amount": amount, "character": char["id"] if char else None, "on": not off}
    if device is None and off:
        return 200, {"ok": True, "fx": told, "track": lane, "entry": None, "added": False}
    why = collage_moves.words(move, amount, char, lane)
    entry = desk.history.change_run(cmd.who, why, ["fx", lane, move["id"]])
    batch = change.Batch(entry)
    desk.monitor.leave_pin()  # a change made while the Pin is heard starts from Now
    failed: Reply | None = None
    try:
        if device is None:
            at = collage_moves.place(list(found["chain"]), move)
            step = change.Step(1, "add", lane, f'add "{move["device"]}" on "{lane}"', device=move["device"], at=at)
            with contextlib.suppress(change.StepFailed):  # it is on the lane, at another place than asked: let it be
                change.add_device(desk, batch, step)
            device = live_collage.fx_device(desk.conn, track, move["device"])["device"]
            if device is None:
                raise chain.ChainError(f"Live did not put {move['device']} on {lane}")
        params = device["params"]
        pairs: list[list[Any]] = [
            [device_key(lane, move["device"], name), raw, name]
            for name, raw in collage_moves.plan(move, amount, char, params)
            if not same(params[name]["value"], raw)
        ]
        if pairs:
            desk.history.expect_writes(pairs)
            if missing := desk.write_anywhere([p[:2] for p in pairs]):
                raise chain.ChainError(f"Live did not take {', '.join(missing)}")
            for key, raw, name in pairs:
                desk.history.change_value(entry, key, [params[name]["shown"], params[name]["value"]], raw)
    except collage_moves.Missing as exc:
        failed = UNREADABLE, {"error": str(exc)}
    except (chain.ChainError, LiveError) as exc:
        if isinstance(exc, LiveError) and exc.result is None:
            raise
        failed = FAILED, {"error": f"{move['name']} on {lane}: {str(exc)[:300]}"}
    kept = desk.history.change_done(entry, {})
    if batch.added:
        with desk.lock:
            desk.descriptions.clear()  # a chain changed: a kept range may belong to another device now
    with desk.lock:
        desk.collage_seen = None
    desk.history.flush_changes()
    desk.push(desk.history.view())
    desk.push_app(desk.monitor.message())
    if failed is not None:
        if batch.added:
            failed[1]["added"] = True  # the device is on the lane (undo takes it off); its values were not set
        return failed
    return 200, {"ok": True, "fx": told, "track": lane, "entry": kept and kept["id"], "added": bool(batch.added)}


# ---- the table -----------------------------------------------------------------------------------------------------

COMMANDS = {
    "collage.read": read,
    "collage.tray": tray,
    "collage.peaks": peaks,
    "collage.add": add,
    "collage.move": move,
    "collage.delete": delete,
    "collage.edit": edit,
    "collage.split": split,
    "collage.duplicate": duplicate,
    "collage.own_lane": own_lane,
    "collage.fx": fx,
    "collage.warp": warp,
    "collage.metronome": metronome,
    "collage.length": length,
}
NO_LIVE = ("collage.tray", "collage.length")  # read/write only files in the set's collage folder


def register(bus: Bus, desk: Desk) -> None:
    """Put the collage's commands on the bus."""
    for kind, handler in COMMANDS.items():

        def run(cmd: Command, handler: Any = handler) -> Reply:
            reply: Reply = handler(desk, cmd)
            return reply

        effects.register(bus, kind, run, touches_live=kind not in NO_LIVE)
