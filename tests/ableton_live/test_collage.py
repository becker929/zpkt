"""zpkt.ableton_live.collage on FakeLive: the lanes of a Collage group and their audio clips, added, moved within a lane and
across lanes, refused where another clip is in the way, deleted, snapshot and restored; peaks without Live."""

from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from zpkt.ableton_live import collage
from zpkt.ableton_live.testing import FakeLive, fake_set
from zpkt.ableton_live.testing.sets import add_collage

TEMPO = 120.0  # two beats a second
SYN, SYN2, DRUMS = 4, 5, 6  # after Kick (a group), mon A, Click and the Collage group


def wav(path, seconds: float = 2.0, sr: int = 8000):
    t = np.arange(int(seconds * sr)) / sr
    sf.write(str(path), (0.5 * np.sin(2 * np.pi * 220 * t)).astype("float32"), sr)
    return path


@pytest.fixture()
def live():
    song = fake_set(
        {"tempo": TEMPO, "tracks": [{"name": "Kick", "type": "group"}, {"name": "mon A"}, {"name": "Click"}]}
    )
    assert add_collage(song, ("Synths", "Synths 2", "Drums")) == [SYN, SYN2, DRUMS]
    with FakeLive(song) as live:
        yield live


def starts(live, index):
    return [(c.start_time, c.end_time) for c in live.song.tracks[index].arrangement_clips]


def test_read_finds_the_lanes_and_their_roles_and_no_group_monitor_or_special_track(live):
    got = collage.read(live)
    assert got["has_collage"] and got["tempo"] == TEMPO and got["beats_per_bar"] == 4.0
    assert [(lane["index"], lane["name"], lane["role"]) for lane in got["lanes"]] == [
        (SYN, "Synths", "Synths"),
        (SYN2, "Synths 2", "Synths"),
        (DRUMS, "Drums", "Drums"),
    ]
    assert all(lane["clips"] == [] for lane in got["lanes"])
    assert collage.role_of("Bass warbles 2") == "Bass warbles" and collage.role_of("Fills") == "Fills"


def test_collage_is_the_default_any_plain_audio_track_is_a_lane():
    tracks = [
        {"name": "Kick", "type": "midi"},
        {"name": "Voices 1 full"},
        {"name": "Premaster"},
        {"name": "click"},
        {"name": "Kick bus"},
    ]
    with FakeLive(fake_set({"tracks": tracks})) as live:
        got = collage.read(live)
    assert got["has_collage"] is True and [(x["name"], x["midi"]) for x in got["lanes"]] == [
        ("Kick", True),
        ("Voices 1 full", False),
    ]
    with FakeLive(fake_set({"tracks": [{"name": "Kick", "type": "group"}, {"name": "Main"}]})) as live:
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
        collage.add(live, 0, pad, 0.0, 4.0)  # Kick is a group
    with pytest.raises(ValueError, match="not a collage lane"):
        collage.add(live, 1, pad, 0.0, 4.0)  # a monitor track
    with pytest.raises(ValueError, match="not a collage lane"):
        collage.add(live, 2, pad, 0.0, 4.0)  # the Click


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
    # a hand-trimmed unwarped clip is as long as what is left of its file: 1.5 s is 3 beats at 120
    assert blocked["blocked"][0]["name"] == "Hit" and starts(live, SYN) == [(0.0, 3.0)]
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
    assert [s["name"] for s in before] == ["Synths", "Synths 2"]  # Kick (a group) is no lane
    gone = collage.delete(live, SYN, 8.0)
    assert gone["start"] == 8.0
    collage.move(live, SYN, 0.0, 2.0, SYN2)
    after = collage.snapshot(live, [SYN, SYN2])
    assert collage.restore(live, before) == {"missing": [], "lost": []}
    assert starts(live, SYN) == [(0.0, 3.5), (8.0, 12.0)] and starts(live, SYN2) == []
    assert live.song.tracks[SYN].arrangement_clips[0].loop_start == 0.25  # duplicated back from where it went
    collage.restore(live, after)
    assert starts(live, SYN) == [] and starts(live, SYN2) == [(2.0, 5.5)]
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


