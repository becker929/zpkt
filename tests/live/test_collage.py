"""zpkt.live.collage on FakeLive: the lanes of a Collage group and their audio clips, added, moved within a lane and
across lanes, refused where another clip is in the way, deleted, snapshot and restored; peaks without Live."""

from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from zpkt.live import collage
from zpkt.live.testing import FakeLive, fake_set
from zpkt.live.testing.sets import add_collage

TEMPO = 120.0  # two beats a second
SYN, SYN2, DRUMS = 3, 4, 5  # after Kick, mon A and the Collage group


def wav(path, seconds: float = 2.0, sr: int = 8000):
    t = np.arange(int(seconds * sr)) / sr
    sf.write(str(path), (0.5 * np.sin(2 * np.pi * 220 * t)).astype("float32"), sr)
    return path


@pytest.fixture()
def live():
    song = fake_set({"tempo": TEMPO, "tracks": [{"name": "Kick"}, {"name": "mon A"}]})
    assert add_collage(song, ("Synths", "Synths 2", "Drums")) == [SYN, SYN2, DRUMS]
    with FakeLive(song) as live:
        yield live


def starts(live, index):
    return [(c.start_time, c.end_time) for c in live.song.tracks[index].arrangement_clips]


def test_read_finds_the_lanes_and_their_roles_and_nothing_outside_the_group(live):
    got = collage.read(live)
    assert got["has_collage"] and got["tempo"] == TEMPO and got["beats_per_bar"] == 4.0
    assert [(lane["index"], lane["name"], lane["role"]) for lane in got["lanes"]] == [
        (SYN, "Synths", "Synths"),
        (SYN2, "Synths 2", "Synths"),
        (DRUMS, "Drums", "Drums"),
    ]
    assert all(lane["clips"] == [] for lane in got["lanes"])
    assert collage.role_of("Bass warbles 2") == "Bass warbles" and collage.role_of("Fills") == "Fills"


def test_a_set_without_a_collage_group_has_no_lanes():
    with FakeLive(fake_set({"tracks": [{"name": "Kick"}]})) as live:
        got = collage.read(live)
    assert got["has_collage"] is False and got["lanes"] == []


def test_add_makes_an_unwarped_clip_named_after_the_sound_and_refuses_an_overlap(live, tmp_path):
    pad = wav(tmp_path / "pad.wav", 2.0)  # 4 beats at 120
    did = collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    assert did["clip"]["id"] == f"{SYN}@8" and did["clip"]["name"] == "Pad" and did["clip"]["warping"] is False
    assert (did["clip"]["start"], did["clip"]["end"]) == (8.0, 12.0)
    blocked = collage.add(live, SYN, pad, 10.0, 4.0, "Pad")
    assert "in the way" in blocked["error"] and blocked["blocked"][0]["start"] == 8.0
    assert starts(live, SYN) == [(8.0, 12.0)]  # nothing was cut
    assert "clip" in collage.add(live, SYN, pad, 12.00005, 4.0, "Pad")  # Live's float noise is no overlap
    with pytest.raises(ValueError, match="not a collage lane"):
        collage.add(live, 0, pad, 0.0, 4.0)  # Kick is outside the group
    with pytest.raises(ValueError, match="not a collage lane"):
        collage.add(live, 1, pad, 0.0, 4.0)  # a monitor track


def test_move_within_a_lane_lands_anywhere_and_keeps_the_clip(live, tmp_path):
    pad = wav(tmp_path / "pad.wav", 2.0)
    collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    clip = live.song.tracks[SYN].arrangement_clips[0]
    clip.gain, clip.muted = 0.3, True
    did = collage.move(live, SYN, 8.0, 9.37)  # smooth: overlaps where it was
    assert did["clip"]["start"] == pytest.approx(9.37) and did["clip"]["gain"] == pytest.approx(0.3)
    assert did["clip"]["muted"] is True and did["clip"]["name"] == "Pad"
    assert len(starts(live, SYN)) == 1
    collage.move(live, SYN, 9.37 + 1e-8, 4.0)  # matched within a millionth of a beat
    assert starts(live, SYN) == [(4.0, 8.0)]
    with pytest.raises(ValueError, match="no clip starts at beat 5"):
        collage.move(live, SYN, 5.0, 6.0)


def test_move_to_another_lane_keeps_the_clip_and_respects_other_clips(live, tmp_path):
    pad, hit = wav(tmp_path / "pad.wav", 2.0), wav(tmp_path / "hit.wav", 1.0)
    collage.add(live, SYN, pad, 0.0, 4.0, "Pad")
    collage.add(live, SYN2, hit, 16.0, 2.0, "Hit")
    clip = live.song.tracks[SYN].arrangement_clips[0]
    clip.loop_start, clip.gain, clip.color = 0.5, 0.25, 0xFF0000
    blocked = collage.move(live, SYN, 0.0, 15.0, SYN2)
    assert blocked["blocked"][0]["name"] == "Hit" and starts(live, SYN) == [(0.0, 4.0)]
    did = collage.move(live, SYN, 0.0, 20.0, SYN2)
    assert did["clip"]["id"] == f"{SYN2}@20" and did["clip"]["loop_start"] == 0.5
    assert did["clip"]["gain"] == 0.25 and did["clip"]["color"] == "#ff0000" and did["clip"]["warping"] is False
    assert starts(live, SYN) == [] and [s for s, _ in starts(live, SYN2)] == [16.0, 20.0]


def test_delete_snapshot_and_restore_put_lanes_back_exactly(live, tmp_path):
    pad = wav(tmp_path / "pad.wav", 2.0)
    collage.add(live, SYN, pad, 0.0, 4.0, "Pad")
    collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    live.song.tracks[SYN].arrangement_clips[0].loop_start = 0.25
    before = collage.snapshot(live, [SYN, SYN2, 0])
    assert [s["name"] for s in before] == ["Synths", "Synths 2"]  # Kick is no lane
    gone = collage.delete(live, SYN, 8.0)
    assert gone["start"] == 8.0
    collage.move(live, SYN, 0.0, 2.0, SYN2)
    after = collage.snapshot(live, [SYN, SYN2])
    assert collage.restore(live, before) == {"missing": []}
    assert starts(live, SYN) == [(0.0, 4.0), (8.0, 12.0)] and starts(live, SYN2) == []
    assert live.song.tracks[SYN].arrangement_clips[0].loop_start == 0.25  # duplicated back from where it went
    collage.restore(live, after)
    assert starts(live, SYN) == [] and starts(live, SYN2) == [(2.0, 6.0)]
    with live.main_thread():
        live.song.tracks[SYN2].name = "Gone"
    assert collage.restore(live, before)["missing"] == ["Synths 2"]


def test_peaks_are_min_max_pairs_kept_by_path_and_time(tmp_path):
    pad = wav(tmp_path / "pad.wav", 0.5)
    got = collage.peaks(pad, 16)
    assert len(got) == 16 and all(-0.51 < lo <= hi < 0.51 for lo, hi in got)
    assert collage.peaks(pad, 16) is got
    with pytest.raises(ValueError):
        collage.peaks(pad, 0)
