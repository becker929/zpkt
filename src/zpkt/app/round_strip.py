"""A round in one pass: its versions side by side in the Arrangement, exported once and cut apart.

Every export costs Live about 13 s before it writes any audio (zpkt.ableton_live.render), and about 0.1 s per second of audio.
Nine versions taken one at a time (`round.take`) are nine exports; laid one after another past the song's last clip
(the strip) they are one.

    round.spread {n, tracks?}   the round's bars, as they are on the tracks that sound (or `tracks`), copied once per
                                version past the last clip: {"at": {A: beat, B: beat ...}}, where each version's copy
                                begins. The agent then changes each copy (Live)
    round.levels {n, what?}     how loud each copy is (LUFS), from one export of the strip: the mix, or one track or
                                group alone; set the clips' gains by it, once (Live)
    round.take_all {n}          one export of the strip per file (the mix, each focus track), cut into the versions;
                                the set and the step's files saved once, the strip's copies in it; then the strip is
                                cleared, and Live has the round's own bars as they were (Live)

What a version may differ in is its clips: their place, notes, sound, gain. A mute, a fader, a device or automation
is the whole track's, the same in every copy: versions that differ in one of those are taken with `round.take`.

`round.restore` of a version taken here opens the saved set, puts the version's copy on the round's own bars and
clears the strip (`promote`), so what is built next stands where the round's bars always were.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

from zpkt.app import rounds
from zpkt.app.bus import BadRequest, Command, Reply

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

GAP_BARS = 1  # of nothing between two copies: tails ring out in it
OVERHANG = 1.0  # beats: a clip may end this far past its bars without the copies growing by a bar
PER_CALL = 3  # copies laid in one call to Live, which must answer well within 12 s

# as JSON: the Remote Script turns numbers nested this deep into text
READ = """import json
result = json.dumps({"bar": song.signature_numerator * 4.0 / song.signature_denominator, "tempo": float(song.tempo),
  "end": max([c.end_time for t in song.tracks if not t.is_foldable for c in t.arrangement_clips] or [0.0]),
  "tracks": [[t.name, bool(t.mute), [[c.start_time, c.end_time] for c in t.arrangement_clips]]
             for t in song.tracks if not t.is_foldable]})"""

CLEAR = """for t in song.tracks:
    if not t.is_foldable:
        for c in list(t.arrangement_clips):
            if {first} - 1e-3 <= c.start_time < {last}: t.delete_clip(c)
result = True"""

COPY = """_by = {{t.name: t for t in song.tracks if not t.is_foldable}}
for _name, _starts in {rows}:
    _t = _by[_name]
    _src = [c for c in _t.arrangement_clips if any(abs(c.start_time - s) < 1e-4 for s in _starts)]
    for _to in {to}:
        for _c in _src:
            _t.duplicate_clip_to_arrangement(_c, _to + _c.start_time - {start})
result = True"""

PROMOTE = """for _t in song.tracks:
    if _t.is_foldable: continue
    _strip = [c for c in _t.arrangement_clips if {first} - 1e-3 <= c.start_time < {last}]
    if not _strip: continue
    for c in list(_t.arrangement_clips):
        if {start} - 1e-3 <= c.start_time < {start} + {length} - 1e-3: _t.delete_clip(c)
    for c in _strip:
        if {at} - 1e-3 <= c.start_time < {at} + {length} - 1e-3:
            _t.duplicate_clip_to_arrangement(c, {start} + c.start_time - {at})
    for c in list(_t.arrangement_clips):
        if {first} - 1e-3 <= c.start_time < {last}: _t.delete_clip(c)
