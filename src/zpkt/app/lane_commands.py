"""The lane editor (Anthony, 7 December 2026: "I need an audio lane editor ... accessed via the clip detail view"):
one collage lane's clips as regions the page may split, drag, fade and give a gain, overlapping ones crossfaded. A
MIDI lane's clips are regions too, with their notes: split, dragged, copied, never overlapping, no gain or fades.

    lane.read {track}                         the lane as regions (zpkt.ableton_live.lane), the sounds' outlines, a rev (read)
    lane.put {track, regions, rev, words?}    the lane holds exactly these regions (a move)
    lane.words {track, bar?}                  the lane's clips (or the one at `bar`) cut into words (a move an agent
                                              may make: zpkt.app.effects)

The page edits the regions in hand and sends the whole lane back: zpkt.ableton_live.lane.plan cuts and mixes the files
that play them (offline, as collage edits always have), and zpkt.ableton_live.collage.put_lane makes the lane hold exactly
those clips, in one call to Live. A region may only play a sound the lane already plays, and a page that edited an
older lane (its `rev` differs) is refused with 409, so it reads again. Regions at two tempos that overlap are 409
too: a crossfade of them would need a stretch outside Live.

`lane.words` (Anthony, 7 December 2026: "split the voice tracks in HW003 into individual words ... give it to ZPKT
as a tool"): speech to text and onset analysis find the words in each sound (zpkt.audio.words, kept per file in the
song's clips folder), and each region becomes its words and the sound between them, end to end, so the lane sounds
as it did. `track` is a lane's index or name. What was found goes into the audio log.

Undo: each put is one History row of kind "collage" (what "lane"), which keeps the lane from before and after, so
undo and redo are the collage's own. The page makes no sound: Live plays the lane and Listen streams it.
"""

from __future__ import annotations

import itertools
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.ableton_live import collage
from zpkt.ableton_live import collage as live_collage
from zpkt.ableton_live import lane as live_lane
from zpkt.app import clipview, collage_commands, effects
from zpkt.app.bus import BadRequest, Bus, Command, Reply
from zpkt.audio import words as audio_words

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

STALE = 409
log = logging.getLogger(__name__)


def _lane(desk: Desk, args: Any) -> tuple[live_collage.Collage, live_collage.Lane, list[dict[str, Any]]]:
    named = args.get("track") if isinstance(args, dict) else None
    track: int | str = named if isinstance(named, str) and named.strip() else collage_commands.lane_arg(args)
    found = collage_commands.look(desk)
    if isinstance(track, str):
        lane = next((x for x in found["lanes"] if x["name"].lower() == track.strip().lower()), None)
    else:
        lane = next((x for x in found["lanes"] if x["index"] == track), None)
    if lane is None:
        names = ", ".join(x["name"] for x in found["lanes"])
        if not names:
            raise BadRequest(f"{track!r} is not a collage lane: this set has no collage lanes")
        raise BadRequest(f"{track!r} is not a collage lane (the lanes: {names})")
    if lane.get("midi"):  # a MIDI lane: its clips are notes, each one region (zpkt.ableton_live.lane's MIDI part)
        return found, lane, live_lane.midi_regions_of(lane["clips"], found["tempo"])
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


def _also(asked: object, sources: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """`sources` and the files of `asked` ({new file: one of the lane's sounds}): each new file is another version
    of that sound (the take with a second voice taken out, say), so it has that sound's tempo, mode, colour and
    name, and its own length. BadRequest in words."""
    if asked is None:
        return sources
    import soundfile as sf

    if not isinstance(asked, dict) or len(asked) > 16:
        raise BadRequest("'also' is {file: one of the lane's sounds}, at most 16")
    out = dict(sources)
    for new, like in asked.items():
        if like not in sources:
            raise BadRequest(f"'also' names a sound the lane does not play: {Path(str(like)).name}")
        if not Path(new).is_file():
            raise BadRequest(f"no such file: {Path(new).name}")
        try:
            seconds = float(sf.info(new).duration)
        except (RuntimeError, OSError):
            raise BadRequest(f"{Path(new).name} could not be read") from None
        out.setdefault(new, {**sources[like], "seconds": seconds})
    return out


def markers(desk: Desk, cmd: Command) -> Reply:
    """{"track", "at" (the beat a clip of the lane starts on), "markers" ([[seconds into its file, beat into the
    clip], ...], the first for the file's start), "mode" (a warp mode by name, optional)}: the clip stays whole and
    is warped through these points (zpkt.ableton_live.collage.markers). {"clip", "markers"}."""
    _, lane, _ = _lane(desk, cmd.args)
    asked, at, mode = cmd.args.get("markers"), cmd.args.get("at"), cmd.args.get("mode")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        raise BadRequest("'at' is the beat the clip starts on")
    points = asked if isinstance(asked, list) else []
    ok = 2 <= len(points) <= 256 and all(
        isinstance(m, list) and len(m) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in m)
        for m in points
    )
    if not ok:
        raise BadRequest("'markers' is 2 to 256 of [seconds into the file, beat into the clip]")
    if any(b[0] <= a[0] or b[1] <= a[1] for a, b in itertools.pairwise(points)):
        raise BadRequest("the markers go forward in seconds and in beats")
    if mode is not None and mode not in live_collage.WARP_MODES:
        raise BadRequest(f"'mode' is one of {', '.join(live_collage.WARP_MODES)}")
    try:
        did = live_collage.markers(
            desk.conn, lane["index"], float(at), points, mode=None if mode is None else live_collage.WARP_MODES[mode]
        )
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    return 200, {"ok": True, "clip": did["clip"], "markers": did["markers"]}


