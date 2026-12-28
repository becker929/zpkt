"""zpkt.ableton_live.probe and zpkt.ableton_live.screenmeter: Live's meters as numbers on FakeLive, the transport kept and put back,
a free collage lane found; and the meters found in two pictures of a window, with no screen and no model."""

from __future__ import annotations

import struct

import numpy as np
import pytest

from zpkt.ableton_live import collage, probe, screenmeter
from zpkt.ableton_live.testing import FakeLive, fake_set
from zpkt.ableton_live.testing.sets import add_collage


@pytest.fixture()
def live():
    song = fake_set({"tempo": 120.0, "tracks": [{"name": "Kick"}, {"name": "mon A"}]})
    add_collage(song, ("Synths", "Synths 2", "Drums"))
    with FakeLive(song) as live:
        yield live


def test_the_meter_scale_is_the_measured_one():
    assert probe.db(0.8797) == -8.0 and probe.db(0.5001) == -40.0 and probe.db(0.0) == -120.0
    assert probe.db(0.95) == 0.0 and -30 < probe.db(0.67) < -24
    assert [probe.db(v) for v, _ in probe.METER_DB] == [d for _, d in probe.METER_DB]


def test_meters_reads_main_and_the_tracks_asked_for(live):
    got = probe.meters(live, [0, 3])
    assert got["main"]["index"] == -1 and got["main"]["mute"] is False
    assert [t["name"] for t in got["tracks"]] == ["Kick", "Synths"]
    assert got["playing"] is False and got["tracks"][0]["left"] == 0.0
    assert probe.listen(live, [3], seconds=0.05, every=0.02)["tracks"][0]["name"] == "Synths"


def test_the_transport_is_kept_and_put_back(live):
    with live.main_thread():
        live.song.loop_start, live.song.loop_length, live.song.loop = 8.0, 16.0, True
        live.song.current_song_time = 12.0
    held = probe.hold(live)
    assert (held["loop"], held["loop_start"], held["loop_length"], held["pos"]) == (True, 8.0, 16.0, 12.0)
    probe.loop_play(live, 2400.0, 10.0)
    now = probe.hold(live)
    assert now["playing"] and (now["loop_start"], now["loop_length"]) == (2400.0, 10.0)
    probe.put_back(live, held)
    after = probe.hold(live)
    assert not after["playing"] and (after["loop_start"], after["loop_length"], after["loop"]) == (8.0, 16.0, True)
    assert after["pos"] == 12.0


def test_a_free_lane_is_a_collage_lane_with_nothing_there(live, tmp_path):
    import soundfile as sf

    sf.write(str(tmp_path / "a.wav"), np.zeros(8000, dtype="float32"), 8000)
    assert probe.free_lane(live, 100.0, 8.0) == {"index": 3, "name": "Synths"}
    assert "clip" in collage.add(live, 3, tmp_path / "a.wav", 100.0, 2.0, "a")
    assert probe.free_lane(live, 100.0, 8.0) == {"index": 4, "name": "Synths 2"}
    assert probe.free_lane(live, 200.0, 8.0) == {"index": 3, "name": "Synths"}


# ---- the screen ------------------------------------------------------------------------------------------------------
def window(lit: bool) -> np.ndarray:
    """A made-up Live window: grey, a play key in the toolbar, a routing meter and Main's meter in the lowest track
    row, and a device's tall meter under the tracks."""
    px = np.full((400, 300, 3), 130, dtype=np.uint8)
    px[20:40, 250:270] = (12, 247, 87) if lit else (30, 30, 30)  # the play key lights up too
    for x in (100, 104):  # the routing chooser's small meter
        px[200:215, x : x + 3] = 36
    for x in (200, 206):  # Main's meter: a well of 15, lit for 12 of them
        px[200:215, x : x + 4] = 36
    for x in (50, 57):  # a device's meter
        px[250:370, x : x + 5] = 36
    px[60:80, 20:80] = (190, 255, 0)  # a green track name: the same in both pictures
    if lit:
        for x in (100, 104):
            px[205:215, x : x + 3] = (12, 247, 87)
        for x in (200, 206):
            px[203:215, x : x + 4] = (12, 247, 87)
        px[203:205, 200:204] = (224, 192, 0)
        for x in (50, 57):
            px[260:370, x : x + 5] = (12, 247, 87)
    return px


def test_mains_meter_is_found_lit_with_sound_and_not_without():
    got = screenmeter.lit(window(True), window(False))
    assert got["main"] == {"x": 206, "y": 203, "w": 4, "h": 12, "fill": 0.8}
    assert len(got["bars"]) == 6 and got["size"] == [300, 400]
    assert all(b["y"] >= screenmeter.TOOLBAR_PX for b in got["bars"])  # not the play key
    quiet = screenmeter.lit(window(False), window(False))
    assert quiet["main"] is None and quiet["pixels"] == 0 and quiet["bars"] == []


def test_two_pictures_of_different_sizes_are_refused():
    with pytest.raises(screenmeter.ScreenError, match="changed size"):
        screenmeter.lit(window(True), window(False)[:300])


@pytest.mark.parametrize(("bits", "top_down"), [(24, False), (32, True)])
def test_a_bmp_is_read_as_rows_from_the_top(tmp_path, bits, top_down):
    want = np.zeros((3, 5, 3), dtype=np.uint8)
    want[0, 0], want[2, 4], want[1, 2] = (255, 0, 0), (0, 255, 0), (1, 2, 3)
    step = bits // 8
    rows = []
    for y in range(3):
        row = b"".join(bytes([*want[y, x][::-1], *([255] if step == 4 else [])]) for x in range(5))
        rows.append(row + bytes(-len(row) % 4))
    body = b"".join(rows if top_down else rows[::-1])
    head = (
        b"BM"
        + struct.pack("<IHHI", 54 + len(body), 0, 0, 54)
        + struct.pack("<IiiHHIIiiII", 40, 5, -3 if top_down else 3, 1, bits, 0, len(body), 0, 0, 0, 0)
    )
    path = tmp_path / "p.bmp"
    path.write_bytes(head + body)
    assert (screenmeter.read_bmp(path) == want).all()
    path.write_bytes(b"PNG" + body)
    with pytest.raises(screenmeter.ScreenError, match="not a BMP"):
        screenmeter.read_bmp(path)
