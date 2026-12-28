"""A collage's lanes and their audio clips: the part of zpkt.ableton_live.collage that runs inside Live.

zpkt.ableton_live.collage sends this file above one line that calls one function here, so each call to Live is one short
piece of work: read the lanes, add a clip, move one, delete one, swap a clip's file (an edit), split one, copy
one, set its gain in dB, snapshot lanes or put them back, and read a lane's effect devices. Times are beats
(quarter notes) on the Arrangement's timeline. Nothing here uses Session view.

A clip is never trimmed here by its loop_start and loop_end, and no track is ever made: Live 12 crashed shortly
after a probe that did both (3 December 2026). An edited clip plays a whole file of its own, which the app cut
(zpkt.ableton_live.collage.prepare), so an edit is: the clip goes, a clip of the new file comes. The one write to a loop
edge is `whole`: it puts a new clip's end back at the end of its file when Live pulled it in.

A collage lane is any plain audio or MIDI track: not a group, not a monitor track ("mon ...") and not one of the
set's special tracks (Click, Premaster, Master, Main, and the buses: "Kick bus" and the like). Collage is the default (Anthony, 10 December
2026); a group named "Collage" is no longer needed, though a set that has one still says so (has_collage). Nothing
here reads or writes any other track. A lane's tracks are named by index among the set's tracks.

Clips on one lane never overlap here: an add or a move that would lie over another clip is refused, and says which
clips are in the way, before anything changes. Live 12 itself silently cuts the clip that was there (trims it, or
splits it in two: measured 3 December 2026), so the check is what keeps a collage whole.

What is taken on trust about Live, and not yet seen on the real one, is marked GUESS.

Stdlib only, Python 3.11: this file also runs inside Live (zpkt.ableton_live.inlive), and imports no other inlive module.
"""

import itertools
import re
from typing import Any

EPS = 1e-6  # beats: two starts closer than this are the same clip
# beats: clips that share less than this are not in each other's way. Live's ends carry float noise (a 1.6 s file at
# 153 BPM ends at 8.500030698, not 8.5: measured on Live 12, 3 December 2026).
TOUCH = 1e-4
LOOP_EPS = 1e-4  # seconds: two loop edges closer than this are the same
GROUP_WORD = "collage"  # a group track whose name starts with this (any case) holds the collage's lanes
MONITOR_PREFIX = "mon "  # inlive.tracks has the name; this file goes to Live alone. The monitor tracks: never a lane
SPECIAL = ("click", "premaster", "master", "main")  # never a lane, by name (any case)
BUS_WORD = "bus"  # a track whose name ends in this word sums a group (HW002's "Kick bus"): never a lane
PROPS = ("name", "color", "muted", "gain")  # what a kept or made clip is given back as the snapshot has it
GAIN_STEPS = 14  # halvings of clip.gain that find a gain under 0 dB: to a hundredth of a dB
BPM_EPS = 1e-4  # two tempos closer than this are the same


def bar_beats(song) -> float:  # song: Live's Song
    """One bar in beats, by the song's signature: 4.0 in 4/4. GUESS: one signature for the whole song."""
    return 4.0 * song.signature_numerator / song.signature_denominator


def is_collage_group(track) -> bool:
    return bool(track.is_foldable) and str(track.name).strip().lower().startswith(GROUP_WORD)


def is_lane(track) -> bool:
    """A plain audio or MIDI track that is not a monitor or a special track: in a Collage group or not."""
    name = str(track.name)
    return (
        not track.is_foldable
        and (bool(track.has_audio_input) or bool(track.has_midi_input))
        and not name.startswith(MONITOR_PREFIX)
        and name.strip().lower() not in SPECIAL
        and not re.search(rf"\b{BUS_WORD}$", name.strip().lower())
    )


def role_of(name: str) -> str:
    """A lane's role: its name without a trailing number ("Synths 2" is "Synths")."""
    return re.sub(r"\s*\d+\s*$", "", str(name)).strip() or str(name).strip()


def colour(value) -> str:
    return "#%06x" % (value & 0xFFFFFF) if isinstance(value, int) and value else ""


def clip_info(clip) -> dict[str, Any]:
    """Everything the page draws of a clip, and everything a restore needs to make it again."""
    return {
        "start": float(clip.start_time),
        "end": float(clip.end_time),
        "name": str(clip.name),
        "file": str(clip.file_path),
        "start_marker": float(clip.start_marker),
        "end_marker": float(clip.end_marker),
        # Live 12, measured: an unwarped clip's loop_start and loop_end are seconds into the file and say which part
        # plays; its start_marker is ignored when set
        "loop_start": float(clip.loop_start),
        "loop_end": float(clip.loop_end),
        "gain": float(clip.gain),
        "gain_db": shown_db(clip),
        "warping": bool(clip.warping),
        "bpm": clip_bpm(clip),
        "warp_mode": int(clip.warp_mode),
        "seconds": file_seconds(clip),
        "color": int(clip.color or 0),
        "muted": bool(clip.muted),
    }


def file_seconds(clip) -> float | None:
    """How long the clip's whole file is, in seconds; None when Live does not say."""
    frames, rate = getattr(clip, "sample_length", None), getattr(clip, "sample_rate", None)
    return float(frames) / float(rate) if frames and rate else None


def end_markers(clip) -> Any:
    """(the first warp marker, the marker at the end of the file or None, the marker after the first). Live 12,
    measured (3 December 2026): a new clip has three markers, at the file's start, at its end, and a "shadow" one a
    32nd of a beat after the end that moves with it and cannot be moved itself. A clip that was unwarped for a
    while has two: the start and a shadow a 32nd of a beat after it, which says its tempo."""
    markers = list(clip.warp_markers)
    if len(markers) < 2:
        return None
    seconds = file_seconds(clip)
    last = None
    if seconds is not None:
        last = next((m for m in markers[1:] if abs(float(m.sample_time) - seconds) < 1e-3), None)
    return markers[0], last, markers[1]


