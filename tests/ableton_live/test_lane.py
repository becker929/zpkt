"""A collage lane as regions (zpkt.ableton_live.lane): split, move, silence between, crossfade on overlap, gain over unity
and fades, each region read back from the clips that play it. Offline: no Live."""

from __future__ import annotations

import itertools

import numpy as np
import pytest
import soundfile as sf

from zpkt.ableton_live import lane

SR = 8000
TEMPO = 120.0  # 2 beats a second


@pytest.fixture()
def src(tmp_path):
    """4 s of a ramp from 0 to 1 (each sample says where in the sound it is), mono."""
    path = tmp_path / "ramp.wav"
    sf.write(str(path), np.linspace(0, 1, 4 * SR, endpoint=False).astype("float32"), SR, subtype="FLOAT")
    return path


def region(src, at, a=0.0, b=4.0, **more):
    r = {"source": str(src), "in": a, "out": b, "reversed": False, "at": at, "bpm": None, "mode": "beats",
         "gain_db": 0.0, "fade_in": 0.0, "fade_out": 0.0, "name": "Ramp", "color": "#ff0000", "muted": False,
         "seconds": 4.0}  # fmt: skip
    return {**r, **more}


def clips_of(pieces):
    """The pieces as collage.read gives Live's clips back."""
    out = []
    for p in pieces:
        seconds = sf.info(p["file"]).duration
        out.append({"start": p["start"], "end": p["start"] + seconds * TEMPO / 60, "file": p["file"],
                    "gain_db": p["gain_db"], "warping": False, "bpm": None, "warp_mode": "beats",
                    "name": p["name"], "color": "#ff0000", "muted": p["muted"]})  # fmt: skip
    return out


def read(file):
    return sf.read(file, dtype="float64")[0]


def test_a_whole_untouched_region_plays_its_source(src, tmp_path):
    pieces = lane.plan(lane.with_ids([region(src, 8.0)], TEMPO), TEMPO, tmp_path / "clips")
    assert [(p["file"], p["start"], p["gain_db"], p["warping"]) for p in pieces] == [(str(src), 8.0, 0.0, False)]
    back = lane.regions_of(clips_of(pieces), TEMPO, tmp_path / "clips")
    assert [(r["source"], r["in"], r["out"], r["at"]) for r in back] == [(str(src), 0.0, 4.0, 8.0)]


def test_split_then_drag_right_leaves_silence_and_reads_back(src, tmp_path):
    folder = tmp_path / "clips"
    left, right = region(src, 0.0, 0.0, 1.5, fade_in=0.1), region(src, 3.0, 1.5, 4.0, fade_out=0.2, gain_db=6.0)
    right["at"] = 3.0 + 4.0  # moved 4 beats to the right: 4 beats of silence between
    pieces = lane.plan(lane.with_ids([left, right], TEMPO), TEMPO, folder)
    assert [(p["start"], p["gain_db"]) for p in pieces] == [(0.0, 0.0), (7.0, 6.0)]  # gain over unity is Live's
    a, b = read(pieces[0]["file"]), read(pieces[1]["file"])
    assert len(a) == 1.5 * SR and len(b) == 2.5 * SR
    assert a[0] == 0 and a[-1] == pytest.approx(1.5 / 4, abs=1e-3)  # faded in, cut where the split was
    assert b[0] == pytest.approx(1.5 / 4, abs=1e-3) and abs(b[-1]) < 1e-3  # starts at the split, fades out
    back = lane.regions_of(clips_of(pieces), TEMPO, folder)
    got = [(r["in"], r["out"], r["at"], r["fade_in"], r["fade_out"], r["gain_db"]) for r in back]
    assert got == [(0.0, 1.5, 0.0, 0.1, 0.0, 0.0), (1.5, 4.0, 7.0, 0.0, 0.2, 6.0)]
    assert back[0]["id"] != back[1]["id"]