# ---- prepared files: what an edited clip plays --------------------------------------------------------------------


def ramp(path, seconds: float = 2.0, sr: int = 8000, subtype: str = "PCM_16"):
    """A file whose samples rise from 0 to 0.5: where a cut starts and ends can be read from it."""
    sf.write(str(path), np.linspace(0.0, 0.5, int(seconds * sr)), sr, subtype=subtype)
    return path


def test_prepare_cuts_reverses_and_fades_at_the_sources_rate_and_format_and_keeps_it_once(tmp_path):
    src, folder = ramp(tmp_path / "ramp.wav"), tmp_path / "clips"
    cut = collage.prepare(src, folder, 0.5, 1.5)
    data, sr = sf.read(str(cut))
    assert sr == 8000 and len(data) == 8000 and sf.info(str(cut)).subtype == "PCM_16"
    assert data[0] == pytest.approx(0.125, abs=1e-3) and data[-1] == pytest.approx(0.375, abs=1e-3)
    assert cut.parent == folder and len(cut.stem) == 40
    assert collage.edit_of(cut, folder) == {
        "source": str(src),
        "in": 0.5,
        "out": 1.5,
        "fade_in": 0.0,
        "fade_out": 0.0,
        "reversed": False,
        "source_seconds": 2.0,
    }
    stamp = cut.stat().st_mtime_ns
    assert collage.prepare(src, folder, 0.5, 1.5) == cut and cut.stat().st_mtime_ns == stamp  # cut once
    # reversed, with fades on what is heard: it starts silent at the source's later end
    faded = collage.prepare(src, folder, 0.5, 1.5, 0.25, 0.5, True)
    assert faded != cut
    data, _ = sf.read(str(faded))
    assert data[0] == 0.0 and abs(data[-1]) < 1e-3
    assert data[2000] == pytest.approx(0.375 - 0.25 * 2000 / 8000, abs=1e-3)  # past the fade in: the ramp, backwards
    assert data[1000] == pytest.approx(0.5 * (0.375 - 0.25 * 1000 / 8000), abs=1e-3)  # halfway up a raised cosine
    assert collage.edit_of(faded, folder)["reversed"] is True
    # a file outside the folder is its own source, whole
    assert collage.edit_of(src, folder) == {
        "source": str(src),
        "in": 0.0,
        "out": 2.0,
        "fade_in": 0.0,
        "fade_out": 0.0,
        "reversed": False,
        "source_seconds": 2.0,
    }
    assert collage.is_whole(collage.edit_of(src, folder)) and not collage.is_whole(collage.edit_of(cut, folder))
    ramp(tmp_path / "f.wav", subtype="FLOAT")
    assert sf.info(str(collage.prepare(tmp_path / "f.wav", folder, 0.0, 1.0))).subtype == "FLOAT"


@pytest.mark.parametrize(
    ("args", "words"),
    [
        ((1.0, 1.0), "at least"),
        ((0.0, 2.5), "past the end"),
        ((0.0, 1.0, 0.6, 0.6), "longer than the clip"),
        ((-0.1, 1.0), "from 0"),
        ((1.5, 1.0), "at least"),
    ],
)
def test_prepare_refuses_numbers_that_do_not_fit(tmp_path, args, words):
    with pytest.raises(ValueError, match=words):
        collage.prepare(ramp(tmp_path / "ramp.wav"), tmp_path / "clips", *args)
    assert not (tmp_path / "clips").exists()


# ---- edits in Live: a clip is replaced by a clip of a whole file, never trimmed ---------------------------------


