"""Every kind of thing a History row can hold goes back and forward the same three ways: undo, redo, and "Go back" to
before it (which one undo reverses). One table of kinds, so a new kind is tested by adding its line."""

from __future__ import annotations

import json
import queue

import numpy as np
import pytest
import soundfile as sf

from tests.app.conftest import wait_for
from zpkt.ableton_live import chain, steps
from zpkt.ableton_live.testing.sets import add_collage
from zpkt.app import history, undo
from zpkt.app.bus import Command

VOL = "Kick bus/volume"
BEAT = {"bars": 1, "steps_per_bar": 16, "rows": [{"pitch": 36, "name": "Kick", "steps": [100, 0, 0, 0] * 4}]}


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(chain.time, "sleep", lambda s: None)
    monkeypatch.setattr(steps.time, "sleep", lambda s: None)


def ask(rig, kind, args=None, who="you"):
    """Run a command, and wait until Live's report of the fader it wrote is in: a person's next tap comes later."""
    code, reply = rig.desk.bus.submit(Command(kind, who, args or {}))
    assert code == 200, (kind, reply)
    wait_for(lambda: not rig.desk.history.awaiting(VOL))
    return reply


@pytest.fixture()
def song(rig, tmp_path):
    """The rig with a collage lane and a drum track, and its checkpoints and set-up rows behind it."""
    ask(rig, "steps.new_track", {"name": "Drums", "kit": "909 Core Kit"})  # first: it moves the lanes along
    pad = tmp_path / "pad.wav"
    sf.write(str(pad), np.zeros(16000, dtype="float32"), 8000)
    with rig.live.main_thread():
        rig.lane = add_collage(rig.live.song, ("Synths 1",))[0]
        clip = rig.live.song.tracks[rig.lane].create_audio_clip(str(pad), 0.0)
        clip.name = "Pad"
    return rig


def whole(rig):
    """What the rows below can change, as Live and the timeline's file have it."""
    tracks = {t.name: t for t in rig.live.song.tracks}
    drums, lane = tracks["Drums"], rig.live.song.tracks[rig.lane]
    return json.loads(
        json.dumps(
            {
                "volume": round(rig.track("Kick bus").mixer_device.volume.value, 6),
                "chain": [d.name for d in rig.track("Kick bus").devices],
                "lane": [[round(c.start_time, 4), c.name] for c in lane.arrangement_clips],
                "fx": {d.name: [round(p.value, 4) for p in d.parameters] for d in lane.devices},
                "drums": [
                    [c.start_time, c.end_time, len(c.get_notes_extended(0, 128, 0, 1024))]
                    for c in drums.arrangement_clips
                ],
                "line": ask(rig, "line.read")["state"],
            }
        )
    )


KINDS = {
    "a value": ("mix.set", lambda rig: {"writes": [[VOL, 0.3]]}),
    "a batch with a device": (
        "live.change",
        lambda rig: {
            "why": "warmer",
            "steps": [{"add": "Saturator", "track": "Kick bus", "at": 0}, {"set": VOL, "to": 0.4}],
        },
    ),
    "a step pattern": ("steps.write", lambda rig: {"track": "Drums", "bar": 2, "pattern": BEAT}),
    "a collage clip": ("collage.move", lambda rig: {"track": rig.lane, "start": 0.0, "to": 16.0}),
    "a lane's effect": ("collage.fx", lambda rig: {"track": rig.lane, "move": "reverb", "amount": 40}),
    "the timeline": ("line.apply", lambda rig: {"actions": [{"do": "mark", "bars": [17, 32], "label": "break"}]}),
}


def make(rig, name):
    kind, args = KINDS[name]
    ask(rig, kind, args(rig))
    return next(e["id"] for e in reversed(rig.desk.history.entries) if e["k"] != "checkpoint")


