"""Collage on the bus: the collage's commands (zpkt.app.collage_commands) on FakeLive. Lanes are the audio tracks of
a Collage group (any plain audio track is one: collage is the default); the tray is a file in the song's collage folder; a clip that would lie over another is refused;
every change is one History row that undo and redo take back and forth; an agent may read and not change."""

from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf

from zpkt.ableton_live import config
from zpkt.ableton_live.testing.sets import add_collage
from zpkt.app.bus import Command

LANES = ("Synths 1", "Synths 2", "Voices 1")


def ask(rig, kind, args=None, who="you"):
    return rig.desk.bus.submit(Command(kind, who, args or {}))


def wav(path, seconds):
    sr = 8000
    t = np.arange(int(seconds * sr)) / sr
    sf.write(str(path), (0.4 * np.sin(2 * np.pi * 110 * t)).astype("float32"), sr)
    return path


@pytest.fixture()
def coll(rig, tmp_path):
    """The rig with a Collage group of three lanes and a tray of two sounds (Pad: 2 s, Hit: 0.5 s)."""
    with rig.live.main_thread():
        rig.lanes = add_collage(rig.live.song, LANES)
    folder = config.rig().sets_dir / "collage" / rig.desk.settings.set_name
    folder.mkdir(parents=True)
    wav(folder / "pad.wav", 2.0)
    rig.hit = wav(tmp_path / "hit.wav", 0.5)
    rig.secret = wav(tmp_path / "secret.wav", 0.5)
    sounds = [
        {"id": "pad", "name": "Pad", "role": "Synths", "file": "pad.wav", "seconds": 2.0, "bars": 1, "source": "x"},
        {"id": "hit", "name": "Hit", "role": "Voices", "file": str(rig.hit)},
    ]
    (folder / "tray.json").write_text(json.dumps({"sounds": sounds}))
    rig.tempo = rig.live.song.tempo
    return rig


def clips(rig, index):
    return [(round(c.start_time, 6), c.name) for c in rig.live.song.tracks[index].arrangement_clips]


def beats(rig, seconds):
    return seconds * rig.tempo / 60.0


def test_read_sees_the_lanes_by_role_and_a_set_without_a_group_has_its_audio_tracks(rig):
    code, got = ask(rig, "collage.read")
    names = [x["name"] for x in got["lanes"]]
    assert code == 200 and got["has_collage"] and "kick" in names and not [n for n in names if n.startswith("mon ")]
    with rig.live.main_thread():
        lanes = add_collage(rig.live.song, LANES)
    code, got = ask(rig, "collage.read", who="agent")  # a read: an agent may
    assert code == 200 and got["has_collage"] and got["beats_per_bar"] == 4.0 and got["bars"] >= 1
    assert [(x["index"], x["name"], x["role"]) for x in got["lanes"] if x["index"] in lanes] == [
        (lanes[0], "Synths 1", "Synths"),
        (lanes[1], "Synths 2", "Synths"),
        (lanes[2], "Voices 1", "Voices"),
    ]


def test_the_tray_resolves_files_and_lengths_and_a_missing_tray_is_empty(rig, coll):
    code, got = ask(coll, "collage.tray")
    assert code == 200 and [s["id"] for s in got["sounds"]] == ["pad", "hit"]
    pad, hit = got["sounds"]
    assert pad["file"].endswith("/collage/HW002_121_pp_finish/pad.wav") and pad["seconds"] == 2.0
    assert hit["seconds"] == pytest.approx(0.5) and hit["role"] == "Voices"
    (config.rig().sets_dir / "collage" / coll.desk.settings.set_name / "tray.json").unlink()
    assert ask(coll, "collage.tray")[1]["sounds"] == []


def test_peaks_draw_tray_and_clip_files_and_nothing_else(coll):
    pad = ask(coll, "collage.tray")[1]["sounds"][0]["file"]
    code, got = ask(coll, "collage.peaks", {"file": pad, "n": 32}, who="agent")
    assert code == 200 and len(got["peaks"]) == 32
    for file in (str(coll.secret), "/etc/passwd", "../../pad.wav"):
        code, got = ask(coll, "collage.peaks", {"file": file})
        assert code == 403 and "tray" in got["error"], file
    # a clip's file is drawn too, once a clip plays it (here: a file that is not in the tray any more)
    ask(coll, "collage.add", {"track": coll.lanes[0], "sound": "hit", "at": 0.0})
    tray = config.rig().sets_dir / "collage" / coll.desk.settings.set_name / "tray.json"
    tray.write_text(json.dumps({"sounds": []}))
    assert ask(coll, "collage.peaks", {"file": str(coll.hit)})[0] == 200