def read(desk: Desk, cmd: Command) -> Reply:
    """{"track", "name", "role", "color", "tempo", "beats_per_bar", "song_beats", "rev", "regions": [...],
    "outlines": {source: {"rate", "seconds", "peaks"}}}. One call to Live."""
    found, lane, regions = _lane(desk, cmd.args)
    outlines = {}
    for source in {r["source"] for r in regions}:
        path = Path(source)
        if path.is_file():
            outlines[source] = clipview.outline(path)
    per = float(found["beats_per_bar"] or 4.0)
    clip_ends = [live_lane.end(r, found["tempo"]) for r in regions]
    bars, target_bars = collage_commands.effective_bars(desk, float(found["song_beats"]), per, clip_ends)
    return 200, {
        "ok": True,
        "track": lane["index"],
        "name": lane["name"],
        "role": lane["role"],
        "color": lane["color"],
        "tempo": found["tempo"],
        "beats_per_bar": found["beats_per_bar"],
        "song_beats": found["song_beats"],
        "bars": bars,
        "target_bars": target_bars,
        "midi": bool(lane.get("midi")),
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
        if not now:
            return f"Emptied the {role} lane"
        return f"Removed {name(was[went[0]])}" if len(went) == 1 else f"Removed {len(went)} clips from {role}"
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
    """{"track", "regions" (as lane.read gave them, changed), "rev" (lane.read's), "also" ({file: one of the lane's
    sounds}: other versions of its sounds that regions may play)}: the lane plays these regions.
    {"entry", "changed", "rev"}; 409 when the lane changed since the page read it, or regions at two tempos
    overlap."""
    found, lane, old = _lane(desk, cmd.args)
    if cmd.args.get("rev") != live_lane.rev(lane["clips"]):
        return STALE, {"error": "the lane changed in Live since it was drawn: drawn again", "stale": True}
    try:
        if lane.get("midi"):
            regions = live_lane.midi_check(cmd.args.get("regions"), live_lane.midi_sources(old), found["tempo"])
        else:
            regions = live_lane.check(
                cmd.args.get("regions"), _also(cmd.args.get("also"), _sources(old)), found["tempo"]
            )
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    was = {round(float(r["at"]), 6) for r in old}
    for r in regions:  # a clip moved (or new) past the song's end is refused; one already there may stay
        if round(float(r["at"]), 6) not in was:
            collage_commands.within_song(desk, float(r["at"]))
    return _apply(desk, cmd, found, lane, old, regions)


def _apply(
    desk: Desk,
    cmd: Command,
    found: live_collage.Collage,
    lane: live_collage.Lane,
    old: list[dict[str, Any]],
    regions: list[dict[str, Any]],
    said: str | None = None,
) -> Reply:
    """The lane holds `regions` (checked): one call to Live and one History row, unless nothing would change."""
    tempo, folder = found["tempo"], collage_commands.clips_dir(desk)
    try:
        if lane.get("midi"):
            pieces, before = live_lane.midi_plan(regions, tempo), live_lane.midi_plan(old, tempo)
        else:
            pieces = live_lane.plan(regions, tempo, folder)
            before = live_lane.plan(old, tempo, folder)
    except live_lane.Unmixable as exc:
        return STALE, {"error": str(exc)}
    if pieces == before:
        return 200, {"ok": True, "changed": False, "rev": live_lane.rev(lane["clips"])}
    half: live_collage.HalfDone | None = None
    with collage_commands.asking():
        try:
            did = live_collage.put_lane(desk.conn, lane["index"], pieces)
        except live_collage.HalfDone as exc:  # not a refusal of the caller's: kept apart from asking()'s 400
            half = exc
    if half is not None:
        # the lane is not as it was: a row, so one undo puts it back
        collage_commands.changed(desk)
        entry = collage_commands.row(
            desk, cmd, "lane", f"{lane['role']} left half changed by Live", half.before, half.after
        )
        return 500, {"error": f"{half} Undo puts {lane['role']} back.", "entry": entry, "half": True}
    with desk.lock:
        desk.collage_files |= {c["file"] for snap in did["after"] for c in snap["clips"] if c.get("file")}
    collage_commands.changed(desk)
    per = float(found["beats_per_bar"] or 4.0)
    said = said or words(lane["role"], old, regions, per)
    entry = collage_commands.row(desk, cmd, "lane", said, did["before"], did["after"])
    after = did["after"][0]["clips"] if did["after"] else []  # a snapshot's clips carry what rev reads
    return 200, {"ok": True, "changed": True, "entry": entry, "words": said, "rev": live_lane.rev(after)}


def _log_words(desk: Desk, heard: dict[str, Any]) -> None:
    """The audio log's reading of what was found in one sound (the rule: every measurement goes in)."""
    try:
        desk.audio_log.add_reading(
            set_name=desk.settings.set_name, what=Path(heard["file"]).name, source="words", detail="words",
            numbers={k: heard[k] for k in ("text", "seconds", "words")}, file=heard["file"],
        )  # fmt: skip
    except Exception as exc:  # the log is not worth an edit
        log.error("app: words were not written to the audio log (%s: %s)", type(exc).__name__, str(exc)[:200])


def split_words(desk: Desk, cmd: Command) -> Reply:
    """{"track" (index or name), "bar"? (only the region playing at that song bar)}: each region becomes its words
    and the sound between them. {"entry", "changed", "words": "bar 3.2 baby, ...", "text", "count", "pieces"}."""
    found, lane, old = _lane(desk, cmd.args)
    if lane.get("midi"):
        raise BadRequest(f"{lane['name']} is a MIDI lane: it plays notes, so it has no words to find")
    tempo = found["tempo"]
    per = float(found["beats_per_bar"] or 4.0)
    bar = cmd.args.get("bar")
    if bar is not None and (isinstance(bar, bool) or not isinstance(bar, int | float) or bar < 1):
        raise BadRequest("'bar' is a song bar, 1 or more")
    beat = None if bar is None else (float(bar) - 1) * per
    folder = collage_commands.clips_dir(desk)
    out: list[dict[str, Any]] = []
    said: list[str] = []
    texts: list[str] = []
    count = 0
    heard_of: dict[str, dict[str, Any]] = {}
    for r in old:
        rate = live_lane.rate(r, tempo)
        ends = live_lane.end(r, tempo)
        if r["reversed"] or (beat is not None and not (r["at"] - 1e-6 <= beat < ends)):
            out.append(r)
            continue
        source = str(r["source"])
        if source not in heard_of:
            try:
                heard_of[source] = audio_words.find(source, folder / "words")
            except audio_words.NoWords as exc:
                return 503, {"error": str(exc)}
            if heard_of[source].pop("fresh", False):
                _log_words(desk, heard_of[source])
        heard = heard_of[source]
        cut = audio_words.pieces(heard["words"], float(r["in"]), float(r["out"]), collage.MIN_SECONDS)
        named = [p for p in cut if p[2] != audio_words.BETWEEN]
        if len(cut) < 2 and not named:
            out.append(r)
            continue
        count += len(named)
        texts.append(" ".join(n for *_, n in named))
        for i, (a, b, name) in enumerate(cut):
            at = float(r["at"]) + (a - float(r["in"])) * rate
            fade_in = min(float(r["fade_in"]), b - a) if i == 0 else 0.0
            fade_out = min(float(r["fade_out"]), b - a - fade_in) if i == len(cut) - 1 else 0.0
            out.append({**r, "in": a, "out": b, "at": at, "name": name, "fade_in": fade_in, "fade_out": fade_out})
            if name != audio_words.BETWEEN:
                said.append(f"{collage_commands.where(at, per)} {name}")
    if not count:
        return 200, {"ok": True, "changed": False, "count": 0, "words": "", "text": "",
                     "note": "no words found in what plays there"}  # fmt: skip
    if len(out) > live_lane.MAX_REGIONS:
        return STALE, {"error": f"that is {len(out)} pieces, more than a lane holds ({live_lane.MAX_REGIONS}): "
                                "give a bar to split one clip at a time"}  # fmt: skip
    try:
        regions = live_lane.check([{k: v for k, v in r.items() if k != "id"} for r in out], _sources(old), tempo)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    code, reply = _apply(desk, cmd, found, lane, old, regions, f"Split {lane['name']} into {count} words")
    if code == 200:
        reply |= {"count": count, "pieces": len(regions), "text": " / ".join(texts), "words": ", ".join(said)}
    return code, reply


def register(bus: Bus, desk: Desk) -> None:
    effects.register(bus, "lane.read", lambda cmd: read(desk, cmd), touches_live=True)
    effects.register(bus, "lane.put", lambda cmd: put(desk, cmd), touches_live=True)
    effects.register(bus, "lane.markers", lambda cmd: markers(desk, cmd), touches_live=True)
    effects.register(bus, "lane.words", lambda cmd: split_words(desk, cmd), touches_live=True)