def clip_bpm(clip) -> float | None:
    """The tempo a warped clip takes its sound to have: the beats between its first warp marker and the one at the
    end of its file over the seconds between them (the next marker, when the end has none). The clip plays its
    file that much faster or slower than the song's tempo. None for an unwarped clip."""
    if not clip.warping:
        return None
    ends = end_markers(clip)
    if ends is None:
        return None
    first, last, second = ends
    other = last if last is not None else second
    seconds = float(other.sample_time) - float(first.sample_time)
    return (float(other.beat_time) - float(first.beat_time)) * 60.0 / seconds if seconds > 0 else None


def put_warp(clip, bpm: float, mode=None) -> None:
    """Warp the clip so its whole file plays as a sound of `bpm` beats a minute: the marker at the end of the file
    goes to file seconds * bpm / 60 beats, and the clip is that long. Live 12, measured (3 December 2026):
    move_warp_marker(beat, by) moves it, and add_warp_marker makes it when the clip has none there; a new warped
    clip loops, and while it loops its place in the arrangement keeps its old length, so the loop is switched off;
    then loop_end and end_marker, in beats, are the clip's end.
    `mode` is Live's warp_mode (0 beats, 1 tones, 2 texture, 3 re-pitch, 4 complex, 6 complex pro).

    The clip must be warped already. Warping is never switched on here: Live 12 (measured, 3 December 2026) then
    may ask "Would you like to keep the current timing of the clip(s)?" and waits for an answer at its screen,
    with everything else stopped. A clip to be warped is made anew instead (a new clip comes warped): `warped`."""
    if not clip.warping:
        raise RuntimeError("put_warp: the clip is unwarped; make it anew (warped) instead of switching warping on")
    if clip.looping:
        clip.looping = False
    ends, seconds = end_markers(clip), file_seconds(clip)
    if ends is None or seconds is None:
        return
    first, last, _ = ends
    beats = float(first.beat_time) + (seconds - float(first.sample_time)) * float(bpm) / 60.0
    if last is None:
        # Live's own module, which only Live (and the fake Live) has: asked for by name here, when it is needed,
        # so that this file still loads anywhere with the standard library alone
        live = __import__("Live")
        clip.add_warp_marker(live.Clip.WarpMarker(seconds, beats))
    elif abs(beats - float(last.beat_time)) > 1e-9:
        clip.move_warp_marker(float(last.beat_time), beats - float(last.beat_time))
    if float(clip.loop_start) != 0.0:
        clip.loop_start = 0.0
    if beats >= float(clip.end_marker):
        clip.end_marker = beats
        clip.loop_end = beats
    else:
        clip.loop_end = beats
        clip.end_marker = beats
    if mode is not None and int(clip.warp_mode) != int(mode):
        clip.warp_mode = int(mode)


def unwarp(clip) -> None:
    """The clip plays its file as it is again, whole."""
    if clip.warping:
        clip.warping = False
    whole(clip)


def warped(track, clip, bpm: float, mode=None) -> Any:
    """The clip, warped as a sound of `bpm`: itself when it is warped already; an unwarped clip goes and a new clip
    of its file comes in its place (a new clip comes warped, and no question is asked), with its name, colour,
    mute and gain."""
    if clip.warping:
        put_warp(clip, bpm, mode)
        return clip
    info = clip_info(clip)
    track.delete_clip(clip)
    return fresh_clip(
        track, str(info["file"]), float(info["start"]), {**info, "warping": True, "bpm": bpm, "warp_mode": mode}
    )


def warp_as(track, clip, info) -> Any:
    """Give a clip the warp `info` (clip_info) has: warped at its tempo and mode, or unwarped; the clip that has
    it comes back (`warped` may have made it anew). Nothing is written when the clip is already so. A snapshot
    from before warps were kept (no "bpm") changes nothing."""
    if "bpm" not in info:
        return clip
    if info.get("warping") and info.get("bpm"):
        now = clip_bpm(clip)
        same = now is not None and abs(now - float(info["bpm"])) < BPM_EPS
        if not same or int(clip.warp_mode) != int(info.get("warp_mode", clip.warp_mode)):
            return warped(track, clip, float(info["bpm"]), info.get("warp_mode"))
    elif not info.get("warping") and clip.warping:
        unwarp(clip)
    return clip


def shown_db(clip) -> float | None:
    """The clip's gain in dB as Live shows it (gain_display_string: "-6.20 dB"); None for "-inf dB" and for a text
    that is no number."""
    text = str(clip.gain_display_string).strip().lower().replace("db", "").strip()
    try:
        value = float(text)
    except ValueError:
        return None
    return None if value != value or value in (float("inf"), float("-inf")) else value


def put_gain_db(clip, db: float) -> None:
    """Set the clip's gain to `db` decibels. Live 12 (measured, 3 December 2026): clip.gain 0.4 shows 0 dB; above
    it the scale is linear (+0.1 is +4 dB, 1.0 is +24 dB); below it is a curve (0.3 shows -6.2 dB, 0.1 -30.6 dB,
    0 -inf), so a value under 0 dB is found by halving on clip.gain and reading what Live shows."""
    if db >= 0.0:
        clip.gain = min(1.0, 0.4 + db / 40.0)
        return
    low, high = 0.0, 0.4
    for _ in range(GAIN_STEPS):
        mid = (low + high) / 2.0
        clip.gain = mid
        got = shown_db(clip)
        if got is None or got < db:
            low = mid
        else:
            high = mid
    clip.gain = high


def audio_clips(track) -> list[Any]:
    return [c for c in track.arrangement_clips if c.is_audio_clip]


# ---- MIDI lanes (Anthony, 10 December 2026: "MIDI also needs to be default collage") ------------------------------
# A MIDI lane's clips are read as the notes they play, from the clip's start to its end (a looped clip's loop played
# out), and written by making each clip again with create_midi_clip and those notes: no loop or marker is ever set.


def is_midi(track) -> bool:
    return bool(getattr(track, "has_midi_input", False))


def midi_clips(track) -> list[Any]:
    return [c for c in track.arrangement_clips if c.is_midi_clip]