def test_swap_replaces_the_clip_keeps_its_looks_and_refuses_a_neighbour(live, tmp_path):
    pad, short = wav(tmp_path / "pad.wav", 2.0), wav(tmp_path / "short.wav", 1.0)
    collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    collage.add(live, SYN, pad, 12.0, 4.0, "Next")
    clip = live.song.tracks[SYN].arrangement_clips[0]
    clip.color, clip.muted = 0x00FF00, True
    did = collage.swap(live, SYN, 8.0, short, 9.0, 2.0, expect=str(pad), gain_db=-6.2)
    now = did["clip"]
    assert (now["start"], now["end"], now["file"]) == (9.0, 11.0, str(short))
    assert (now["name"], now["color"], now["muted"], now["warping"]) == ("Pad", "#00ff00", True, False)
    assert now["gain_db"] == pytest.approx(-6.2, abs=0.02) and now["gain"] == pytest.approx(0.3, abs=1e-3)
    assert [c["start"] for c in did["before"][0]["clips"]] == [8.0, 12.0]
    assert [(c["start"], c["file"]) for c in did["after"][0]["clips"]] == [(9.0, str(short)), (12.0, str(pad))]
    # the lane as it was comes back from the snapshot: whole files, so nothing is trimmed
    collage.restore(live, did["before"])
    assert [x for s in starts(live, SYN) for x in s] == pytest.approx(
        [8.0, 12.0, 12.0, 16.0], abs=1e-4
    )  # ends a hair before
    assert live.song.tracks[SYN].arrangement_clips[0].loop_start == 0.0
    # longer, over the neighbour: refused, and nothing changed
    blocked = collage.swap(live, SYN, 8.0, pad, 9.0, 4.0)
    assert blocked["blocked"][0]["name"] == "Next"
    assert [x for s in starts(live, SYN) for x in s] == pytest.approx([8.0, 12.0, 12.0, 16.0], abs=1e-4)
    with pytest.raises(collage.Stale):
        collage.swap(live, SYN, 8.0, short, 8.0, 2.0, expect=str(short))
    assert [x for s in starts(live, SYN) for x in s] == pytest.approx(
        [8.0, 12.0, 12.0, 16.0], abs=1e-4
    )  # ends a hair before


def test_a_gain_in_decibels_is_found_on_lives_own_scale(live, tmp_path):
    collage.add(live, SYN, wav(tmp_path / "pad.wav", 2.0), 0.0, 4.0, "Pad")
    clip = live.song.tracks[SYN].arrangement_clips[0]
    for db, raw in ((0.0, 0.4), (4.0, 0.5), (12.0, 0.7), (-6.2, 0.3), (-16.4, 0.2), (-3.0, None), (-24.0, None)):
        did = collage.set_gain(live, SYN, 0.0, db)
        assert did["clip"]["gain_db"] == pytest.approx(db, abs=0.02), db
        if raw is not None:
            assert clip.gain == pytest.approx(raw, abs=1e-3)
    assert did["before"][0]["clips"][0]["gain"] != did["after"][0]["clips"][0]["gain"]
    assert starts(live, SYN) == [(0.0, 4.0)]
    with pytest.raises(ValueError, match="decibels|dB"):
        collage.set_gain(live, SYN, 0.0, 30.0)
    clip.gain = 0.0
    assert collage.read(live)["lanes"][0]["clips"][0]["gain_db"] is None  # -inf


