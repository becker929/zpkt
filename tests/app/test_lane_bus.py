"""The lane editor on the bus (zpkt.app.lane_commands) on FakeLive: a collage lane read as regions, split, dragged
apart, overlapped into a crossfade, given gain and fades; each put one History row that undo takes back; an older
page, a foreign sound and an agent are refused."""

from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf

from zpkt.app.bus import Command
from zpkt.ableton_live import config
from zpkt.ableton_live.testing.sets import add_collage


def ask(rig, kind, args=None, who="you"):
    return rig.desk.bus.submit(Command(kind, who, args or {}))


@pytest.fixture()
def one(rig, tmp_path):
    """A Collage group with one lane, holding a 2 s pad at beat 0."""
    with rig.live.main_thread():
        (rig.lane,) = add_collage(rig.live.song, ("Synths 1",))
    folder = config.rig().sets_dir / "collage" / rig.desk.settings.set_name
    folder.mkdir(parents=True)
    t = np.arange(2 * 8000) / 8000
    sf.write(str(folder / "pad.wav"), (0.4 * np.sin(2 * np.pi * 110 * t)).astype("float32"), 8000)
    (folder / "tray.json").write_text(json.dumps({"sounds": [{"id": "pad", "name": "Pad", "file": "pad.wav"}]}))
    assert ask(rig, "collage.add", {"track": rig.lane, "sound": "pad", "at": 0.0})[0] == 200
    rig.tempo = rig.live.song.tempo
    return rig


def live_clips(rig):
    return [
        (round(c.start_time, 4), c.file_path.rsplit("/", 1)[-1][:5])
        for c in rig.live.song.tracks[rig.lane].arrangement_clips
    ]


def read(rig):
    code, got = ask(rig, "lane.read", {"track": rig.lane}, who="agent")  # a read: an agent may
    assert code == 200, got
    return got


def put(rig, got, regions, who="you"):
    return ask(rig, "lane.put", {"track": rig.lane, "rev": got["rev"], "regions": regions}, who=who)


def test_split_drag_overlap_gain_and_undo(one):
    got = read(one)
    (pad,) = got["regions"]
    assert (
        pad["in"] == 0
        and pad["out"] == pytest.approx(2.0)
        and pad["at"] == 0
        and got["outlines"][pad["source"]]["peaks"]
    )
    b = one.tempo / 60  # beats a second
    # split under a playhead at 1 s
    left, right = {**pad, "out": 1.0}, {**pad, "in": 1.0, "at": 1.0 * b}
    code, did = put(one, got, [left, right])
    assert code == 200 and did["changed"] and did["words"].startswith("Split Pad"), did
    assert [s for s, _ in live_clips(one)] == [0.0, round(b, 4)]
    # drag the right half 4 beats on: silence between
    got = read(one)
    left, right = got["regions"]
    code, did = put(one, got, [left, {**right, "at": right["at"] + 4, "gain_db": 6.0, "fade_out": 0.25}])
    assert code == 200 and did["words"].startswith("Moved"), did
    got = read(one)
    assert [(r["at"], r["gain_db"], r["fade_out"]) for r in got["regions"]] == [
        (0.0, 0.0, 0.0),
        (pytest.approx(b + 4), 6.0, 0.25),
    ]
    # overlap: the right half slides back over the left one's end, half a second: three clips, a mix between
    left, right = got["regions"]
    code, did = put(one, got, [left, {**right, "at": 0.5 * b}])
    assert code == 200, did
    assert live_clips(one) == [(0.0, "lane-")]  # one clip of both, mixed
    got = read(one)
    assert [round(r["at"], 4) for r in got["regions"]] == [0.0, round(0.5 * b, 4)]
    assert got["regions"][1]["gain_db"] == 6.0
    # undo takes the overlap back to the drag, then to the split
    assert ask(one, "history.undo")[0] == 200
    assert [s for s, _ in live_clips(one)] == [0.0, round(b + 4, 4)]


def test_an_older_page_a_foreign_sound_and_an_agent_are_refused(one, tmp_path):
    got = read(one)
    (pad,) = got["regions"]
    assert put(one, {"rev": "old"}, [pad])[0] == 409
    other = tmp_path / "other.wav"
    sf.write(str(other), np.zeros(800, dtype="float32"), 8000)
    assert put(one, got, [{**pad, "source": str(other)}])[0] == 400
    assert put(one, got, [{**pad, "at": 3.0}], who="agent")[0] == 403
    code, did = put(one, got, [pad])
    assert code == 200 and did["changed"] is False
    mon = next(i for i, t in enumerate(one.live.song.tracks) if t.name.startswith("mon "))
    assert ask(one, "lane.read", {"track": mon})[0] == 400  # a monitor track is no lane