def lane_clips(track) -> list[dict[str, Any]]:
    """A lane's clips as a snapshot and the page have them: MIDI clips with their notes, audio clips with their file."""
    if is_midi(track):
        return [midi_info(c) for c in midi_clips(track)]
    return [clip_info(c) for c in audio_clips(track)]


def _note(n, at: float, room: float) -> list[Any]:
    return [int(n.pitch), round(at, 6), round(min(float(n.duration), room), 6), round(float(n.velocity)),
            bool(getattr(n, "mute", False))]  # fmt: skip


def played_notes(clip) -> list[list[Any]]:
    """The notes `clip` plays, as [pitch, beat into the clip as it plays, duration, velocity, mute], in order. Each
    note is cut where the clip (or its loop pass) ends."""
    length = float(clip.end_time) - float(clip.start_time)
    start = float(clip.start_marker)
    if getattr(clip, "looping", False):
        lo, hi = float(clip.loop_start), float(clip.loop_end)
        spans, u, a = [], 0.0, start
        while u < length - EPS and hi - lo > EPS:
            b = hi if a < hi - EPS else a + (hi - lo)
            spans.append((a, b, u))
            u += b - a
            a = lo
    else:
        spans = [(start, start + length, 0.0)]
    out = []
    for a, b, u in spans:
        for n in clip.get_notes_extended(0, 128, a, b - a):
            at = u + float(n.start_time) - a
            if at < length - EPS:
                out.append(_note(n, at, min(b - float(n.start_time), length - at)))
    return sorted(out, key=lambda n: (n[1], n[0]))


def midi_info(clip) -> dict[str, Any]:
    """A MIDI clip as the page draws it and a restore makes it again. "file" is empty: a MIDI clip plays no file."""
    return {
        "start": float(clip.start_time),
        "end": float(clip.end_time),
        "name": str(clip.name),
        "file": "",
        "midi": True,
        "notes": played_notes(clip),
        "color": int(clip.color or 0),
        "muted": bool(clip.muted),
    }


def _same_midi(c, want) -> bool:
    return (
        abs(float(c.start_time) - float(want["start"])) < EPS
        and abs(float(c.end_time) - float(want["end"])) < TOUCH
        and played_notes(c) == [list(n) for n in want["notes"]]
    )


def midi_write(track, wanted) -> None:
    """Make MIDI lane `track` hold exactly `wanted` ({"start", "end", "notes", "name", "color", "muted"}, none over
    another): a clip that already plays a wanted one stays and takes its name, colour and mute; every other clip
    goes, then the missing ones are made, so a new clip never lies over another one and cuts nothing."""
    wanted = sorted(wanted, key=lambda w: float(w["start"]))
    for a, b in itertools.pairwise(wanted):
        if float(b["start"]) < float(a["end"]) - TOUCH:
            raise InTheWay([{"start": float(b["start"]), "end": float(b["end"]), "name": str(b.get("name") or "")}])
    kept: list[Any] = []
    going: list[float] = []
    for c in midi_clips(track):
        match = next((w for w in wanted if not any(w is k for k in kept) and _same_midi(c, w)), None)
        if match is None:
            going.append(float(c.start_time))
        else:
            kept.append(match)
    for at in going:
        c = next((c for c in midi_clips(track) if abs(float(c.start_time) - at) < EPS), None)
        if c is not None:
            track.delete_clip(c)
    for w in wanted:
        if any(w is k for k in kept):
            c = next(c for c in midi_clips(track) if abs(float(c.start_time) - float(w["start"])) < EPS)
        else:
            c = track.create_midi_clip(float(w["start"]), float(w["end"]) - float(w["start"]))
            shift = float(c.start_marker)  # a note's time is the clip's own (inlive.steps.add_notes)
            notes = [
                Live.Clip.MidiNoteSpecification(  # type: ignore[name-defined]  # noqa: F821 (Live is in the scope the Remote Script runs code in)
                    pitch=int(n[0]),
                    start_time=float(n[1]) + shift,
                    duration=float(n[2]),
                    velocity=float(n[3]),
                    mute=bool(n[4]) if len(n) > 4 else False,
                )
                for n in w["notes"]
            ]
            if notes:
                c.add_new_notes(tuple(notes))
        put_props(c, {"name": w.get("name"), "color": w.get("color"), "muted": w.get("muted")})


def param_info(p) -> dict[str, Any]:
    """A device parameter as the app's moves read it: its raw value and range, what it shows, and a list's items."""
    return {
        "value": float(p.value),
        "min": float(p.min),
        "max": float(p.max),
        "shown": str(p.str_for_value(p.value)),
        "items": [str(i) for i in p.value_items] if p.is_quantized else [],
    }


def device_look(device, names=None) -> dict[str, Any]:
    """A device's switch and its parameters by name (only `names`, when given)."""
    params = list(device.parameters)
    on = next((p for p in params if str(p.name) == "Device On"), None)
    return {
        "on": bool(on.value) if on is not None else True,
        "params": {str(p.name): param_info(p) for p in params if names is None or str(p.name) in names},
    }


def lane_fx(track, fx) -> dict[str, Any]:
    """The lane's effect devices that `fx` names ({device name: [parameter names]}): the first device of each
    name on the track's chain, with its switch and those parameters."""
    out: dict[str, Any] = {}
    if not fx:
        return out
    for d in track.devices:
        name = str(d.name)
        if name in fx and name not in out:
            out[name] = device_look(d, set(fx[name]))
    return out


def lane_look(index: int, track, fx=None) -> dict[str, Any]:
    return {
        "index": index,
        "name": str(track.name),
        "role": role_of(track.name),
        "color": colour(track.color),
        "midi": is_midi(track),
        "clips": lane_clips(track),
        "devices": lane_fx(track, fx),
    }