def test_add_move_and_delete_change_lives_clips_and_refuse_an_overlap(coll):
    syn1, syn2, voices = coll.lanes
    code, got = ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 32.0})
    assert code == 200 and got["clip"]["name"] == "Pad" and got["clip"]["warping"] is False
    assert got["clip"]["end"] - got["clip"]["start"] == pytest.approx(beats(coll, 2.0))
    assert clips(coll, syn1) == [(32.0, "Pad")]
    # in the way: 409 with what is in the way, and nothing changed
    code, got = ask(coll, "collage.add", {"track": syn1, "sound": "hit", "at": 33.0})
    assert code == 409 and got["blocked"][0]["name"] == "Pad" and clips(coll, syn1) == [(32.0, "Pad")]
    # a smooth move along the lane
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 32.0, "to": 36.37})
    assert code == 200 and got["clip"]["start"] == pytest.approx(36.37) and len(clips(coll, syn1)) == 1
    # to another lane, refused where a clip lies, then free
    ask(coll, "collage.add", {"track": syn2, "sound": "hit", "at": 40.0})
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 36.37, "to": 39.0, "to_track": syn2})
    assert code == 409 and got["blocked"][0]["name"] == "Hit"
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 36.37, "to": 48.0, "to_track": syn2})
    assert code == 200 and got["clip"]["id"] == f"{syn2}@48"
    assert clips(coll, syn1) == [] and clips(coll, syn2) == [(40.0, "Hit"), (48.0, "Pad")]
    code, got = ask(coll, "collage.delete", {"track": syn2, "start": 40.0})
    assert code == 200 and got["clip"]["name"] == "Hit" and clips(coll, syn2) == [(48.0, "Pad")]
    # the rails: no such clip, no such sound, a monitor track
    assert ask(coll, "collage.delete", {"track": syn2, "start": 1.0})[0] == 400
    assert ask(coll, "collage.add", {"track": voices, "sound": "nope", "at": 0.0})[0] == 400
    mon = next(i for i, t in enumerate(coll.live.song.tracks) if t.name.startswith("mon "))
    code, got = ask(coll, "collage.add", {"track": mon, "sound": "pad", "at": 0.0})
    assert code == 400 and "not a collage lane" in got["error"]
    # the read has it all
    lanes = {x["index"]: x for x in ask(coll, "collage.read")[1]["lanes"]}
    assert [c["id"] for c in lanes[syn2]["clips"]] == [f"{syn2}@48"]


def test_an_agent_may_not_change_the_collage(coll):
    for kind, args in (
        ("collage.add", {"track": coll.lanes[0], "sound": "pad", "at": 0.0}),
        ("collage.move", {"track": coll.lanes[0], "start": 0.0, "to": 4.0}),
        ("collage.delete", {"track": coll.lanes[0], "start": 0.0}),
    ):
        code, _ = ask(coll, kind, args, who="agent")
        assert code == 403, kind
    assert clips(coll, coll.lanes[0]) == []


def test_each_change_is_a_history_row_that_undo_and_redo_take_back_and_forth(coll):
    syn1, syn2, _ = coll.lanes
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 0.0})
    hist = coll.desk.history.view()
    top = hist["entries"][-1]
    assert top["k"] == "collage" and top["what"] == "add" and top["words"] == "Placed Pad on Synths at bar 1.1"
    # moves of one clip by one hand soon after each other are one row; the words say where it is now
    ask(coll, "collage.move", {"track": syn1, "start": 0.0, "to": 32.0})
    ask(coll, "collage.move", {"track": syn1, "start": 32.0, "to": 33.0})
    entries = coll.desk.history.view()["entries"]
    assert entries[-1]["count"] == 2 and entries[-1]["words"] == "Moved Synths clip to bar 9.2"
    assert len([e for e in entries if e["k"] == "collage"]) == 2
    ask(coll, "collage.move", {"track": syn1, "start": 33.0, "to": 64.0, "to_track": syn2})
    top = coll.desk.history.view()["entries"][-1]  # onto another lane, still the same run
    assert top["words"] == "Moved Synths clip to bar 17.1 on Synths 2" and top["count"] == 3
    # undo the run of moves, then the add
    assert ask(coll, "history.undo")[0] == 200
    assert clips(coll, syn1) == [(0.0, "Pad")] and clips(coll, syn2) == []
    assert ask(coll, "history.undo")[0] == 200
    assert clips(coll, syn1) == []
    # and redo all the way
    for _ in range(2):
        assert ask(coll, "history.redo")[0] == 200
    assert clips(coll, syn1) == [] and clips(coll, syn2) == [(64.0, "Pad")]
    # going back to before the first row takes them all back as one step, and one undo reverses that
    first = next(e["id"] for e in coll.desk.history.view()["entries"] if e["k"] == "collage")
    assert ask(coll, "history.back", {"entry": first})[0] == 200
    assert clips(coll, syn1) == [] and clips(coll, syn2) == []
    assert ask(coll, "history.undo")[0] == 200
    assert clips(coll, syn2) == [(64.0, "Pad")]


# ---- the clip sheet: slice, fade, reverse, gain, split, copy, a lane of its own -------------------------------------


def lane_clips(rig, index):
    return [(round(c.start_time, 4), round(c.end_time, 4), c.file_path) for c in _lane(rig, index).arrangement_clips]


def _lane(rig, index):
    return rig.live.song.tracks[index]


def read_clip(rig, index, start):
    lanes = {x["index"]: x for x in ask(rig, "collage.read")[1]["lanes"]}
    return next(c for c in lanes[index]["clips"] if abs(c["start"] - start) < 1e-6)


def clips_folder(rig):
    return config.rig().sets_dir / "collage" / rig.desk.settings.set_name / "clips"