def test_an_overlap_is_one_clip_of_both_with_an_equal_power_crossfade(tmp_path):
    folder = tmp_path / "clips"
    ones = tmp_path / "ones.wav"
    sf.write(str(ones), np.ones(2 * SR, dtype="float32"), SR, subtype="FLOAT")
    a = {**region(ones, 0.0, 0.0, 2.0), "seconds": 2.0, "name": "A"}  # beats 0-4
    b = {**region(ones, 3.0, 0.0, 2.0), "seconds": 2.0, "name": "B", "gain_db": 6.0}  # beats 3-7: 1 beat over
    c = {**region(ones, 9.0, 0.0, 2.0), "seconds": 2.0, "name": "C"}  # apart: a clip of its own
    pieces = lane.plan(lane.with_ids([a, b, c], TEMPO), TEMPO, folder)
    assert [(p["start"], p["gain_db"]) for p in pieces] == [(0.0, 0.0), (9.0, 0.0)]  # the mix carries the gains
    assert pieces[1]["file"] == str(ones)
    x = read(pieces[0]["file"])
    assert len(x) == 3.5 * SR and sf.info(pieces[0]["file"]).subtype == "FLOAT"
    g = 10 ** (6 / 20)
    assert x[0] == pytest.approx(1.0) and x[int(1.4 * SR)] == pytest.approx(1.0)  # A alone
    assert x[int(2.1 * SR)] == pytest.approx(g, rel=1e-3) and x[-1] == pytest.approx(g, rel=1e-3)  # B alone, +6 dB
    mid = int(1.75 * SR)  # halfway through the overlap (1.5 s to 2 s)
    assert x[mid] == pytest.approx(np.cos(np.pi / 4) + g * np.sin(np.pi / 4), rel=1e-3)
    back = lane.regions_of(clips_of(pieces), TEMPO, folder)
    assert [(r["name"], r["at"], r["gain_db"], r["in"], r["out"]) for r in back] == [
        ("A", 0.0, 0.0, 0.0, 2.0),
        ("B", 3.0, 6.0, 0.0, 2.0),
        ("C", 9.0, 0.0, 0.0, 2.0),
    ]
    # and the regions planned again are the same clips: nothing is cut twice
    assert lane.plan(back, TEMPO, folder) == pieces


def test_a_short_warped_clip_grows_into_the_silence_beside_it(src, tmp_path):
    folder = tmp_path / "clips"
    short = region(src, 4.0, 0.0, 0.5, bpm=120.0)  # 0.5 s: Live would not warp a clip of it
    (p,) = lane.plan(lane.with_ids([short], TEMPO), TEMPO, folder)
    assert p["start"] == 4.0 and p["warping"] and sf.info(p["file"]).duration == pytest.approx(lane.WARP_MIN_S)
    back = lane.regions_of(clips_of([p]), TEMPO, folder)
    assert [(r["at"], r["in"], r["out"]) for r in back] == [(4.0, 0.0, 0.5)]
    # with a clip right after it, it grows back into the gap before it
    after = region(src, 5.0, 1.0, 3.0, bpm=120.0)
    got = lane.plan(lane.with_ids([short, after], TEMPO), TEMPO, folder)
    assert got[0]["start"] == pytest.approx(2.0) and got[1]["start"] == 5.0  # 1 s more: 2 beats before
    # with no room on either side, it joins the clip it touches at its tempo: one file of them all
    snug = [region(src, 0.0, 2.0, 2.25, bpm=120.0), {**short, "at": 0.5}, {**after, "at": 1.5}]
    (one,) = lane.plan(lane.with_ids(snug, TEMPO), TEMPO, folder)
    assert one["start"] == 0.0 and sf.info(one["file"]).duration == pytest.approx(0.25 + 0.5 + 2.0)
    back = lane.regions_of(clips_of([one]), TEMPO, folder)
    assert [(r["at"], r["in"]) for r in back] == [(0.0, 2.0), (0.5, 0.0), (1.5, 1.0)]
    # and at another tempo it cannot: it says why
    snug[2]["bpm"] = 90.0
    with pytest.raises(lane.Unmixable, match="no room"):
        lane.plan(lane.with_ids(snug, TEMPO), TEMPO, folder)


def test_regions_at_two_tempos_refuse_to_overlap_and_may_lie_apart(src, tmp_path):
    a, b = region(src, 0.0, bpm=120.0), region(src, 6.0, bpm=140.0)  # 8 beats long and 9.33: overlap
    with pytest.raises(lane.Unmixable, match="two tempos"):
        lane.plan(lane.with_ids([a, b], TEMPO), TEMPO, tmp_path)
    b["at"] = 8.0
    assert len(lane.plan(lane.with_ids([a, b], TEMPO), TEMPO, tmp_path)) == 2


def test_check_keeps_a_page_to_the_lanes_own_sounds(src):
    sources = {str(src): {"seconds": 4.0, "bpm": None, "mode": "beats", "color": "#ff0000"}}
    ok = lane.check([region(src, 2.0, 0.5, 1.0, gain_db=12.0)], sources, TEMPO)
    assert ok[0]["gain_db"] == 12.0 and ok[0]["id"]
    for bad in (
        [region("/etc/passwd", 0.0)],
        [region(src, 0.0, 1.0, 1.01)],
        [region(src, 0.0, gain_db=30.0)],
        [region(src, 0.0, 0.0, 1.0, fade_in=0.6, fade_out=0.6)],
        "nope",
    ):
        with pytest.raises(ValueError):
            lane.check(bad, sources, TEMPO)