def collage_look(song, fx=None) -> dict[str, Any]:
    """The collage as it is: tempo, bar, whether the set has a collage (a lane or a Collage group), its lanes and their clips, and how
    long the song is in beats. `fx` ({device name: [parameter names]}) asks for those devices of each lane too."""
    tracks = list(song.tracks)
    lanes = [lane_look(i, t, fx) for i, t in enumerate(tracks) if is_lane(t)]
    end = max([float(song.song_length)] + [c["end"] for lane in lanes for c in lane["clips"]])
    return {
        "tempo": float(song.tempo),
        "beats_per_bar": bar_beats(song),
        "has_collage": bool(lanes)
        or any(is_collage_group(t) for t in tracks),  # collage is the default: any lane will do
        "lanes": lanes,
        "song_beats": end,
        "metronome": bool(song.metronome),
    }


def metronome(song, on: bool) -> dict[str, Any]:
    """Switch Live's metronome."""
    if bool(song.metronome) != bool(on):
        song.metronome = bool(on)
    return {"metronome": bool(song.metronome)}


def lane_indexes(song) -> list[int]:
    """The indexes of the set's collage lanes, in track order."""
    return [i for i, t in enumerate(song.tracks) if is_lane(t)]


class NotALane(Exception):
    pass


def lane(song, index: int):
    """The lane at `index` among the set's tracks; NotALane for any other track."""
    tracks = list(song.tracks)
    if not 0 <= index < len(tracks):
        raise NotALane(f"no track {index} in the set")
    track = tracks[index]
    if not is_lane(track):
        raise NotALane(f"track {index} ({str(track.name)!r}) is not a collage lane")
    return track


def clip_at(track, start: float):
    for c in audio_clips(track):
        if abs(float(c.start_time) - start) < EPS:
            return c
    return None


def same_clip(a, b) -> bool:
    """Whether two of one track's clips are the same clip. Live 12 (measured) hands out a new wrapper object on every
    read of arrangement_clips, so `is` never holds; on one track no two clips start at the same beat."""
    return b is not None and abs(float(a.start_time) - float(b.start_time)) < EPS


def in_the_way(track, start: float, end: float, skip=None) -> list[dict[str, Any]]:
    """The clips of the track that lie over [start, end), but `skip` (a clip of the same track)."""
    return [
        {"start": float(c.start_time), "end": float(c.end_time), "name": str(c.name)}
        for c in track.arrangement_clips
        if not same_clip(c, skip) and float(c.start_time) < end - TOUCH and float(c.end_time) > start + TOUCH
    ]


def blocked(where, found) -> dict[str, Any]:
    names = ", ".join(repr(c["name"] or "a clip") for c in found[:3])
    return {"error": f"{names} is in the way on {where}", "why": "blocked", "blocked": found}


def refused(why: str, error: str) -> dict[str, Any]:
    return {"error": error, "why": why}


def put_props(clip, info) -> None:
    """Give a clip the values `info` (clip_info) has of it. Warping is never switched here: Live 12 re-warps a clip
    switched on with a tempo of its own guessing, which moves its timing."""
    for key in PROPS:
        if key in info and info[key] is not None and getattr(clip, key) != info[key]:
            setattr(clip, key, info[key])


def make_clip(track, info) -> Any:
    """A clip made again from `info` (clip_info) at info["start"], when there is no clip of it left to duplicate:
    the whole file, unwarped unless `info` says warped. Live 12 (measured): create_audio_clip(path, position) puts
    the whole file there, warped; switched to unwarped at once it is file seconds * tempo / 60 beats long. Its loop
    is never set: a clip someone trimmed by hand in Live comes back whole (the collage's own edits play whole
    files, so they come back as they were)."""
    return fresh_clip(track, str(info["file"]), float(info["start"]), info)


def clip_add(song, index: int, file: str, at: float, length: float, name: str):
    """A new clip of `file` at beat `at` on lane `index`, unwarped (the sounds are rendered at the song's tempo),
    named `name`. `length` is the file's length in beats at the song's tempo: what is in the way is checked with it
    first, and with the clip Live made after (a clip that turns out longer is taken out again and refused)."""
    try:
        track = lane(song, index)
    except NotALane as exc:
        return refused("lane", str(exc))
    if is_midi(track):
        return refused("midi", f"{track.name} is a MIDI lane: it plays notes, not a sound file")
    found = in_the_way(track, at, at + length)
    if found:
        return blocked(str(track.name), found)
    # Live 12 (measured): the clip starts at `at`; unwarped it is file seconds * tempo / 60 beats long, and the
    # sounds are rendered at the song's tempo, so they play as rendered
    try:
        clip = fresh_clip(track, file, at, {"warping": False, "name": name or None})
    except InTheWay as exc:  # Live made it longer than the file said: nothing may be cut, so it is not put there
        return blocked(str(track.name), exc.found)
    return {"clip": clip_info(clip)}


def clip_move(song, index: int, start: float, to: float, to_index: int):
    """Move the clip at `start` on lane `index` to beat `to` on lane `to_index` (the same lane, or another). The
    clip keeps its length; what lies over its new place refuses the move before anything changes.

    Live 12 (measured): duplicate_clip_to_arrangement(clip, time) copies a clip onto its own track and onto another
    audio track alike, the whole clip; a copy that lies over a clip cuts that clip (trims or splits it). So the
    copy is made, then every clip left inside the old place goes: on the same lane, where the copy lies over the
    clip itself, that is what Live left of it."""
    try:
        track, target = lane(song, index), lane(song, to_index)
    except NotALane as exc:
        return refused("lane", str(exc))
    clip = clip_at(track, start)
    if clip is None:
        return refused("clip", f"no clip starts at beat {start:g} on {track.name!s}")
    info = clip_info(clip)
    length = info["end"] - info["start"]
    found = in_the_way(target, to, to + length, skip=clip if to_index == index else None)
    if found:
        return blocked(str(target.name), found)
    moved = target.duplicate_clip_to_arrangement(clip, to)
    if moved is None:  # GUESS: Live returns the copy; if it does not, the copy is the clip that starts at `to`
        moved = clip_at(target, to)
    for c in audio_clips(track):
        if to_index == index and same_clip(c, moved):  # tracks are new wrappers on every read too: by index
            continue
        if float(c.start_time) < info["end"] - TOUCH and float(c.end_time) > info["start"] + TOUCH:
            track.delete_clip(c)
    return {"clip": clip_info(moved)}