def test_read_gives_each_clip_its_edit_and_gain_and_the_moves_table(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    code, got = ask(coll, "collage.read", who="agent")
    assert code == 200
    lane = next(x for x in got["lanes"] if x["index"] == syn1)
    clip = lane["clips"][0]
    pad = ask(coll, "collage.tray")[1]["sounds"][0]["file"]
    assert clip["edit"] == {
        "source": pad,
        "in": 0.0,
        "out": 2.0,
        "fade_in": 0.0,
        "fade_out": 0.0,
        "reversed": False,
        "source_seconds": 2.0,
    }
    assert clip["gain_db"] == 0.0 and lane["fx"] == {} and "devices" not in lane
    assert [m["id"] for m in got["moves"]] == ["reverb", "delay", "filter", "eq", "pump", "drive", "transients"]
    assert got["moves"][3]["bipolar"] and got["moves"][3]["off"] == 50.0


def test_edit_slices_fades_and_reverses_through_a_prepared_file_and_keeps_the_sound_in_place(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    pad = ask(coll, "collage.tray")[1]["sounds"][0]["file"]
    calls = len(coll.desk.bus.log)
    # the left edge moves in by half a second: the clip starts as much later, and plays a file of its own
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "in": 0.5, "fade_in": 0.25})
    assert code == 200, got
    clip = got["clip"]
    assert clip["start"] == pytest.approx(8.0 + beats(coll, 0.5)) and clip["end"] == pytest.approx(
        8.0 + beats(coll, 2.0)
    )
    assert clip["name"] == "Pad" and clip["warping"] is False and clip["loop_start"] == 0.0
    file = clips_folder(coll) / (clip["file"].rsplit("/", 1)[1])
    assert file.is_file() and file.with_suffix(".json").is_file() and sf.info(str(file)).duration == pytest.approx(1.5)
    assert clip["edit"] == {
        "source": pad,
        "in": 0.5,
        "out": 2.0,
        "fade_in": 0.25,
        "fade_out": 0.0,
        "reversed": False,
        "source_seconds": 2.0,
    }
    assert read_clip(coll, syn1, clip["start"])["edit"] == clip["edit"]  # the file's name says how it was cut
    assert len(coll.desk.bus.log) == calls + 2
    # the source of an edited clip may be drawn, though the tray no longer lists it; nothing else
    tray = config.rig().sets_dir / "collage" / coll.desk.settings.set_name / "tray.json"
    tray.write_text(json.dumps({"sounds": []}))
    assert ask(coll, "collage.peaks", {"file": pad})[0] == 200
    assert ask(coll, "collage.peaks", {"file": clip["file"]})[0] == 200
    for other in (str(coll.secret), str(file.with_suffix(".json")), str(clips_folder(coll) / "../../../secret.wav")):
        assert ask(coll, "collage.peaks", {"file": other})[0] == 403, other
    # the same cut again is the same file (cut once); a different one is another file
    start = clip["start"]
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": start, "out": 1.5, "fade_out": 0.5})
    assert code == 200 and got["clip"]["start"] == pytest.approx(start)  # the right edge: the clip stays
    assert got["clip"]["end"] == pytest.approx(8.0 + beats(coll, 1.5))
    assert len(list(clips_folder(coll).glob("*.wav"))) == 2
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": start, "out": 2.0, "fade_out": 0.0})
    assert code == 200 and got["clip"]["file"] == clip["file"] and len(list(clips_folder(coll).glob("*.wav"))) == 2
    # reversed: the same place and length, another file; then the end moves in, which is the left edge now
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": start, "reversed": True})
    assert code == 200 and got["clip"]["start"] == pytest.approx(start) and got["clip"]["edit"]["reversed"] is True
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": start, "out": 1.5})
    assert code == 200 and got["clip"]["start"] == pytest.approx(start + beats(coll, 0.5))
    start = got["clip"]["start"]
    # forwards again, then the whole sound: the clip plays the tray's own file again, and no clip was ever trimmed
    assert ask(coll, "collage.edit", {"track": syn1, "start": start, "reversed": False})[0] == 200
    whole = {"in": 0.0, "out": 2.0, "fade_in": 0.0, "fade_out": 0.0}
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": start, **whole})
    assert code == 200 and got["clip"]["file"] == pad
    assert got["clip"]["start"] == pytest.approx(start - beats(coll, 0.5))
    at = start - beats(coll, 0.5)
    assert lane_clips(coll, syn1) == [(round(at, 4), round(at + beats(coll, 2.0), 4), pad)]
    assert _lane(coll, syn1).arrangement_clips[0].loop_start == 0.0


def test_edit_sets_the_gain_alone_and_checks_its_numbers(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    pad = ask(coll, "collage.tray")[1]["sounds"][0]["file"]
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "gain_db": -3.0})
    assert code == 200 and got["clip"]["gain_db"] == pytest.approx(-3.0, abs=0.02) and got["clip"]["file"] == pad
    assert not clips_folder(coll).exists()  # no file was cut
    assert coll.desk.history.view()["entries"][-1]["words"] == "Synths clip to -3 dB"
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "gain_db": 6.0, "fade_out": 0.5})
    assert code == 200 and got["clip"]["gain_db"] == pytest.approx(6.0) and got["clip"]["edit"]["fade_out"] == 0.5
    for bad, words in (
        ({}, "needs one of"),
        ({"in": 1.5, "out": 1.0}, "at least"),
        ({"in": 1.0, "out": 1.01}, "at least"),
        ({"out": 9.0}, "past the end"),
        ({"fade_in": 1.5, "fade_out": 1.0}, "longer than the clip"),
        ({"fade_in": -1}, "from 0"),
        ({"in": "0"}, "from 0"),
        ({"reversed": 1}, "true or false"),
        ({"gain_db": 40}, "decibels"),
    ):
        code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, **bad})
        assert code == 400 and words in got["error"], (bad, got)
    assert ask(coll, "collage.edit", {"track": syn1, "start": 3.0, "gain_db": 0})[0] == 400  # no such clip
    mon = next(i for i, t in enumerate(coll.live.song.tracks) if t.name.startswith("mon "))
    assert ask(coll, "collage.edit", {"track": mon, "start": 0.0, "gain_db": 0})[0] == 400
    # an edit that changes nothing is no row
    rows = len(coll.desk.history.view()["entries"])
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "in": 0.0})
    assert code == 200 and got["entry"] is None and len(coll.desk.history.view()["entries"]) == rows