@pytest.mark.parametrize("name", list(KINDS))
def test_a_row_goes_back_forward_and_back_to_before_it(song, name):
    before = whole(song)
    row = make(song, name)
    after = whole(song)
    assert after != before
    ask(song, "history.undo")
    assert whole(song) == before
    ask(song, "history.redo")
    assert whole(song) == after
    ask(song, "history.back", {"entry": row})
    assert whole(song) == before
    ask(song, "history.undo")  # one undo reverses the going back
    assert whole(song) == after


def test_going_back_past_one_of_every_kind_is_one_row_and_one_undo(song):
    before = whole(song)
    rows = [make(song, name) for name in KINDS]
    after = whole(song)
    count = len(song.desk.history.entries)
    ask(song, "history.back", {"entry": rows[0]})
    assert whole(song) == before and len(song.desk.history.entries) == count + 1
    ask(song, "history.undo")
    assert whole(song) == after
    for _ in KINDS:
        ask(song, "history.undo")
    assert whole(song) == before
    for _ in KINDS:
        ask(song, "history.redo")
    assert whole(song) == after


def told(rig, kind, args=None):
    """The kinds of message the pages get while a command runs."""
    q = rig.desk.subscribe(app=True)
    try:
        ask(rig, kind, args)
        got = []
        while True:
            try:
                got.append(q.get_nowait()["t"])
            except queue.Empty:
                return got
    finally:
        rig.desk.unsubscribe(q)


@pytest.mark.parametrize("name", ["a step pattern", "a collage clip", "a lane's effect"])
def test_the_pages_read_the_song_again_after_each_way_back(song, name):
    row = make(song, name)
    assert "arr" in told(song, "history.undo")
    assert "arr" in told(song, "history.redo")
    assert "arr" in told(song, "history.back", {"entry": row})
    assert "arr" in told(song, "history.undo")  # of the going back


def test_undo_and_going_back_both_name_a_device_that_is_not_there(song):
    ask(song, "live.change", {"why": "warmer", "steps": [{"add": "Saturator", "track": "Kick bus"}]})
    row = song.desk.history.entries[-1]["id"]
    with song.live.main_thread():
        song.track("Kick bus").delete_device(len(song.track("Kick bus").devices) - 1)  # by hand, in Live
    assert ask(song, "history.undo")["notes"] == ['"Kick bus" has no "Saturator" to take off']
    ask(song, "history.redo")
    with song.live.main_thread():
        song.track("Kick bus").delete_device(len(song.track("Kick bus").devices) - 1)
    assert ask(song, "history.back", {"entry": row})["notes"] == ['"Kick bus" has no "Saturator" to take off']


def test_a_new_kind_of_change_is_one_part_and_every_way_back_has_it(song, monkeypatch):
    """What zpkt.app.undo says a new kind needs: a row, a `Part` for the field that holds it, and its place in PARTS."""
    lamp = {"now": "off"}

    def back(rows):
        mine = [e["lamp"] for e in rows if e.get("lamp")]
        return {"from": mine[-1]["to"], "to": mine[0]["from"]} if mine else None

    def put(desk, entry, forward):
        lamp["now"] = entry["lamp"]["to" if forward else "from"]
        return ["the lamp is hot"]

    monkeypatch.setattr(undo, "PARTS", (*undo.PARTS, history.Part("lamp", back, put)))
    ids = []
    for was, now in (("off", "red"), ("red", "blue")):
        lamp["now"] = now
        ids.append(song.desk.history.keep("you", {"k": "lamp", "words": now, "lamp": {"from": was, "to": now}})["id"])
    assert song.desk.history.view()["undo"]["words"] == "blue"
    assert ask(song, "history.undo")["notes"] == ["the lamp is hot"] and lamp["now"] == "red"
    ask(song, "history.redo")
    assert lamp["now"] == "blue"
    ask(song, "history.back", {"entry": ids[0]})
    assert lamp["now"] == "off"
    ask(song, "history.undo")
    assert lamp["now"] == "blue"
