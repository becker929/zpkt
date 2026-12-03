"""A collage's lanes and their audio clips: the part of zpkt.live.collage that runs inside Live.

zpkt.live.collage sends this file above one line that calls one function here, so each call to Live is one short
piece of work: read the lanes, add a clip, move one, delete one, snapshot lanes or put them back. Times are beats
(quarter notes) on the Arrangement's timeline. Nothing here uses Session view.

A collage lane is an audio track inside a group track whose name starts with "Collage" (any case). Nothing here
reads or writes a track outside such a group, or a monitor track ("mon ..."). A lane's tracks are named by index
among the set's tracks.

Clips on one lane never overlap here: an add or a move that would lie over another clip is refused, and says which
clips are in the way, before anything changes. Live 12 itself silently cuts the clip that was there (trims it, or
splits it in two: measured 3 December 2026), so the check is what keeps a collage whole.

What is taken on trust about Live, and not yet seen on the real one, is marked GUESS.

Stdlib only, Python 3.11: this file also runs inside Live (zpkt.live.inlive), and imports no other inlive module.
"""

import re
from typing import Any

EPS = 1e-6  # beats: two starts closer than this are the same clip
# beats: clips that share less than this are not in each other's way. Live's ends carry float noise (a 1.6 s file at
# 153 BPM ends at 8.500030698, not 8.5: measured on Live 12, 3 December 2026).
TOUCH = 1e-4
LOOP_EPS = 1e-4  # seconds: two loop edges closer than this are the same
GROUP_WORD = "collage"  # a group track whose name starts with this (any case) holds the collage's lanes
MONITOR_PREFIX = "mon "  # the mix desk's monitor tracks: never a lane
PROPS = ("name", "color", "muted", "gain")  # what a kept or made clip is given back as the snapshot has it


def bar_beats(song) -> float:  # song: Live's Song
    """One bar in beats, by the song's signature: 4.0 in 4/4. GUESS: one signature for the whole song."""
    return 4.0 * song.signature_numerator / song.signature_denominator


def is_collage_group(track) -> bool:
    return bool(track.is_foldable) and str(track.name).strip().lower().startswith(GROUP_WORD)


def in_collage(track) -> bool:
    """Is the track inside a Collage group (at any depth)?"""
    group = track.group_track if track.is_grouped else None
    while group is not None:
        if is_collage_group(group):
            return True
        group = group.group_track if group.is_grouped else None
    return False


def is_lane(track) -> bool:
    """An audio track in a Collage group, and not one of the monitor's."""
    return (
        not track.is_foldable
        and bool(track.has_audio_input)
        and not str(track.name).startswith(MONITOR_PREFIX)
        and in_collage(track)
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
        "warping": bool(clip.warping),
        "color": int(clip.color or 0),
        "muted": bool(clip.muted),
    }


def audio_clips(track) -> list[Any]:
    return [c for c in track.arrangement_clips if c.is_audio_clip]


def lane_look(index: int, track) -> dict[str, Any]:
    return {
        "index": index,
        "name": str(track.name),
        "role": role_of(track.name),
        "color": colour(track.color),
        "clips": [clip_info(c) for c in audio_clips(track)],
    }


def collage_look(song) -> dict[str, Any]:
    """The collage as it is: tempo, bar, whether the set has a Collage group, its lanes and their clips, and how
    long the song is in beats."""
    tracks = list(song.tracks)
    lanes = [lane_look(i, t) for i, t in enumerate(tracks) if is_lane(t)]
    end = max([float(song.song_length)] + [c["end"] for lane in lanes for c in lane["clips"]])
    return {
        "tempo": float(song.tempo),
        "beats_per_bar": bar_beats(song),
        "has_collage": any(is_collage_group(t) for t in tracks),
        "lanes": lanes,
        "song_beats": end,
    }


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


def put_loop(clip, loop_start: float, loop_end: float) -> None:
    """Play [loop_start, loop_end) of the file (seconds, for an unwarped clip). GUESS: Live refuses a start at or
    past the end (and an end at or before the start), so the one that keeps them apart goes first; and the clip's
    end on the timeline follows the part that plays."""
    if abs(float(clip.loop_start) - loop_start) < LOOP_EPS and abs(float(clip.loop_end) - loop_end) < LOOP_EPS:
        return
    if loop_start >= float(clip.loop_end) - LOOP_EPS:
        clip.loop_end = loop_end
        clip.loop_start = loop_start
    else:
        clip.loop_start = loop_start
        clip.loop_end = loop_end


def put_props(clip, info) -> None:
    """Give a clip the values `info` (clip_info) has of it. Warping is never switched here: Live 12 re-warps a clip
    switched on with a tempo of its own guessing, which moves its timing."""
    for key in PROPS:
        if key in info and info[key] is not None and getattr(clip, key) != info[key]:
            setattr(clip, key, info[key])


def make_clip(track, info) -> Any:
    """A clip made again from `info` (clip_info) at info["start"], when there is no clip of it left to duplicate.
    Live 12 (measured): create_audio_clip(path, position) puts the whole file there, warped; switched to unwarped
    at once, as `clip_add` does, it is file seconds * tempo / 60 beats long. GUESS: the part that plays is then
    set by loop_start and loop_end, and the clip stays where it was put."""
    clip = track.create_audio_clip(str(info["file"]), float(info["start"]))
    if not info.get("warping", False):
        clip.warping = False
    if "loop_start" in info and "loop_end" in info:
        put_loop(clip, float(info["loop_start"]), float(info["loop_end"]))
    put_props(clip, info)
    return clip


def clip_add(song, index: int, file: str, at: float, length: float, name: str):
    """A new clip of `file` at beat `at` on lane `index`, unwarped (the sounds are rendered at the song's tempo),
    named `name`. `length` is the file's length in beats at the song's tempo: what is in the way is checked with it
    first, and with the clip Live made after (a clip that turns out longer is taken out again and refused)."""
    try:
        track = lane(song, index)
    except NotALane as exc:
        return refused("lane", str(exc))
    found = in_the_way(track, at, at + length)
    if found:
        return blocked(str(track.name), found)
    # Live 12 (measured): the clip starts at `at`; unwarped it is file seconds * tempo / 60 beats long, and the
    # sounds are rendered at the song's tempo, so they play as rendered
    clip = track.create_audio_clip(file, at)
    clip.warping = False
    if name:
        clip.name = name
    found = in_the_way(track, float(clip.start_time), float(clip.end_time), skip=clip)
    if found:  # Live made it longer than the file said: nothing may be cut, so it goes again
        track.delete_clip(clip)
        return blocked(str(track.name), found)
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


def lanes_snapshot(song, indexes) -> list[dict[str, Any]]:
    """Each lane's name and its audio clips with everything needed to make them again."""
    out = []
    for index in indexes:
        try:
            track = lane(song, index)
        except NotALane:
            continue
        out.append({"index": index, "name": str(track.name), "clips": [clip_info(c) for c in audio_clips(track)]})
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
    missing, plan = [], []
    for entry in snapshot:
        track = find_lane(song, int(entry["index"]), str(entry["name"]))
        if track is None:
            missing.append(str(entry["name"]))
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
    for track, w in later:
        make_clip(track, w)
    return {"missing": missing}