def test_split_makes_two_clips_and_duplicate_copies_after_the_clip(live, tmp_path):
    pad = wav(tmp_path / "pad.wav", 2.0)
    left, right = wav(tmp_path / "l.wav", 0.5), wav(tmp_path / "r.wav", 1.5)
    collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    did = collage.split(live, SYN, 8.0, 9.0, left, right)
    assert starts(live, SYN) == [(8.0, 9.0), (9.0, 12.0)] and did["clip"]["start"] == 9.0
    assert [c.name for c in live.song.tracks[SYN].arrangement_clips] == ["Pad", "Pad"]
    with pytest.raises(ValueError, match="not inside"):
        collage.split(live, SYN, 9.0, 12.0, left, right)
    collage.restore(live, did["before"])
    assert starts(live, SYN) == [(8.0, 12.0)]
    # a copy right after; a second copy of the same clip finds the first in its way
    copy = collage.duplicate(live, SYN, 8.0)
    assert copy["clip"]["start"] == 12.0 and starts(live, SYN) == [(8.0, 12.0), (12.0, 16.0)]
    blocked = collage.duplicate(live, SYN, 8.0)
    assert blocked["blocked"][0]["start"] == 12.0 and len(starts(live, SYN)) == 2
    other = collage.duplicate(live, SYN, 8.0, SYN2)
    assert other["clip"]["id"] == f"{SYN2}@12" and [x["index"] for x in other["before"]] == [SYN, SYN2]
    assert starts(live, SYN2) == [(12.0, 16.0)]


def test_a_split_or_an_edit_live_refuses_partway_leaves_the_clip(live, tmp_path):
    """The old clip goes first, so a new one that Live will not make must bring it back."""
    pad, left = wav(tmp_path / "pad.wav", 2.0), wav(tmp_path / "l.wav", 0.5)
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"no sound here")
    collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    collage.set_gain(live, SYN, 8.0, -6.0)
    before = collage.read(live)["lanes"][0]["clips"]
    for halves in ((left, broken), (broken, left)):
        with pytest.raises(ValueError, match="back as it was"):
            collage.split(live, SYN, 8.0, 9.0, *halves)
        assert collage.read(live)["lanes"][0]["clips"] == before
    with pytest.raises(ValueError, match="back as it was"):
        collage.swap(live, SYN, 8.0, broken, 8.0, 1.0)
    assert collage.read(live)["lanes"][0]["clips"] == before


def test_a_split_that_cannot_be_put_back_says_so_with_the_lane_before_and_after(live, tmp_path):
    pad, left = wav(tmp_path / "pad.wav", 2.0), wav(tmp_path / "l.wav", 0.5)
    collage.add(live, SYN, pad, 8.0, 4.0, "Pad")
    pad.write_bytes(b"gone since")  # the old clip's own file cannot be read either
    with pytest.raises(collage.HalfDone) as half:
        collage.split(live, SYN, 8.0, 9.0, left, tmp_path / "nothing.wav")
    assert [c["start"] for c in half.value.before[0]["clips"]] == [8.0]
    wav(pad, 2.0)
    collage.restore(live, half.value.before)
    assert starts(live, SYN) == [(8.0, 12.0)]


def test_read_gives_the_lanes_devices_that_were_asked_for(live):
    from zpkt.ableton_live.testing import devices

    with live.main_thread():
        live.song.tracks[SYN]._add_device(devices.make("Reverb"), -1)
    lanes = collage.read(live, {"Reverb": ["Dry/Wet", "Nope"], "Echo": ["Feedback"]})["lanes"]
    assert set(lanes[0]["devices"]) == {"Reverb"} and lanes[1]["devices"] == {}
    reverb = lanes[0]["devices"]["Reverb"]
    assert reverb["on"] is True and set(reverb["params"]) == {"Dry/Wet"}
    assert reverb["params"]["Dry/Wet"]["min"] == 0.0 and reverb["params"]["Dry/Wet"]["max"] == 1.0
    assert collage.read(live)["lanes"][0]["devices"] == {}
    got = collage.fx_device(live, SYN, "Reverb")
    assert got["track"] == "Synths" and got["same_name"] == 1 and got["chain"] == ["Reverb"]
    assert "Decay Time" in got["device"]["params"] and "Device On" in got["device"]["params"]
    assert collage.fx_device(live, SYN2, "Reverb")["device"] is None
    with pytest.raises(ValueError, match="not a collage lane"):
        collage.fx_device(live, 0, "Reverb")