def test_a_clip_trimmed_by_hand_is_refused(src, tmp_path):
    clip = clips_of([{"file": str(src), "start": 0.0, "gain_db": 0.0, "name": "R", "muted": False}])[0]
    clip["end"] = 3.0
    with pytest.raises(ValueError, match="trimmed in Live"):
        lane.regions_of([clip], TEMPO, tmp_path)


def test_a_clip_that_plays_a_part_of_a_file_by_its_loop_is_that_part(src, tmp_path):
    """HW003's Voices 1 full: slices of one take, cut in Live by loop_start and loop_end (seconds into the file)."""
    clip = clips_of([{"file": str(src), "start": 8.0, "gain_db": 0.0, "name": "R", "muted": False}])[0]
    clip.update(loop_start=1.0, loop_end=2.5, end=8.0 + 1.5 * TEMPO / 60)
    (r,) = lane.regions_of([clip], TEMPO, tmp_path)
    assert (r["in"], r["out"], r["at"], r["source"]) == (1.0, 2.5, 8.0, str(src))
    # a clip a hand trimmed without a loop that says so is still refused; so is one whose loop says another length
    clip.update(loop_start=0.0, loop_end=4.0)
    with pytest.raises(ValueError, match="trimmed in Live"):
        lane.regions_of([clip], TEMPO, tmp_path)
    clip.update(loop_start=1.0, loop_end=2.0)
    with pytest.raises(ValueError, match="trimmed in Live"):
        lane.regions_of([clip], TEMPO, tmp_path)


def test_a_sound_cut_into_words_end_to_end_plays_exactly_as_before(tmp_path):
    """Cuts anywhere (off the sample grid), short warped pieces joined into one clip: every sample as it was."""
    noise = tmp_path / "noise.wav"
    x = np.random.default_rng(3).uniform(-1, 1, 4 * SR).astype("float32")
    sf.write(str(noise), x, SR, subtype="FLOAT")
    cuts = [0.0, 0.123456, 0.40001, 0.777777, 1.3, 2.050505, 2.6, 4.0]
    pairs = enumerate(itertools.pairwise(cuts))
    rs = [{**region(noise, a * 2.0, a, b, bpm=120.0), "name": f"w{i}"} for i, (a, b) in pairs]
    pieces = lane.plan(lane.with_ids(rs, TEMPO), TEMPO, tmp_path / "clips")
    assert len(pieces) < len(rs) and all(p["warping"] for p in pieces)  # the short ones joined
    y = np.concatenate([read(p["file"]) for p in sorted(pieces, key=lambda p: p["start"])])
    assert pieces[0]["start"] == 0.0 and len(y) == len(x)
    assert np.array_equal(y, x.astype("float64"))


def test_check_keeps_each_regions_own_tempo_when_it_is_the_sounds_within_noise(src, tmp_path):
    """Live reads a warp's tempo back with noise in the sixth decimal: a lane checked unchanged plans the same
    clips, so nothing is rewritten (HW003's Voices 2, 8 December 2026: 128.34242471928576 against 128.3424282...)."""
    known = 128.34242821941828
    sources = {str(src): {"seconds": 4.0, "bpm": known, "mode": "beats", "color": "#ff0000"}}
    rs = lane.with_ids([region(src, 0.0, 0.0, 2.0, bpm=128.34242471928576), region(src, 8.0, 2.0, 4.0, bpm=known)],
                       TEMPO)  # fmt: skip
    ok = lane.check(rs, sources, TEMPO)
    assert [r["bpm"] for r in ok] == [128.34242471928576, known]
    assert lane.plan(ok, TEMPO, tmp_path / "a") == lane.plan(rs, TEMPO, tmp_path / "a")
    off = lane.check([region(src, 0.0, bpm=None)], sources, TEMPO)  # none named: the sound's
    assert off[0]["bpm"] == known


def test_a_region_may_warp_its_part_at_its_own_tempo(src, tmp_path):
    """HW003's voice slices, 15 December 2026: one part of an unwarped take stretched to the bar (139.32 -> TEMPO)."""
    sources = {str(src): {"seconds": 4.0, "bpm": None, "mode": "pro", "color": "#ff0000"}}
    asked = [region(src, 0.0, 1.0, 2.0, bpm=139.32, mode="complex"), region(src, 8.0, 2.0, 3.0, mode=None)]
    ok = lane.check(asked, sources, TEMPO)
    assert [(r["bpm"], r["mode"]) for r in ok] == [(139.32, "complex"), (None, "pro")]
    (warped,) = [p for p in lane.plan(ok, TEMPO, tmp_path) if p["warping"]]
    assert warped["bpm"] == 139.32 and warped["start"] == 0.0
    for bad in ({"bpm": 5.0}, {"bpm": True}, {"mode": "stretchy"}):
        with pytest.raises(ValueError):
            lane.check([{**asked[0], **bad}], sources, TEMPO)