def clip_delete(song, index: int, start: float):
    try:
        track = lane(song, index)
    except NotALane as exc:
        return refused("lane", str(exc))
    clip = clip_at(track, start)
    if clip is None:
        return refused("clip", f"no clip starts at beat {start:g} on {track.name!s}")
    info = clip_info(clip)
    track.delete_clip(clip)
    return {"clip": info}


def fx_device(song, index: int, device: str):
    """What a move needs of lane `index` before it sets an effect: the lane's name, how many tracks and returns of
    the set have that name (the app writes values by track name), the chain's device names, and the first device
    called `device` with every parameter (None when the lane has none)."""
    try:
        track = lane(song, index)
    except NotALane as exc:
        return refused("lane", str(exc))
    name = str(track.name)
    found = next((d for d in track.devices if str(d.name) == device), None)
    return {
        "track": name,
        "same_name": sum(1 for t in list(song.tracks) + list(song.return_tracks) if str(t.name) == name),
        "chain": [str(d.name) for d in track.devices],
        "device": device_look(found) if found is not None else None,
    }


def found_clip(song, index: int, start: float, expect: str):
    """(track, clip, None) for the clip at `start` of lane `index`, or (None, None, a refusal). `expect` is the
    file the asker thinks the clip plays ("" for any): another file is the refusal "stale", and nothing changes."""
    try:
        track = lane(song, index)
    except NotALane as exc:
        return None, None, refused("lane", str(exc))
    clip = clip_at(track, start)
    if clip is None:
        return None, None, refused("clip", f"no clip starts at beat {start:g} on {track.name!s}")
    if expect and str(clip.file_path) != expect:
        return None, None, refused("stale", f"the clip at beat {start:g} on {track.name!s} plays another file now")
    return track, clip, None


def lane_snap(index: int, track) -> dict[str, Any]:
    return {"index": index, "name": str(track.name), "clips": lane_clips(track)}


SCRATCH = 64.0  # beats past a lane's last clip where a new clip is made before it is copied into its place


def meet_next(track, clip, at: float, length: float) -> None:
    """End `clip` (to go at beat `at`, `length` beats long) where the next clip of the lane starts, when it would lie
    over it by less than TOUCH (more is InTheWay). Live's lengths carry float noise: a word made again came out
    0.000004 beats longer than planned (a tenth of a sample), and its copy cut that much off the next clip's start,
    so the next clip no longer started where the lane said (HW003's Voices 2, 8 December 2026)."""
    after = [
        float(c.start_time)
        for c in track.arrangement_clips
        if at + TOUCH < float(c.start_time) < at + length + TOUCH and not same_clip(c, clip)
    ]
    if not after or at + length < min(after) - TOUCH:
        return
    # A clip that ends right on the next one's start ends a hair before it: Live's own length of it may be longer by
    # float noise, which its copy would cut off the next clip's start (HW003's voice chops, 15 December 2026: a word
    # ending on beat 26 moved the word kept there, and the lane write failed)
    end = min(after) - TOUCH / 10
    span = float(clip.loop_end) - float(clip.loop_start)  # beats when warped, seconds when not
    clip.loop_end = float(clip.loop_end) - (at + length - end) * span / length
    if float(clip.end_marker) > float(clip.loop_end):
        clip.end_marker = float(clip.loop_end)


class InTheWay(LookupError):
    """A new clip would lie over clips of the lane (`found`); nothing was cut, and the new clip is gone."""

    def __init__(self, found: list[dict[str, Any]]):
        super().__init__(f"{len(found)} clip(s) in the way")
        self.found = found


def fresh_clip(track, file: str, at: float, info) -> Any:
    """A clip of the whole of `file` at beat `at`, with the name, colour, mute and gain of `info`, and its warp:
    a clip cut from a warped clip plays at the same tempo, in the same mode.

    It is made SCRATCH beats after the lane's last clip, given its warp and its values there, and only then copied to
    `at` (the first one goes). Live 12 makes a new clip warped at a tempo of its own guessing, often longer than the
    clip ends up; made in place, it cut the start off the clip after it before put_warp shortened it (HW003's
    Voices 2, 8 December 2026: a word lost 1.5 beats on every lane edit). A clip that would still lie over another
    where it goes raises InTheWay, and nothing was cut."""
    far = max([float(c.end_time) for c in track.arrangement_clips] + [float(at)]) + SCRATCH
    clip = track.create_audio_clip(file, far)
    if info.get("warping") and info.get("bpm"):
        put_warp(clip, float(info["bpm"]), info.get("warp_mode"))
    else:
        clip.warping = False
        whole(clip)
    put_props(clip, info)
    length = float(clip.end_time) - float(clip.start_time)
    if not clip.warping:  # Live updates an unwarped clip's end a moment after its markers: from the file instead
        length = (float(clip.loop_end) - float(clip.loop_start)) * float(track.canonical_parent.tempo) / 60.0
    found = in_the_way(track, float(at), float(at) + length, skip=clip)
    if found:
        track.delete_clip(clip)
        raise InTheWay(found)
    meet_next(track, clip, float(at), length)
    marks = None if clip.warping else (float(clip.loop_end), float(clip.end_marker))
    copy = track.duplicate_clip_to_arrangement(clip, float(at))
    track.delete_clip(clip_at(track, far))  # by its start: Live's wrappers go stale once the lane changes
    made = clip_at(track, float(at)) if copy is None else copy
    if marks is not None:
        # The copy of an unwarped clip comes with Live's first guess at its end again, often a bar (HW003's voice
        # slices, 15 December 2026: 1.72 s files played 1.57 s, a bar at 153 BPM): its markers go back.
        made = clip_at(track, float(at))
        made.looping = False
        made.loop_end = marks[0]
        made.end_marker = marks[1]
    return made


