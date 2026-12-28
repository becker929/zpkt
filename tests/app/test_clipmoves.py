"""The `clips` step of live.propose: lanes' clips move as a block, the others shift to make room."""

from __future__ import annotations

from zpkt.ableton_live.testing.lom import Clip as LomClip
from zpkt.ableton_live.testing.sets import add_collage
from zpkt.app import clipmoves
from zpkt.app.bus import Command
from zpkt.app.clipmoves import Clip

B = 4.0
LENGTHS = {"Drums": 16, "Voices": 16, "Synths": 16, "Synths 2": 8}
# a collage laid end to end: Drums bars 1-4, Voices 5-8, Synths 9-12, Synths 2 13-14
SONG = [Clip("Drums", 0, 16), Clip("Voices", 16, 32), Clip("Synths", 32, 48), Clip("Synths 2", 48, 56)]


def starts(clips, made):
    moves, _ = made
    return {c.lane: c.start for c in clips} | {c.lane: t for c, t in moves.items()}


def test_synths_first_moves_both_synth_lanes_to_bar_1_and_shifts_the_rest():
    got = starts(SONG, clipmoves.plan(SONG, ["Synths"], B, 1, None, True))
    assert got == {"Synths": 0, "Synths 2": 16, "Drums": 24, "Voices": 40}


def test_voices_after_synths_comes_second():
    first = starts(SONG, clipmoves.plan(SONG, ["Synths"], B, 1, None, True))
    now = [Clip(lane, s, s + LENGTHS[lane]) for lane, s in first.items()]
    made = clipmoves.plan(now, ["Voices"], B, None, "Synths", True)
    assert made[1] == 24
    assert starts(now, made) == {"Synths": 0, "Synths 2": 16, "Voices": 24, "Drums": 40}


def test_a_bar_inside_a_clip_puts_the_block_after_that_clip():
    moves, at = clipmoves.plan(SONG, ["Synths 2"], B, 2, None, True)  # bar 2 is inside Drums
    assert at == 16 and {c.lane: t for c, t in moves.items()}["Synths 2"] == 16


def test_without_shift_only_the_block_moves():
    moves, _ = clipmoves.plan(SONG, ["Drums"], B, 20, None, False)
    assert {c.lane: t for c, t in moves.items()} == {"Drums": 76}


def test_faults_are_named():
    assert "no clips" in clipmoves.plan(SONG, ["Nobody"], B, 1, None, True)
    assert "no clips" in clipmoves.plan(SONG, ["Drums"], B, None, "Nobody", True)
    s = clipmoves.read_step(1, {"clips": "Collage", "lanes": ["Synths"], "to_bar": 1})
    assert s.op == "clips" and s.track == "Collage" and s.args["shift"] is True
    assert "exactly one" in clipmoves.read_step(1, {"clips": "Collage", "lanes": ["Synths"]})
    assert "lanes" in clipmoves.read_step(1, {"clips": "Collage", "to_bar": 1})
    assert "whole bar" in clipmoves.read_step(1, {"clips": "Collage", "lanes": ["x"], "to_bar": 0})


def test_live_propose_reorders_the_collage_in_live(rig):
    song = rig.live.song
    with rig.live.main_thread():
        idx = add_collage(song, tuple(LENGTHS))
        for i, c in zip(idx, SONG, strict=True):
            t = song._tracks[i]
            t._add_clip(LomClip(c.start, c.end - c.start, name=t.name, parent=t))
    args = {"why": "Synths first", "steps": [{"clips": "Collage", "lanes": ["Synths"], "to_bar": 1}]}
    code, reply = rig.desk.bus.submit(Command("live.propose", "agent", args, approval="user"))
    assert code == 200, reply
    assert reply["clips"] == [{"step": 1, "moved": 4, "block_at_bar": 1}]
    with rig.live.main_thread():
        got = {t.name: [c.start_time for c in t.arrangement_clips] for t in song.tracks if t.name in LENGTHS}
    assert got == {"Synths": [0], "Synths 2": [16], "Drums": [24], "Voices": [40]}