def test_a_longer_clip_that_would_lie_over_its_neighbour_is_refused(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "out": 1.0})
    assert code == 200
    ask(coll, "collage.add", {"track": syn1, "sound": "hit", "at": 8.0 + beats(coll, 1.0)})
    before = lane_clips(coll, syn1)
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "out": 2.0})
    assert code == 409 and got["blocked"][0]["name"] == "Hit" and lane_clips(coll, syn1) == before
    # a clip moved in Live since the page read it: the lanes are read again, and the edit finds it or says so
    with coll.live.main_thread():
        _lane(coll, syn1).arrangement_clips[0].name = "Renamed"
    assert ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "fade_in": 0.1})[0] == 200
    assert _lane(coll, syn1).arrangement_clips[0].name in ("Renamed", "Hit")


def test_a_split_live_left_half_done_gets_a_history_row_that_undo_puts_back(coll, monkeypatch):
    from zpkt.ableton_live import collage as live_collage

    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    before = clips(coll, syn1)
    real = live_collage.split

    def half(*args):
        did = real(*args)  # the lane did change in Live ...
        raise live_collage.HalfDone("Live refused a clip.", did["before"], did["after"])  # ... and Live said no

    monkeypatch.setattr(live_collage, "split", half)
    code, got = ask(coll, "collage.split", {"track": syn1, "start": 8.0, "at": 8.0 + beats(coll, 0.5)})
    assert code == 500 and got["half"] and "Undo puts Synths back" in got["error"], got
    assert clips(coll, syn1) != before
    assert ask(coll, "history.undo")[0] == 200 and clips(coll, syn1) == before


def test_split_cuts_a_clip_in_two_with_no_fade_at_the_cut(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "fade_in": 0.2, "fade_out": 0.3})
    at = 8.0 + beats(coll, 0.5)
    code, got = ask(coll, "collage.split", {"track": syn1, "start": 8.0, "at": at})
    assert code == 200, got
    left, right = (read_clip(coll, syn1, 8.0), read_clip(coll, syn1, at))
    assert (left["end"], right["end"]) == (pytest.approx(at), pytest.approx(8.0 + beats(coll, 2.0)))
    assert (left["edit"]["in"], left["edit"]["out"]) == (0.0, 0.5) and (right["edit"]["in"], right["edit"]["out"]) == (
        0.5,
        2.0,
    )
    assert (left["edit"]["fade_in"], left["edit"]["fade_out"]) == (0.2, 0.0)
    assert (right["edit"]["fade_in"], right["edit"]["fade_out"]) == (0.0, 0.3)
    assert got["clip"]["start"] == pytest.approx(at) and len(got["clips"]) == 2
    assert coll.desk.history.view()["entries"][-1]["words"].startswith("Split Synths clip at bar 3.")
    for bad in (8.0, at, 99.0):
        assert ask(coll, "collage.split", {"track": syn1, "start": 8.0, "at": bad})[0] == 400
    assert ask(coll, "history.undo")[0] == 200
    assert len(lane_clips(coll, syn1)) == 1 and read_clip(coll, syn1, 8.0)["edit"]["fade_out"] == 0.3
    # a reversed clip plays its source backwards: the left half is the source's later part
    ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "reversed": True, "fade_in": 0.0, "fade_out": 0.0})
    assert ask(coll, "collage.split", {"track": syn1, "start": 8.0, "at": at})[0] == 200
    left, right = (read_clip(coll, syn1, 8.0), read_clip(coll, syn1, at))
    assert (left["edit"]["in"], left["edit"]["out"]) == (1.5, 2.0) and (right["edit"]["in"], right["edit"]["out"]) == (
        0.0,
        1.5,
    )


def test_duplicate_copies_right_after_and_own_lane_moves_to_an_empty_lane_of_the_role(coll):
    syn1, syn2, voices = coll.lanes
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    end = 8.0 + beats(coll, 2.0)
    code, got = ask(coll, "collage.duplicate", {"track": syn1, "start": 8.0})
    assert code == 200 and got["clip"]["start"] == pytest.approx(end) and len(lane_clips(coll, syn1)) == 2
    assert coll.desk.history.view()["entries"][-1]["words"] == "Duplicated Synths clip"
    code, got = ask(coll, "collage.duplicate", {"track": syn1, "start": 8.0})
    assert code == 409 and got["blocked"] and len(lane_clips(coll, syn1)) == 2
    assert ask(coll, "history.undo")[0] == 200 and len(lane_clips(coll, syn1)) == 1
    assert ask(coll, "history.redo")[0] == 200 and len(lane_clips(coll, syn1)) == 2
    # a lane of its own: the first empty lane of the role
    code, got = ask(coll, "collage.own_lane", {"track": syn1, "start": 8.0})
    assert code == 200 and got["lane"] == "Synths 2" and got["clip"]["id"] == f"{syn2}@8"
    assert coll.desk.history.view()["entries"][-1]["words"] == "Moved Synths clip to its own lane, Synths 2"
    code, got = ask(coll, "collage.own_lane", {"track": syn2, "start": 8.0})
    assert code == 200 and got["alone"] and got["entry"] is None  # alone already
    ask(coll, "collage.duplicate", {"track": syn2, "start": 8.0})
    code, got = ask(coll, "collage.own_lane", {"track": syn2, "start": 8.0})  # both Synths lanes hold clips now
    assert code == 409 and "none is empty" in got["error"] and len(lane_clips(coll, syn2)) == 2
    code, got = ask(coll, "collage.duplicate", {"track": syn2, "start": 8.0, "to_track": voices})
    assert code == 200 and got["clip"]["id"].startswith(f"{voices}@")