def whole(clip) -> None:
    """Make an unwarped clip play its whole file. Live 12, measured (3 December 2026): a short file (2.7 s) came
    in with its end pulled in to a whole number of beats of a tempo Live guessed, so the clip played 2.33 s of it.
    Only then is the end written; a clip Live left whole is not touched."""
    frames, rate = getattr(clip, "sample_length", None), getattr(clip, "sample_rate", None)
    if not frames or not rate:
        return
    seconds = float(frames) / float(rate)
    if float(clip.loop_start) > LOOP_EPS:
        clip.loop_start = 0.0
    if abs(float(clip.loop_end) - seconds) > LOOP_EPS:
        clip.loop_end = seconds
    if abs(float(clip.end_marker) - seconds) > LOOP_EPS:  # Live's guess leaves it at a bar, past a short file's end
        clip.end_marker = seconds


def clip_swap(song, index: int, start: float, file: str, to: float, length: float, expect: str = "", gain_db=None):
    """An edit: the clip at `start` of lane `index` goes, and a clip of the whole of `file` (which the app cut:
    zpkt.ableton_live.collage.prepare) comes at beat `to`, unwarped, with the old one's name, colour, mute and gain
    (`gain_db`, when given, is its gain instead). `length` is the new file's length in beats: a clip in the way of
    [to, to + length) refuses the edit before anything changes. The lane before and after comes back, for undo."""
    track, clip, no = found_clip(song, index, start, expect)
    if no:
        return no
    found = in_the_way(track, to, to + length, skip=clip)
    if found:
        return blocked(str(track.name), found)
    before = lane_snap(index, track)
    info = clip_info(clip)
    track.delete_clip(clip)
    try:
        made = fresh_clip(track, file, to, info)
    except InTheWay as exc:  # Live made it longer than the file said: nothing may be cut, so the old clip is put back
        make_whole(track, info)
        return blocked(str(track.name), exc.found)
    except Exception as exc:
        return put_back(song, index, before, exc)
    if gain_db is not None:
        put_gain_db(made, float(gain_db))
    return {"clip": clip_info(made), "before": [before], "after": [lane_snap(index, track)]}


def make_whole(track, info) -> Any:
    """A clip made again from `info` as a whole file (never trimmed by its loop)."""
    return fresh_clip(track, str(info["file"]), float(info["start"]), info)


def clip_gain(song, index: int, start: float, gain_db: float, expect: str = ""):
    """Set the gain of the clip at `start` of lane `index` to `gain_db` decibels; nothing else changes."""
    track, clip, no = found_clip(song, index, start, expect)
    if no:
        return no
    before = lane_snap(index, track)
    put_gain_db(clip, float(gain_db))
    return {"clip": clip_info(clip), "before": [before], "after": [lane_snap(index, track)]}


def lane_put(song, index: int, pieces):
    """Make lane `index` hold exactly `pieces` (zpkt.ableton_live.lane.plan: {"file", "start", "gain_db", "warping", "bpm",
    "warp_mode", "name", "color", "muted"}, none over another). A clip already at a piece's start playing its file
    stays and takes the piece's values; every other clip goes first, then the missing pieces are made from left to
    right, so a new clip only ever touches its neighbour end to start and cuts nothing. The lane before and after
    comes back, for undo."""
    try:
        track = lane(song, index)
    except NotALane as exc:
        return refused("lane", str(exc))
    before = lane_snap(index, track)
    if is_midi(track):
        return _midi_put(song, index, track, before, pieces)
    wanted = sorted(pieces, key=lambda p: float(p["start"]))
    kept: list[Any] = []
    going: list[Any] = []
    for c in audio_clips(track):
        match = next(
            (
                p
                for p in wanted
                if not any(p is k for k, _ in kept)
                and abs(float(c.start_time) - float(p["start"])) < EPS
                and str(c.file_path) == str(p["file"])
            ),
            None,
        )
        if match is None:
            going.append(c)
        else:
            kept.append((match, c))
    try:
        _lane_write(track, going, kept, wanted)
    except Exception as exc:  # anything Live refused partway: the lane goes back as it was, never half written
        return put_back(song, index, before, exc)
    return {"before": [before], "after": [lane_snap(index, track)]}


def put_back(song, index: int, before, exc: Exception) -> dict[str, Any]:
    """Live refused a change of lane `index` partway (`exc`): the lane goes back to the snapshot `before`, and the
    refusal says whether it did."""
    try:
        lanes_restore(song, [before])
        back = same_lane(lane_snap(index, lane(song, index)), before)
    except Exception as again:
        back, exc = False, RuntimeError(f"{exc}; putting it back failed too ({again})")
    if not back:  # say so, with the lane as it is now, so the app keeps a History row that undo puts back
        return {
            **refused("half", f"Live refused the lane's clips and the lane could not be put back ({exc})"),
            "before": [before],
            "after": [lane_snap(index, lane(song, index))],
        }
    if str(exc).startswith("put_warp:"):  # a new clip came unwarped (a short file)
        return refused("warp", f"Live did not warp a clip of the lane, so nothing changed ({exc})")
    return refused("live", f"Live refused the lane's clips, so it is back as it was ({exc})")


def _midi_put(song, index: int, track, before, pieces):
    """lane_put for a MIDI lane: `pieces` are midi_info's clips. Overlapping pieces are refused before anything
    changes; anything Live refused partway puts the lane back as it was."""
    try:
        midi_write(track, pieces)
    except InTheWay as exc:
        return blocked(str(track.name), exc.found)
    except Exception as exc:
        try:
            midi_write(lane(song, index), before["clips"])
            back = same_lane(lane_snap(index, lane(song, index)), before)
        except Exception as again:
            back, exc = False, RuntimeError(f"{exc}; putting it back failed too ({again})")
        if not back:
            now = lane_snap(index, lane(song, index))
            return {
                **refused("half", f"Live refused the lane's clips and the lane could not be put back ({exc})"),
                "before": [before],
                "after": [now],
            }
        return refused("live", f"Live refused the lane's clips, so it is back as it was ({exc})")
    return {"before": [before], "after": [lane_snap(index, track)]}


def same_lane(a, b) -> bool:
    """Do two snapshots of a lane hold the same clips (start, end, file), to Live's float noise?"""

    def key(snap: Any) -> list[Any]:
        return sorted(
            (round(float(c["start"]), 3), round(float(c["end"]), 3), str(c["file"]), str(c.get("notes", "")))
            for c in snap["clips"]
        )

    return key(a) == key(b)


