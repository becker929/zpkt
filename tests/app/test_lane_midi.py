"""A MIDI lane in the lane editor (Anthony, 10 December 2026: "MIDI also needs to be default collage"), on FakeLive:
its clips read as regions with their notes, split and dragged as an audio lane's are, never laid over one another,
each put one History row that undo takes back; a looped clip reads as the notes it plays."""

from __future__ import annotations

import pytest

from zpkt.ableton_live import collage
from zpkt.ableton_live.testing.lom import MidiNoteSpecification, Track
from zpkt.app.bus import Command

NOTES = [(60, 0.0, 1.0, 100), (64, 1.0, 1.0, 90), (67, 2.5, 1.0, 80), (72, 3.0, 0.5, 70)]


def ask(rig, kind, args=None, who="you"):
    return rig.desk.bus.submit(Command(kind, who, args or {}))


@pytest.fixture()
def keys(rig):
    """A MIDI track, Keys 1, with one 4-beat clip of four notes at beat 8."""
    song = rig.live.song
    with rig.live.main_thread():
        song._tracks.append(Track(song, "midi", "Keys 1", len(song._returns)))
        rig.lane = len(song._tracks) - 1
        clip = song._tracks[rig.lane].create_midi_clip(8.0, 4.0)
        clip.name = "Riff"
        clip.add_new_notes(tuple(MidiNoteSpecification(p, t, d, v) for p, t, d, v in NOTES))
    return rig


def clips(rig):
    out = []
    for c in rig.live.song.tracks[rig.lane].arrangement_clips:
        notes = [(n.pitch, round(n.start_time, 4)) for n in c.get_all_notes_extended()]
        out.append((round(c.start_time, 4), round(c.end_time, 4), str(c.name), notes))
    return sorted(out)


def read(rig):
    code, got = ask(rig, "lane.read", {"track": rig.lane}, who="agent")
    assert code == 200, got
    return got


def put(rig, got, regions):
    return ask(rig, "lane.put", {"track": rig.lane, "rev": got["rev"], "regions": regions})


def test_a_midi_track_is_a_lane_and_reads_as_one_region_with_its_notes(keys):
    assert keys.lane in collage.lane_indexes(keys.conn)
    got = read(keys)
    assert got["midi"] is True and got["outlines"] == {}
    (riff,) = got["regions"]
    secs = 4.0 * 60 / keys.live.song.tempo
    assert riff["at"] == 8.0 and riff["in"] == 0.0 and riff["out"] == pytest.approx(secs) and riff["name"] == "Riff"
    assert [n[:4] for n in riff["notes"]] == [list(n) for n in NOTES]
    # the Collage mode places sounds: a MIDI lane is not in it
    assert keys.lane not in [x["index"] for x in ask(keys, "collage.read")[1]["lanes"]]


def test_split_drag_refuse_an_overlap_and_undo(keys):
    got = read(keys)
    (riff,) = got["regions"]
    b = keys.live.song.tempo / 60  # beats a second
    # split at beat 10 (2 beats in): the notes go with their halves
    left, right = {**riff, "out": 2.0 / b}, {**riff, "in": 2.0 / b, "at": 10.0}
    code, did = put(keys, got, [left, right])
    assert code == 200 and did["changed"] and did["words"].startswith("Split Riff"), did
    assert clips(keys) == [
        (8.0, 10.0, "Riff", [(60, 0.0), (64, 1.0)]),
        (10.0, 12.0, "Riff", [(67, 0.5), (72, 1.0)]),
    ]
    # drag the right half 4 beats on
    got = read(keys)
    left, right = got["regions"]
    code, did = put(keys, got, [left, {**right, "at": 14.0}])
    assert code == 200 and did["words"].startswith("Moved Riff"), did
    assert [c[:2] for c in clips(keys)] == [(8.0, 10.0), (14.0, 16.0)]
    # laid over the left half: refused, nothing changed
    got = read(keys)
    left, right = got["regions"]
    code, did = put(keys, got, [left, {**right, "at": 9.0}])
    assert code == 409 and "overlap" in did["error"], did
    assert [c[:2] for c in clips(keys)] == [(8.0, 10.0), (14.0, 16.0)]
    # gain and fades are not a MIDI clip's: taken as none, so nothing changes
    code, did = put(keys, got, [{**left, "gain_db": 6.0, "fade_in": 0.1}, right])
    assert code == 200 and did["changed"] is False
    # undo: the move, then the split
    assert ask(keys, "history.undo")[0] == 200
    assert [c[:2] for c in clips(keys)] == [(8.0, 10.0), (10.0, 12.0)]
    assert ask(keys, "history.undo")[0] == 200
    assert clips(keys) == [(8.0, 12.0, "Riff", [(60, 0.0), (64, 1.0), (67, 2.5), (72, 3.0)])]


def test_a_copy_plays_the_same_notes_and_words_are_refused(keys):
    got = read(keys)
    (riff,) = got["regions"]
    code, did = put(keys, got, [riff, {**riff, "at": 16.0}])
    assert code == 200, did
    assert [c[3] for c in clips(keys)] == [[(60, 0.0), (64, 1.0), (67, 2.5), (72, 3.0)]] * 2
    code, did = ask(keys, "lane.words", {"track": keys.lane})
    assert code == 400 and "MIDI" in did["error"]
    # a region of a clip the lane does not have is refused
    code, did = put(keys, read(keys), [{**riff, "source": "midi:nope"}])
    assert code == 400


def test_a_looped_clip_reads_as_the_notes_it_plays(keys):
    with keys.live.main_thread():
        track = keys.live.song.tracks[keys.lane]
        loop = track.create_midi_clip(32.0, 8.0)
        loop.add_new_notes((MidiNoteSpecification(48, 0.5, 1.0, 100),))
        loop.looping = True
        loop.loop_start, loop.loop_end = 0.0, 2.0
    lanes = {x["index"]: x for x in collage.read(keys.conn)["lanes"]}
    looped = next(c for c in lanes[keys.lane]["clips"] if c["start"] == 32.0)
    assert looped["end"] == 40.0 and [n[1] for n in looped["notes"]] == [0.5, 2.5, 4.5, 6.5]