def test_edits_of_one_clip_are_one_row_and_undo_brings_the_old_file_back(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    pad = ask(coll, "collage.tray")[1]["sounds"][0]["file"]
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8.0, "in": 0.5})
    assert code == 200
    start = got["clip"]["start"]
    top = coll.desk.history.view()["entries"][-1]
    assert top["k"] == "collage" and top["what"] == "edit" and top["words"] == "Trimmed Synths clip"
    ask(coll, "collage.edit", {"track": syn1, "start": start, "fade_in": 0.25})
    ask(coll, "collage.edit", {"track": syn1, "start": start, "reversed": True})
    top = coll.desk.history.view()["entries"][-1]
    assert top["count"] == 3 and top["words"] == "Reversed Synths clip"
    assert len([e for e in coll.desk.history.view()["entries"] if e["k"] == "collage"]) == 2
    edited = lane_clips(coll, syn1)
    assert ask(coll, "history.undo")[0] == 200
    assert lane_clips(coll, syn1) == [(8.0, round(8.0 + beats(coll, 2.0), 4), pad)]
    assert ask(coll, "history.redo")[0] == 200
    assert lane_clips(coll, syn1) == edited and read_clip(coll, syn1, start)["edit"]["reversed"] is True
    words = []
    for args in ({"fade_out": 0.5}, {"fade_out": 0.0}, {"gain_db": 4.5}, {"reversed": False}):
        ask(coll, "collage.edit", {"track": syn1, "start": start, **args})
        words.append(coll.desk.history.view()["entries"][-1]["words"])
    assert words == [
        "Faded out Synths clip 0.50 s",
        "No fade out on Synths clip",
        "Synths clip to +4.5 dB",
        "Synths clip plays forwards again",
    ]


def test_an_agent_may_not_edit_the_collage(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    before = lane_clips(coll, syn1)
    for kind, args in (
        ("collage.edit", {"track": syn1, "start": 8.0, "gain_db": -3}),
        ("collage.split", {"track": syn1, "start": 8.0, "at": 9.0}),
        ("collage.duplicate", {"track": syn1, "start": 8.0}),
        ("collage.own_lane", {"track": syn1, "start": 8.0}),
        ("collage.fx", {"track": syn1, "move": "reverb", "amount": 40}),
    ):
        assert ask(coll, kind, args, who="agent")[0] == 403, kind
    assert lane_clips(coll, syn1) == before and [d.name for d in _lane(coll, syn1).devices] == []


# ---- effects: a move on a lane --------------------------------------------------------------------------------------


@pytest.fixture()
def no_waiting(monkeypatch):
    from zpkt.ableton_live import chain

    monkeypatch.setattr(chain.time, "sleep", lambda s: None)


def param(rig, index, device, name):
    dev = next(d for d in _lane(rig, index).devices if d.name == device)
    return next(p for p in dev.parameters if p.name == name)


def chain_of(rig, index):
    return [d.name for d in _lane(rig, index).devices]


def lane_fx(rig, index):
    return next(x for x in ask(rig, "collage.read")[1]["lanes"] if x["index"] == index)["fx"]


def test_fx_puts_a_stock_device_on_the_lane_sets_it_and_switches_it_off_at_zero(coll, no_waiting):
    syn1, syn2, _ = coll.lanes
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "reverb", "amount": 40})
    assert code == 200, got
    assert (
        got["fx"] == {"amount": 40.0, "character": "small", "on": True} and got["added"] and got["track"] == "Synths 1"
    )
    assert chain_of(coll, syn1) == ["Reverb"] and chain_of(coll, syn2) == []
    assert param(coll, syn1, "Reverb", "Dry/Wet").value == pytest.approx(0.28)
    assert param(coll, syn1, "Reverb", "Device On").value == 1.0
    top = coll.desk.history.view()["entries"][-1]
    assert top["k"] == "change" and top["why"] == "Reverb 40% on Synths 1" and top["who"] == "you"
    assert lane_fx(coll, syn1) == {"reverb": {"amount": 40.0, "character": "small", "on": True}}
    # the character, and the amount it keeps
    small = param(coll, syn1, "Reverb", "Decay Time").value
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "reverb", "amount": 40, "character": "big"})
    assert code == 200 and not got["added"] and param(coll, syn1, "Reverb", "Decay Time").value > small
    assert lane_fx(coll, syn1)["reverb"] == {"amount": 40.0, "character": "big", "on": True}
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "reverb", "amount": 70})  # no character: as it is
    assert code == 200 and got["fx"]["character"] == "big"
    # zero switches it off; it stays on the lane
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "reverb", "amount": 0})
    assert code == 200 and got["fx"]["on"] is False and chain_of(coll, syn1) == ["Reverb"]
    assert param(coll, syn1, "Reverb", "Device On").value == 0.0
    assert lane_fx(coll, syn1)["reverb"] == {"amount": 0.0, "character": "big", "on": False}
    assert coll.desk.history.view()["entries"][-1]["why"] == "Reverb off on Synths 1"
    # off on a lane that has no such device: nothing to do, no row, no device
    rows = len(coll.desk.history.view()["entries"])
    code, got = ask(coll, "collage.fx", {"track": syn2, "move": "drive", "amount": 0})
    assert code == 200 and got["entry"] is None and chain_of(coll, syn2) == []
    assert len(coll.desk.history.view()["entries"]) == rows