def _lane_write(track, going, kept, wanted) -> None:
    """lane_put's writes. Live hands out new clip wrappers on every read and drops the old ones once the lane
    changes, so a kept clip is looked up again by its start right before it is used, and so is every clip before
    its gain is set. New clips are made off to the side and copied into place (fresh_clip), so none cuts another."""
    starts = [float(c.start_time) for c in going]
    for at in starts:
        c = clip_at(track, at)
        if c is not None:
            track.delete_clip(c)
    keep = [p for p, _ in kept]
    for p in wanted:
        info = {**p, "warping": bool(p.get("warping")), "bpm": p.get("bpm")}
        if any(p is k for k in keep):
            c = clip_at(track, float(p["start"]))
            if c is None:
                raise LookupError(f"the clip at beat {float(p['start']):g} went while the lane was written")
            put_props(warp_as(track, c, info), info)
        else:
            fresh_clip(track, str(p["file"]), float(p["start"]), info)
    for p in wanted:
        c = clip_at(track, float(p["start"]))
        if c is None:
            raise LookupError(f"no clip at beat {float(p['start']):g} after writing the lane")
        if p.get("gain_db") is None:
            c.gain = 0.0
        elif (shown := shown_db(c)) is None or abs(shown - float(p["gain_db"])) > 0.01:
            put_gain_db(c, float(p["gain_db"]))


def clip_warp(song, index: int, start: float, on=None, bpm=None, mode=None, expect: str = ""):
    """Warp the clip at `start` of lane `index`, or take its warp off. `bpm` is the tempo of the sound: the clip
    becomes file seconds * bpm / 60 beats long, so a sound of that tempo plays in time with the song. `on` False
    unwarps; `on` True without `bpm` warps at the tempo the clip has now (the song's, for an unwarped clip: it
    plays as before). `mode` is Live's warp_mode. A clip that would grow over another is refused, before anything
    changes."""
    track, clip, no = found_clip(song, index, start, expect)
    if no:
        return no
    seconds = file_seconds(clip)
    if seconds is None:
        return refused("file", "Live does not say how long the clip's file is")
    to_warp = bool(on) if on is not None else (True if bpm else bool(clip.warping))
    tempo = float(song.tempo)
    use = float(bpm) if bpm else (clip_bpm(clip) or tempo)
    length = seconds * (use if to_warp else tempo) / 60.0
    at = float(clip.start_time)
    found = in_the_way(track, at, at + length, skip=clip)
    if found:
        return blocked(str(track.name), found)
    before = lane_snap(index, track)
    if to_warp:
        clip = warped(track, clip, use, mode)
    else:
        unwarp(clip)
    return {"clip": clip_info(clip), "before": [before], "after": [lane_snap(index, track)]}


def clip_markers(song, index: int, start: float, markers, mode=None, expect: str = "", fine=None):
    """Put warp markers on the clip at `start` of track `index` (any audio track, not only a lane): `markers` is
    [[source seconds, clip beat], ...], the first for the clip's own first marker (moved, never made) and the rest
    made. An unwarped clip is first made anew, warped at the song's tempo (it plays as before, and Live asks no
    question: `warped`), and the track keeps its name. Past the last marker the file plays on at the last segment's
    pace, to its end or to where the next clip starts. `fine` sets its detune, cents. The clip keeps its start. With `markers` None, an unwarped
    clip comes back as `unwarp` leaves it (the undo of this for a clip that was unwarped)."""
    tracks = list(song.tracks)
    if not 0 <= index < len(tracks) or not tracks[index].has_audio_input:
        return refused("lane", f"track {index} is not an audio track")
    track = tracks[index]
    clip = clip_at(track, start)
    if clip is None:
        return refused("clip", f"no clip starts at beat {start:g} on {track.name!s}")
    if expect and str(clip.file_path) != expect:
        return refused("stale", f"the clip at beat {start:g} on {track.name!s} plays another file now")
    before = clip_info(clip)
    if fine is not None and markers is None:
        clip.pitch_fine = float(fine)
    if markers is None:
        unwarp(clip)
        return {"clip": clip_info(clip), "before": before, "markers": []}
    name = str(track.name)
    if not clip.warping:
        clip = warped(track, clip, float(song.tempo))
        if str(track.name) != name:
            track.name = name
    if clip.looping:
        clip.looping = False
    live = __import__("Live")
    for m in list(clip.warp_markers)[1:-1]:
        clip.remove_warp_marker(m.beat_time)
    # only the first marker and the shadow a 32nd after it are left: the first goes straight to its beat, and each
    # marker made after it is a segment of the plan's own pace (Live refuses a segment of a wild one)
    first = next(iter(clip.warp_markers))
    clip.move_warp_marker(float(first.beat_time), float(markers[0][1]) - float(first.beat_time))
    for s, b in markers[1:]:
        clip.add_warp_marker(live.Clip.WarpMarker(float(s), float(b)))
    seconds = file_seconds(clip)
    (s1, b1), (s2, b2) = markers[-2], markers[-1]
    end = float(b2)
    if seconds is not None and seconds > float(s2) + 0.01:
        end = float(b2) + (seconds - float(s2)) * (float(b2) - float(b1)) / (float(s2) - float(s1))
        clip.add_warp_marker(live.Clip.WarpMarker(seconds, end))
    later = [
        float(c.start_time) for c in track.arrangement_clips if float(c.start_time) > float(clip.start_time) + TOUCH
    ]
    if later:
        end = min(end, float(clip.start_marker) + min(later) - float(clip.start_time))
    if end >= float(clip.end_marker):
        clip.end_marker = end
        clip.loop_end = end
    else:
        clip.loop_end = end
        clip.end_marker = end
    if mode is not None and int(clip.warp_mode) != int(mode):
        clip.warp_mode = int(mode)
    if fine is not None:
        clip.pitch_fine = float(fine)
    return {
        "clip": clip_info(clip),
        "before": before,
        "markers": [[m.sample_time, m.beat_time] for m in clip.warp_markers],
    }