result = True"""


class Strip(TypedDict):
    start: float  # beats: where what is copied begins, on the round's own bars
    length: float  # of one copy, without the gap
    at: dict[str, float]  # version: the beat its copy begins at
    first: float  # the strip, from its first copy to the end of the last one's gap
    last: float
    bar: float
    tempo: float


def plan(got: dict[str, Any], bars: list[int], keys: list[str], tracks: list[str] | None) -> tuple[Strip, list[Any]]:
    """Where the copies go, and [track, [clip starts]] of what is copied. A clip cannot be copied in part, so a copy
    holds every clip that touches the round's bars, whole."""
    bar = float(got["bar"])
    lo, hi = (bars[0] - 1) * bar, bars[1] * bar
    names = [name for name, _, _ in got["tracks"]]
    if tracks is not None and (lost := [t for t in tracks if t not in names]):
        raise BadRequest(f"no track named {', '.join(map(repr, lost))}")
    rows, spans = [], [(lo, hi)]
    for name, mute, clips in got["tracks"]:
        if (mute if tracks is None else name not in tracks) or names.count(name) > 1:
            continue
        mine = [(s, e) for s, e in clips if s < hi - 1e-3 and e > lo + 1e-3]
        if mine:
            rows.append([name, [s for s, _ in mine]])
            spans += mine
    if not rows:
        raise BadRequest(f"no track that sounds has a clip in bars {bars[0]} to {bars[1]}")
    start = math.floor(min(s for s, _ in spans) / bar + 1e-6) * bar
    length = math.ceil((max(e for _, e in spans) - start - OVERHANG) / bar - 1e-6) * bar
    step = length + GAP_BARS * bar
    first = (math.ceil(max(float(got["end"]), hi) / bar - 1e-6) + GAP_BARS) * bar
    at = {k: first + i * step for i, k in enumerate(keys)}
    return (
        {
            "start": start,
            "length": length,
            "at": at,
            "first": first,
            "last": first + len(keys) * step,
            "bar": bar,
            "tempo": float(got["tempo"]),
        },
        rows,
    )


def spread(desk: Desk, cmd: Command) -> Reply:
    s = desk.settings.set_name
    n = rounds.number_of(cmd.args)
    r = rounds.load(s, n)
    if "verdict" in r:
        raise BadRequest(f"round {n} is picked already; start a new round")
    tracks = cmd.args.get("tracks")
    if tracks is not None and not (isinstance(tracks, list) and tracks and all(isinstance(t, str) for t in tracks)):
        raise BadRequest("'tracks' is a list of track names; without it, the tracks that sound")
    if old := r.get("strip"):  # laid again: the copies of the last time go first
        desk.conn.run(CLEAR.format(first=old["first"], last=old["last"]))
    strip, rows = plan(json.loads(desk.conn.run(READ)), r["bars"], list(r["versions"]), tracks)
    r["strip"] = strip
    rounds.write_json(rounds.folder(s, n) / "round.json", r)
    to = list(strip["at"].values())
    for i in range(0, len(to), PER_CALL):
        desk.conn.run(COPY.format(rows=json.dumps(rows), to=to[i : i + PER_CALL], start=strip["start"]))
    desk.forget_arrangement()
    return 200, {"ok": True, "n": n, **strip, "tracks": [name for name, _ in rows]}


def cut(src: Path, into: dict[str, Path], strip: Strip, lo: float, hi: float) -> float:
    """The versions' bars out of one file of the whole strip, each as the phone plays it; their length in seconds."""
    import soundfile as sf

    data, rate = sf.read(str(src), always_2d=True)
    per_beat = 60.0 / strip["tempo"] * rate
    size = round((hi - lo) * per_beat)
    for key, dst in into.items():
        a = round((strip["at"][key] - strip["first"] + lo - strip["start"]) * per_beat)
        if a + size > len(data):
            raise BadRequest(f"the render ends before version {key} does")
        rounds.write_phone(data[a : a + size], rate, dst)
    return round(size / rate, 3)


def holds(set_name: str, at: float) -> bool:
    """Is this beat in the newest round's strip? The copies are there only between `spread` and `take_all`."""
    ns = rounds.numbers(set_name)
    strip = rounds.load(set_name, ns[-1]).get("strip") if ns else None
    return strip is not None and strip["first"] <= at < strip["last"]


def laid(r: dict[str, Any]) -> Strip:
    if "verdict" in r:
        raise BadRequest(f"round {r['n']} is picked already; start a new round")
    strip: Strip | None = r.get("strip")
    if strip is None or list(strip["at"]) != list(r["versions"]):
        raise BadRequest(
            f"round {r['n']} is not laid side by side: round.spread first (or round.take, one version at a time)"
        )
    return strip