def test_fx_runs_are_one_row_and_one_undo_takes_values_and_the_device_back(coll, no_waiting):
    syn1 = coll.lanes[0]
    for amount in (20, 45, 60):
        assert ask(coll, "collage.fx", {"track": syn1, "move": "drive", "amount": amount})[0] == 200
    rows = [e for e in coll.desk.history.view()["entries"] if e["k"] == "change"]
    assert len(rows) == 1 and rows[0]["why"] == "Drive 60% on Synths 1" and rows[0]["count"] == 3
    drive = param(coll, syn1, "Saturator", "Drive")
    assert drive.value == pytest.approx(drive.min + (0.5 + 0.5 * 0.6) * (drive.max - drive.min))
    assert (
        ask(coll, "collage.fx", {"track": syn1, "move": "reverb", "amount": 30})[0] == 200
    )  # another move: its own row
    assert len([e for e in coll.desk.history.view()["entries"] if e["k"] == "change"]) == 2
    assert chain_of(coll, syn1) == ["Saturator", "Reverb"]
    assert ask(coll, "history.undo")[0] == 200 and chain_of(coll, syn1) == ["Saturator"]
    assert ask(coll, "history.undo")[0] == 200 and chain_of(coll, syn1) == []
    assert ask(coll, "history.redo")[0] == 200 and chain_of(coll, syn1) == ["Saturator"]
    assert param(coll, syn1, "Saturator", "Drive").value == pytest.approx(drive.min + 0.8 * (drive.max - drive.min))
    assert lane_fx(coll, syn1)["drive"] == {"amount": 60.0, "character": "soft", "on": True}


def test_every_move_lands_in_the_tables_order_with_reverb_and_delay_last(coll, no_waiting):
    syn1 = coll.lanes[0]
    for move, amount in (
        ("delay", 50),
        ("reverb", 30),
        ("transients", 80),
        ("filter", 40),
        ("pump", 60),
        ("eq", 70),
        ("drive", 10),
    ):
        code, got = ask(coll, "collage.fx", {"track": syn1, "move": move, "amount": amount})
        assert code == 200, (move, got)
    assert chain_of(coll, syn1) == [
        "Auto Filter",
        "Channel EQ",
        "Auto Pan-Tremolo",
        "Saturator",
        "Drum Buss",
        "Reverb",
        "Echo",
    ]
    fx = lane_fx(coll, syn1)
    assert {k: v["amount"] for k, v in fx.items()} == {
        "reverb": 30.0,
        "delay": 50.0,
        "filter": 40.0,
        "eq": 70.0,
        "pump": 60.0,
        "drive": 10.0,
        "transients": 80.0,
    }
    assert all(v["on"] for v in fx.values())
    assert {k: v["character"] for k, v in fx.items()} == {
        "reverb": "small",
        "delay": "8",
        "filter": "lp",
        "eq": "low",
        "pump": "4",
        "drive": "soft",
        "transients": None,
    }
    assert param(coll, syn1, "Echo", "Feedback").value == pytest.approx(0.275)
    assert param(coll, syn1, "Channel EQ", "Low Gain").value == pytest.approx(6.0)  # +40 % of a 15 dB band
    assert param(coll, syn1, "Auto Pan-Tremolo", "LFO Phase").value == 0.0
    assert str(param(coll, syn1, "Auto Pan-Tremolo", "Mode")) == "Tremolo"
    assert param(coll, syn1, "Auto Pan-Tremolo", "LFO Synced").value == 12.0
    assert coll.desk.history.view()["entries"][-2]["why"] == "EQ low +40% on Synths 1"
    # characters: the filter turns over, the EQ band moves and the old band is flat again, the delay's time
    for move, char in (("filter", "hp"), ("eq", "high"), ("delay", "8d"), ("pump", "8"), ("drive", "hard")):
        code, got = ask(
            coll, "collage.fx", {"track": syn1, "move": move, "amount": fx[move]["amount"], "character": char}
        )
        assert code == 200 and got["fx"]["character"] == char, (move, got)
    assert {
        k: v["character"] for k, v in lane_fx(coll, syn1).items() if k in ("filter", "eq", "delay", "pump", "drive")
    } == {
        "filter": "hp",
        "eq": "high",
        "delay": "8d",
        "pump": "8",
        "drive": "hard",
    }
    assert param(coll, syn1, "Channel EQ", "Low Gain").value == 0.0
    assert param(coll, syn1, "Channel EQ", "High Gain").value == pytest.approx(6.0)
    assert str(param(coll, syn1, "Echo", "L Sync Mode")) == "Dotted"
    assert param(coll, syn1, "Echo", "R Synced").value == -3.0
    assert param(coll, syn1, "Auto Pan-Tremolo", "LFO Synced").value == 15.0
    # a move that goes both ways is off in the middle
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "transients", "amount": 50})
    assert code == 200 and got["fx"]["on"] is False and param(coll, syn1, "Drum Buss", "Transients").value == 0.0