def test_an_agent_splits_a_lane_into_words_by_its_name_and_undo_puts_it_back(one, monkeypatch):
    from zpkt.audio import words

    said = {"text": "hey you", "seconds": 2.0, "file": "", "fresh": True,
            "words": [{"word": "Hey", "cut": 0.25, "end": 0.6}, {"word": "you", "cut": 1.2, "end": 1.7}]}  # fmt: skip
    monkeypatch.setattr(words, "find", lambda path, cache=None: {**said, "file": str(path)})
    code, did = ask(one, "lane.words", {"track": "synths 1"}, who="agent")
    assert code == 200 and did["changed"] and did["count"] == 2, did
    assert did["text"] == "hey you" and did["pieces"] == 5
    assert [w.split()[-1] for w in did["words"].split(", ")] == ["hey", "you"] and did["words"].startswith("bar 1.")
    got = read(one)
    assert [r["name"] for r in got["regions"]] == ["…", "hey", "…", "you", "…"]
    assert [(r["in"], r["out"]) for r in got["regions"]] == [
        (0.0, 0.25),
        (0.25, 0.6),
        (0.6, 1.2),
        (1.2, 1.7),
        (1.7, 2.0),
    ]
    b = one.tempo / 60
    assert [r["at"] for r in got["regions"]] == pytest.approx([0.0, 0.25 * b, 0.6 * b, 1.2 * b, 1.7 * b])
    known = one.desk.audio_log.readings(one.desk.settings.set_name, "pad.wav")
    assert known and known[-1]["detail"] == "words" and known[-1]["numbers"]["text"] == "hey you"
    # once more: nothing left to cut
    assert ask(one, "lane.words", {"track": "Synths 1"}, who="agent")[1]["changed"] is False
    assert ask(one, "history.undo", {})[0] == 200
    assert [r["name"] for r in read(one)["regions"]] == ["Pad"]
    assert ask(one, "lane.words", {"track": "Bass 9"}, who="agent")[0] == 400


def test_a_lane_live_left_half_written_gets_a_history_row_that_undo_puts_back(one, monkeypatch):
    """8 Dec 2026: Live refused a lane edit partway and cut a word's start, with no History row to undo it."""
    from zpkt.ableton_live import collage as live_collage

    got = read(one)
    (pad,) = got["regions"]
    before = live_clips(one)
    real = live_collage.put_lane

    def half(conn, index, pieces):
        did = real(conn, index, pieces)  # the lane did change in Live ...
        raise live_collage.HalfDone("Live refused a clip", did["before"], did["after"])  # ... and Live said no

    monkeypatch.setattr(live_collage, "put_lane", half)
    code, body = put(one, got, [{**pad, "out": 1.0}, {**pad, "in": 1.0, "at": pad["at"] + 3.0, "id": "b"}])
    assert code == 500 and body["half"] and "Undo puts" in body["error"], body
    assert live_clips(one) != before
    monkeypatch.setattr(live_collage, "put_lane", real)
    assert ask(one, "history.undo", {})[0] == 200 and live_clips(one) == before


def test_a_region_moved_far_past_the_songs_end_is_refused(one):
    got = read(one)
    (pad,) = got["regions"]
    code, out = put(one, got, [{**pad, "at": 10000.0}])
    assert code == 400 and "past the song's end" in out["error"] and live_clips(one) == [(0.0, "pad.w")]


def test_emptying_a_lane_says_so(one):
    from zpkt.app import lane_commands

    a = {"id": "a", "name": "Pad", "at": 0.0}
    b = {"id": "b", "name": "Hit", "at": 4.0}
    assert lane_commands.words("Synths", [a, b], [], 4.0) == "Emptied the Synths lane"
    assert lane_commands.words("Synths", [a, b], [b], 4.0) == "Removed Pad"
    c = {"id": "c", "name": "Ok", "at": 8.0}
    assert lane_commands.words("Synths", [a, b, c], [c], 4.0) == "Removed 2 clips from Synths"