def export(desk: Desk, cmd: Command, n: int, strip: Strip, what: str) -> Path:
    """The whole strip of the mix or of one track, in one file."""
    from zpkt.app import bounce_commands

    bar = strip["bar"]
    bars = [round(strip["first"] / bar) + 1, round(strip["last"] / bar)]
    args = {"what": what, "bars": bars, "name": f"round {n} all {what}", "fresh": True, "silent_ok": True}
    code, body = bounce_commands.bounce(desk, dataclasses.replace(cmd, kind="render.bounce", args=args))
    if code != 200:
        raise BadRequest(f"the render of {what} failed: {body.get('error')}")
    return Path(str(body["files"][0]["file"]))


def levels(desk: Desk, cmd: Command) -> Reply:
    import soundfile as sf

    from zpkt.audio.meters import loudness

    n = rounds.number_of(cmd.args)
    strip = laid(rounds.load(desk.settings.set_name, n))
    what = cmd.args.get("what", "mix")
    if not (isinstance(what, str) and what.strip()):
        raise BadRequest("'what' is \"mix\", or the name of one track or group")
    data, rate = sf.read(str(export(desk, cmd, n, strip, what)), always_2d=True)
    per_beat = 60.0 / strip["tempo"] * rate
    out = {}
    for key, at in strip["at"].items():
        a = round((at - strip["first"]) * per_beat)
        lufs = float(loudness.integrated(data[a : a + round(strip["length"] * per_beat)], rate))
        out[key] = round(lufs, 1) if math.isfinite(lufs) else None  # None: silent
    return 200, {"ok": True, "n": n, "what": what, "lufs": out}


def take_all(desk: Desk, cmd: Command) -> Reply:
    from zpkt.ableton_live import config
    from zpkt.app import collage_commands, songs

    s = desk.settings.set_name
    n = rounds.number_of(cmd.args)
    r = rounds.load(s, n)
    strip = laid(r)
    began = time.monotonic()
    bar = strip["bar"]
    lo, hi = (r["bars"][0] - 1) * bar, r["bars"][1] * bar
    outs = {k: rounds.folder(s, n) / k for k in r["versions"]}
    for out in outs.values():
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
    files: dict[str, dict[str, Any]] = {k: {} for k in outs}
    for what in ["mix", *r["focus"]]:
        src = export(desk, cmd, n, strip, what)
        name = "mix.wav" if what == "mix" else f"{re.sub(r'[^A-Za-z0-9._-]+', '-', what)}.wav"
        seconds = cut(src, {k: out / name for k, out in outs.items()}, strip, lo, hi)
        for k in outs:
            files[k][what] = {"file": name, "seconds": seconds, "source": str(src)}
    code, body = songs.song_save(desk, dataclasses.replace(cmd, kind="song.save", args={}))
    if code != 200:
        raise BadRequest(f"saving the set failed: {body.get('error')}")
    code, lanes = collage_commands.read(desk, dataclasses.replace(cmd, kind="collage.read", args={}))
    h = desk.history
    took = round(time.monotonic() - began, 1)
    for k, out in outs.items():
        shutil.copy2(config.rig().set_path(s), out / "set.als")
        kept = rounds.snapshot(s, out / "state")
        if code == 200:
            rounds.write_json(out / "state" / "lanes.json", lanes.get("lanes"))
            kept.append("lanes.json")
        take = {
            "key": k,
            "files": files[k],
            "set": s,
            "state": kept,
            "strip": {**strip, "mine": strip["at"][k]},
            "history_at": h.entries[h.pos - 1]["id"] if h.pos else None,
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "took_s": took,  # of all the versions together
        }
        rounds.write_json(out / "take.json", take)
    desk.conn.run(CLEAR.format(first=strip["first"], last=strip["last"]))
    desk.forget_arrangement()
    r.pop("strip")
    rounds.write_json(rounds.folder(s, n) / "round.json", r)
    return 200, {"ok": True, "n": n, "versions": list(outs), "took_s": took}


def promote(desk: Desk, take: dict[str, Any]) -> None:
    """After a version's set is open again: its copy onto the round's own bars, and the strip gone. A version taken
    on its own (`round.take`) has no strip, and nothing happens."""
    if strip := take.get("strip"):
        keys = ("start", "length", "first", "last")
        desk.conn.run(PROMOTE.format(at=strip["mine"], **{k: strip[k] for k in keys}))