def test_fx_checks_its_arguments_and_names_a_parameter_live_does_not_have(coll, no_waiting, monkeypatch):
    from zpkt.app import collage_moves

    syn1 = coll.lanes[0]
    mon = next(i for i, t in enumerate(coll.live.song.tracks) if t.name.startswith("mon "))
    for args, words in (
        ({"track": syn1, "move": "shimmer", "amount": 10}, "one of reverb"),
        ({"track": syn1, "move": "reverb", "amount": 101}, "0 to 100"),
        ({"track": syn1, "move": "reverb", "amount": "4"}, "0 to 100"),
        ({"track": syn1, "move": "reverb", "amount": 10, "character": "huge"}, "small, big"),
        ({"track": mon, "move": "reverb", "amount": 10}, "not a collage lane"),
    ):
        code, got = ask(coll, "collage.fx", args)
        assert code == 400 and words in got["error"], (args, got)
    assert chain_of(coll, syn1) == []
    # a wrong name in the table: a plain sentence that names it and what the device has; the device it added can be undone
    wrong = {**collage_moves.BY_ID["drive"], "amount": [{"param": "Drve", "lo": 0.5, "hi": 1.0}]}
    monkeypatch.setitem(collage_moves.BY_ID, "drive", wrong)
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "drive", "amount": 30})
    assert code == 422 and 'no parameter "Drve"' in got["error"] and "Dry/Wet" in got["error"] and got["added"]
    assert "collage_moves.py" in got["error"]
    assert chain_of(coll, syn1) == ["Saturator"] and param(coll, syn1, "Saturator", "Drive").value == 0.0
    assert ask(coll, "history.undo")[0] == 200 and chain_of(coll, syn1) == []
    # a wrong item of a list
    wrong = {
        **collage_moves.BY_ID["drive"],
        "characters": [{"id": "soft", "name": "Soft", "set": [{"param": "Type", "item": "Gentle"}]}],
    }
    monkeypatch.setitem(collage_moves.BY_ID, "drive", wrong)
    code, got = ask(coll, "collage.fx", {"track": syn1, "move": "drive", "amount": 30})
    assert code == 422 and 'no "Gentle" in "Type"' in got["error"] and "Soft Sine" in got["error"]
    # two tracks of one name: the values go by track name, so the move says so and changes nothing
    with coll.live.main_thread():
        _lane(coll, coll.lanes[1]).name = "Voices 1"
    code, got = ask(coll, "collage.fx", {"track": coll.lanes[2], "move": "reverb", "amount": 30})
    assert code == 400 and 'named "Voices 1"' in got["error"] and chain_of(coll, coll.lanes[2]) == []


# ---- warp and the metronome -----------------------------------------------------------------------------------------


def test_warp_sets_the_sounds_tempo_so_the_clip_is_that_long_and_undo_takes_it_back(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 0})  # 2 s
    was = read_clip(coll, syn1, 0)
    assert was["warping"] is False and was["bpm"] is None and was["seconds"] == pytest.approx(2.0)
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "bpm": 90})
    assert code == 200, got
    clip = read_clip(coll, syn1, 0)
    assert clip["warping"] is True and clip["bpm"] == pytest.approx(90.0) and clip["end"] == pytest.approx(3.0)
    top = coll.desk.history.view()["entries"][-1]
    assert top["k"] == "collage" and top["words"] == "Warped Synths clip as 90.0 BPM"
    # twice the tempo: twice as long; a stretch to a number of beats; the mode
    assert ask(coll, "collage.warp", {"track": syn1, "start": 0, "times": 2})[0] == 200
    assert read_clip(coll, syn1, 0)["end"] == pytest.approx(6.0)
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "beats": 5, "mode": "complex"})
    assert code == 200 and got["clip"]["bpm"] == pytest.approx(150.0) and got["clip"]["warp_mode"] == "complex"
    assert read_clip(coll, syn1, 0)["end"] == pytest.approx(5.0)
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "mode": "tones"})
    assert code == 200 and got["clip"]["warp_mode"] == "tones" and got["clip"]["end"] == pytest.approx(5.0)
    assert coll.desk.history.view()["entries"][-1]["words"] == "Warp mode tones on Synths clip"
    # undo and redo bring the warp back and forth
    assert ask(coll, "history.undo")[0] == 200 and read_clip(coll, syn1, 0)["warp_mode"] == "complex"
    assert ask(coll, "history.undo")[0] == 200 and read_clip(coll, syn1, 0)["end"] == pytest.approx(6.0)
    assert ask(coll, "history.redo")[0] == 200 and read_clip(coll, syn1, 0)["bpm"] == pytest.approx(150.0)
    # off: the file as it is, at the song's tempo
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "on": False})
    assert code == 200 and got["clip"]["warping"] is False and got["clip"]["end"] == pytest.approx(beats(coll, 2.0))
    assert coll.desk.history.view()["entries"][-1]["words"] == "Unwarped Synths clip"
    # on alone: warped, and it plays as before
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "on": True})
    assert code == 200 and got["clip"]["warping"] is True and got["clip"]["bpm"] == pytest.approx(coll.tempo)
    assert got["clip"]["end"] == pytest.approx(beats(coll, 2.0))


def test_a_warped_clip_is_sliced_and_split_at_its_own_tempo_and_stays_warped(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8})
    assert ask(coll, "collage.warp", {"track": syn1, "start": 8, "bpm": 180, "mode": "complex"})[0] == 200  # 6 beats
    code, got = ask(coll, "collage.edit", {"track": syn1, "start": 8, "in": 0.5})
    assert code == 200, got
    clip = read_clip(coll, syn1, 9.5)  # half a second of a 180 BPM sound is a beat and a half
    assert clip["warping"] is True and clip["bpm"] == pytest.approx(180.0) and clip["warp_mode"] == "complex"
    assert clip["end"] == pytest.approx(14.0) and clip["edit"]["in"] == 0.5
    code, got = ask(coll, "collage.split", {"track": syn1, "start": 9.5, "at": 11.0})
    assert code == 200, got
    left, right = read_clip(coll, syn1, 9.5), read_clip(coll, syn1, 11.0)
    assert left["end"] == pytest.approx(11.0) and right["end"] == pytest.approx(14.0)
    assert left["edit"]["out"] == pytest.approx(1.0) and right["edit"]["in"] == pytest.approx(1.0)
    assert left["bpm"] == pytest.approx(180.0) and right["warp_mode"] == "complex"
    assert ask(coll, "history.undo")[0] == 200
    back = read_clip(coll, syn1, 9.5)
    assert back["end"] == pytest.approx(14.0) and back["bpm"] == pytest.approx(180.0)


