"""Collage on the bus: the collage's commands (zpkt.app.collage_commands) on FakeLive. Lanes are the audio tracks of
a Collage group; the tray is a file in the song's collage folder; a clip that would lie over another is refused;
every change is one History row that undo and redo take back and forth; an agent may read and not change."""

from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf

from zpkt.app.bus import Command
from zpkt.live import config
from zpkt.live.testing.sets import add_collage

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


def test_read_sees_the_lanes_by_role_and_a_set_without_a_group_has_none(rig):
    code, got = ask(rig, "collage.read")
    assert code == 200 and got["has_collage"] is False and got["lanes"] == []
    with rig.live.main_thread():
        lanes = add_collage(rig.live.song, LANES)
    code, got = ask(rig, "collage.read", who="agent")  # a read: an agent may
    assert code == 200 and got["has_collage"] and got["beats_per_bar"] == 4.0 and got["bars"] >= 1
    assert [(x["index"], x["name"], x["role"]) for x in got["lanes"]] == [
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
    # the rails: no such clip, no such sound, a track outside the group, a monitor track
    assert ask(coll, "collage.delete", {"track": syn2, "start": 1.0})[0] == 400
    assert ask(coll, "collage.add", {"track": voices, "sound": "nope", "at": 0.0})[0] == 400
    kick = next(i for i, t in enumerate(coll.live.song.tracks) if t.name == "kick")
    mon = next(i for i, t in enumerate(coll.live.song.tracks) if t.name.startswith("mon "))
    for track in (kick, mon):
        code, got = ask(coll, "collage.add", {"track": track, "sound": "pad", "at": 0.0})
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
