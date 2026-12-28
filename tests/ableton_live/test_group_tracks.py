"""Commands that look at every track's clips, in a set with a group track. Live refuses to list a group's arrangement
clips ("Main, Group and Return Tracks have no arrangement clips"), and the fake Live refuses the same way."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from zpkt.ableton_live import monitor_tracks, record, song, sweep
from zpkt.ableton_live.agent import audition
from zpkt.ableton_live.cli import app
from zpkt.ableton_live.testing import FakeLive, fake_set
from zpkt.ableton_live.transport import LiveError

SET = {
    "tracks": [
        {"name": "Bus", "type": "group"},
        {"name": "Keys", "type": "midi", "group": "Bus", "devices": ["Operator"]},
        {"name": "Loop", "clips": [{"start": 0.0, "length": 8.0, "file": "/fake/loop.wav"}]},
    ]
}


@pytest.fixture
def live():
    with FakeLive(fake_set(SET)) as fake:
        yield fake


def test_the_fake_refuses_a_groups_clips_as_live_does(live):
    with pytest.raises(LiveError, match="have no arrangement clips"):
        live.run("result = len(song.tracks[0].arrangement_clips)")


def test_audition_plays_and_takes_its_clip_away(live):
    assert audition(live, "Keys", [60], listen_s=0.0)["sound"] is False
    assert live.run("result = [len(t.arrangement_clips) for t in song.tracks[1:]]") == [0, 1]


def test_a_written_songs_clips_are_cleared(live):
    live.run(f"song.tracks[2].arrangement_clips[0].name = {song.CLIP + 'demo'!r}")
    song._clear(live, "demo")
    assert live.run("result = len(song.tracks[2].arrangement_clips)") == 0


def test_the_clean_up_after_a_bounce_reaches_the_tracks_after_the_group(live):
    record._cleanup_arrangement_clips(live, 3, [1])
    assert live.run("result = len(song.tracks[2].arrangement_clips)") == 0
    assert live.run("result = song.tracks[1].arm")


def test_the_monitor_tracks_are_listed(live):
    live.run(f"song.tracks[0].name = {monitor_tracks.PREFIX + 'bus'!r}")
    assert monitor_tracks.status(live) == []


def test_sweep_asks_live_which_audio_is_in_use(live, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(sweep, "sweep", lambda *a, **k: asked.append(k["in_use"]) or {"items": []})
    args = ["sweep", "--out", str(tmp_path), "--apply", "--json", "--port", str(live.serve())]
    res = CliRunner().invoke(app, args)
    assert res.exit_code == 0, res.output
    assert asked == [{"/fake/loop.wav"}]