def test_warp_refuses_a_stretch_over_a_neighbour_and_checks_its_arguments(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 0})
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8})
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "beats": 9})
    assert code == 409 and got["blocked"][0]["start"] == 8.0
    assert read_clip(coll, syn1, 0)["warping"] is False
    for args, words in (
        ({}, "one of 'on'"),
        ({"bpm": 5}, "'bpm' is the sound's tempo"),
        ({"bpm": 100, "beats": 4}, "one of 'bpm', 'beats' or 'times'"),
        ({"on": False, "bpm": 100}, "takes the warp off"),
        ({"mode": "granular"}, "'mode' is one of beats"),
        ({"times": 0}, "above 0"),
        ({"on": "yes"}, "true or false"),
    ):
        code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, **args})
        assert code == 400 and words in got["error"], (args, got)
    assert ask(coll, "collage.warp", {"track": syn1, "start": 3, "bpm": 100})[0] == 400  # no clip there
    assert ask(coll, "collage.warp", {"track": syn1, "start": 0, "bpm": 100}, who="agent")[0] == 403


def test_auto_takes_the_estimate_at_the_octave_closest_to_the_song(coll, monkeypatch):
    from zpkt.app import collage_commands

    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 0})
    asked = []

    def estimate(file):
        asked.append(file)
        return {"bpm": coll.tempo * 0.55, "pulse": 0.04}

    monkeypatch.setattr(collage_commands, "sound_tempo", estimate)
    code, got = ask(coll, "collage.warp", {"track": syn1, "start": 0, "bpm": "auto"})
    assert code == 200, got
    assert got["auto"] == {"bpm": pytest.approx(coll.tempo * 1.1, abs=0.01), "pulse": 0.04, "sure": False}
    assert got["clip"]["bpm"] == pytest.approx(coll.tempo * 1.1, abs=0.01) and asked[0].endswith("pad.wav")
    assert collage_commands.near(300.0, 150.0) == 150.0 and collage_commands.near(110.0, 150.0) == 110.0
    assert collage_commands.near(100.0, 150.0) == 200.0


def test_the_estimate_reads_a_click_tracks_tempo(tmp_path):
    from zpkt.app import collage_commands

    sr, bpm = 22050, 120.0
    x = np.zeros(int(sr * 12.0), dtype="float32")
    for k in range(int(12.0 * bpm / 60.0)):
        at = int(k * 60.0 / bpm * sr)
        x[at : at + 200] = 0.8 * np.hanning(200)
    path = tmp_path / "click.wav"
    sf.write(str(path), x, sr)
    got = collage_commands.sound_tempo(str(path))
    assert collage_commands.near(got["bpm"], bpm) == pytest.approx(bpm, abs=1.5) and got["pulse"] > 0.1


def test_the_metronome_is_lives_and_the_read_says_how_it_stands(coll):
    assert ask(coll, "collage.read")[1]["metronome"] is False
    code, got = ask(coll, "collage.metronome", {"on": True})
    assert code == 200 and got["metronome"] is True and coll.live.song.metronome is True
    assert ask(coll, "collage.read")[1]["metronome"] is True
    assert ask(coll, "collage.metronome", {"on": False})[1]["metronome"] is False
    assert ask(coll, "collage.metronome", {})[0] == 400
    assert ask(coll, "collage.metronome", {"on": True}, who="agent")[0] == 403


def test_a_clip_may_not_start_far_past_the_songs_end(coll):
    """Room to grow the song (ROOM_BARS past its end), never a clip a thousand bars out (monkey run, 8 December 2026)."""
    from zpkt.app import collage_commands, deskstate

    syn1 = coll.lanes[0]
    facts = deskstate.song_facts(coll.desk.snapshot())
    assert facts["bars"], "the fake song has a length"
    per, last = facts["beats_per_bar"], facts["bars"] + collage_commands.ROOM_BARS
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 0.0})
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 0.0, "to": 5000.0})
    assert code == 400 and "past the song's end" in got["error"] and clips(coll, syn1) == [(0.0, "Pad")]
    assert ask(coll, "collage.add", {"track": syn1, "sound": "hit", "at": last * per})[0] == 400
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 0.0, "to": (last - 1) * per})
    assert code == 200, got


def test_a_moves_piece_may_start_at_bar_101_of_a_short_song(coll):
    """Moves puts its piece far behind the song. The limit above refused its first sound from 8 December 2026 on."""
    from zpkt.app import deskstate

    syn1 = coll.lanes[0]
    facts = deskstate.song_facts(coll.desk.snapshot())
    per = facts["beats_per_bar"]
    assert facts["bars"] < 85  # so bar 101 is past the room to grow
    sound = {"track": syn1, "sound": "hit", "piece": True}
    assert ask(coll, "collage.add", {**sound, "at": 1000 * per})[0] == 400  # still not a thousand bars out
    code, got = ask(coll, "collage.add", {**sound, "at": 100 * per})
    assert code == 200, got
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 100 * per, "to": 104 * per, "piece": True})
    assert code == 200, got


def test_a_move_to_where_the_clip_is_makes_no_row_and_a_negative_beat_says_so(coll):
    syn1 = coll.lanes[0]
    ask(coll, "collage.add", {"track": syn1, "sound": "pad", "at": 8.0})
    n = len(coll.desk.history.entries)
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 8.0, "to": 8.0})
    assert code == 200 and got["entry"] is None and len(coll.desk.history.entries) == n
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 8.0, "to": -8})
    assert code == 400 and got["error"] == "'to' is -8: a beat from 0, the song's start"
    code, got = ask(coll, "collage.move", {"track": syn1, "start": 8.0})
    assert code == 400 and "needs 'to'" in got["error"]