def clip_split(song, index: int, start: float, at: float, left: str, right: str, expect: str = ""):
    """Cut the clip at `start` of lane `index` in two at beat `at`: it goes, a clip of the file `left` comes at
    `start` and one of `right` at `at` (the app cut both files), each with the old one's name, colour, mute and
    gain. Together they are as long as the clip was, so nothing else is in their way. When Live refuses one of them
    partway, the lane goes back as it was."""
    track, clip, no = found_clip(song, index, start, expect)
    if no:
        return no
    info = clip_info(clip)
    if not info["start"] + TOUCH < at < info["end"] - TOUCH:
        return refused("at", f"beat {at:g} is not inside the clip ({info['start']:g} to {info['end']:g})")
    before = lane_snap(index, track)
    track.delete_clip(clip)
    try:
        one = fresh_clip(track, left, info["start"], info)
        two = fresh_clip(track, right, at, info)
    except Exception as exc:
        return put_back(song, index, before, exc)
    return {
        "clip": clip_info(two),
        "clips": [clip_info(one), clip_info(two)],
        "before": [before],
        "after": [lane_snap(index, track)],
    }


def clip_duplicate(song, index: int, start: float, to_index: int):
    """A copy of the clip at `start` of lane `index` right after it, on lane `to_index` (the same lane, or
    another): refused, before anything changes, when a clip lies where the copy would."""
    try:
        track, target = lane(song, index), lane(song, to_index)
    except NotALane as exc:
        return refused("lane", str(exc))
    clip = clip_at(track, start)
    if clip is None:
        return refused("clip", f"no clip starts at beat {start:g} on {track.name!s}")
    to, length = float(clip.end_time), float(clip.end_time) - float(clip.start_time)
    found = in_the_way(target, to, to + length)
    if found:
        return blocked(str(target.name), found)
    lanes = sorted({index, to_index})
    tracks = list(song.tracks)
    before = [lane_snap(i, tracks[i]) for i in lanes]
    copy = target.duplicate_clip_to_arrangement(clip, to)
    if copy is None:  # GUESS: Live returns the copy; if it does not, the copy is the clip that starts at `to`
        copy = clip_at(target, to)
    tracks = list(song.tracks)
    return {"clip": clip_info(copy), "before": before, "after": [lane_snap(i, tracks[i]) for i in lanes]}


def lanes_snapshot(song, indexes) -> list[dict[str, Any]]:
    """Each lane's name and its audio clips with everything needed to make them again."""
    out = []
    for index in indexes:
        try:
            track = lane(song, index)
        except NotALane:
            continue
        out.append({"index": index, "name": str(track.name), "clips": lane_clips(track)})
    return out


def find_lane(song, index: int, name: str):
    """The lane a snapshot names: at its index while the name still matches, else by name; None when gone."""
    tracks = list(song.tracks)
    if 0 <= index < len(tracks) and str(tracks[index].name) == name and is_lane(tracks[index]):
        return tracks[index]
    for t in tracks:
        if str(t.name) == name and is_lane(t):
            return t
    return None


def same_place(c, info) -> bool:
    return abs(float(c.start_time) - float(info["start"])) < EPS and str(c.file_path) == str(info["file"])


def same_sound(c, info) -> bool:
    """The same part of the same file, as long: a clip that can be duplicated to make `info` again."""
    return (
        str(c.file_path) == str(info["file"])
        and abs(float(c.end_time) - float(c.start_time) - (float(info["end"]) - float(info["start"]))) < TOUCH
        and abs(float(c.loop_start) - float(info.get("loop_start", c.loop_start))) < LOOP_EPS
        and abs(float(c.loop_end) - float(info.get("loop_end", c.loop_end))) < LOOP_EPS
    )


def lanes_restore(song, snapshot) -> dict[str, Any]:
    """Make each lane of the snapshot hold exactly its clips again, cutting nothing.

    A clip that is where the snapshot has it (same start and file) stays and gets the snapshot's values. A missing
    clip is duplicated from a clip that is going (an undone move: the clip where it went), when its place is free
    of every clip now, so the copy cuts none. Then the clips that are not in the snapshot go, and what is still
    missing is made from its file (make_clip). A lane that is gone is named in "missing"."""
    missing, plan, rewarp = [], [], []
    for entry in snapshot:
        track = find_lane(song, int(entry["index"]), str(entry["name"]))
        if track is None:
            missing.append(str(entry["name"]))
            continue
        if is_midi(track):  # made again from its notes, before any audio lane is touched
            midi_write(track, entry["clips"])
            continue
        wanted = list(entry["clips"])
        kept: list[dict[str, Any]] = []
        going: list[Any] = []
        for c in audio_clips(track):
            match = next((w for w in wanted if not any(w is k for k in kept) and same_place(c, w)), None)
            if match is None:
                going.append(c)
            else:
                kept.append(match)
                put_props(c, match)
                rewarp.append((track, match))
        plan.append((track, [w for w in wanted if not any(w is k for k in kept)], going))
    sources = [c for _, _, going in plan for c in going]
    later = []
    for track, make, _ in plan:
        for w in make:
            free = not in_the_way(track, float(w["start"]), float(w["end"]))
            source = next((c for c in sources if same_sound(c, w)), None) if free else None
            if source is None:
                later.append((track, w))
                continue
            copy = track.duplicate_clip_to_arrangement(source, float(w["start"]))
            put_props(copy, w)
    for track, _, going in plan:
        for c in going:
            track.delete_clip(c)
    for track, w in rewarp:  # a kept clip whose warp changed: after what goes has gone, so it grows over nothing
        c = clip_at(track, float(w["start"]))
        if c is not None:
            warp_as(track, c, w)
    lost = []
    for track, w in later:
        try:
            make_clip(track, w)
        except InTheWay:  # it came back longer than it was (trimmed by hand in Live): it would cut its neighbour
            lost.append(str(w.get("name") or "a clip"))
    return {"missing": missing, "lost": lost}
