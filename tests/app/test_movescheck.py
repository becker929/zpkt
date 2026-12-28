"""`zpkt app check-moves` and the checks of its own measuring: a round that was heard is known for the piece it is
(late, quieter, squashed) and refused when it is another piece or silence; Live's clips are compared with the tree's;
and the whole check, without the sound, makes a piece by Moves in WebKit against the app on FakeLive and leaves
nothing behind."""

from __future__ import annotations

import numpy as np
import pytest

from tests.app.test_collage_page import coll  # noqa: F401  (the fixture)
from zpkt.app import movescheck as mc
from zpkt.app.client import AppClient

RATE = 8000


def burst(seconds: float, hz: float, decay: bool) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    return 0.5 * np.sin(2 * np.pi * hz * t) * (np.linspace(1, 0.05, len(t)) if decay else 1.0)


FILES = {"hit": burst(0.5, 220, True), "pad": burst(2.0, 110, False)}


def read(path):
    return FILES[path], RATE


def render(clips, origin, total, tempo, rate=RATE):
    out = np.zeros(round(total * 60 / tempo * rate))
    for c in clips:
        src = FILES[c["file"]][: round(c["out"] * RATE)]
        at = round((c["start"] - origin) * 60 / tempo * rate)
        out[at : at + len(src)] += src[: len(out) - at]
    return out


def clip(file, start, beats, out):
    return {"file": file, "name": file, "start": start, "len": beats, "out": out, "warp": None}


def test_a_round_is_known_for_its_piece_and_another_piece_is_refused():
    tempo, origin, total = 120.0, 400.0, 8.0  # a round of four seconds
    piece = [clip("hit", 400, 1, 0.5), clip("pad", 402, 4, 2.0), clip("hit", 407, 1, 0.5)]
    other = [clip("pad", 400, 4, 2.0), clip("hit", 404, 1, 0.5), clip("hit", 405, 1, 0.5)]
    n = round(4.0 / mc.HOP_S)
    should = mc.should_sound(piece, origin, total, tempo, n, read)
    heard = render(piece, origin, total, tempo)
    late = np.roll(heard, 5000) * 0.3  # a delay of the stream's, and Main's fader
    assert mc.judge(late, should)[0] is None and mc.judge(late, should)[1]["r"] > 0.95
    squashed = np.tanh(late * 12) / 4  # a limiter's work
    assert mc.judge(squashed, should)[0] is None
    wrong, m = mc.judge(render(other, origin, total, tempo), should)
    assert wrong is not None and "not as the piece should" in wrong and m["r"] < mc.R_MIN
    assert mc.judge(np.zeros(32000), should)[0].startswith("silence")
    # a piece with no shape is only asked to sound
    even = mc.should_sound([clip("pad", 400, 4, 2.0)], origin, 4.0, tempo, 40, read)
    assert mc.match(even, even) == {"r": None, "shift": 0, "even": True}
    assert mc.judge(FILES["pad"], even)[0] is None
    # a stretched clip: its curve is laid over the beats it is stretched to
    slow = mc.should_sound([{**clip("hit", 400, 2, 0.5), "warp": 2.0}], origin, 4.0, tempo, 40, read)
    assert slow[:20].min() > 0 and slow[20:].max() == 0


def test_lives_clips_against_the_trees():
    want = [{"file": "a.wav", "name": "A", "start": 400.0, "len": 4.0, "warp": None}]
    found = {"lanes": [{"index": 3, "clips": [
        {"file": "cut.wav", "edit": {"source": "a.wav"}, "start": 400.0, "end": 404.0, "warping": False},
        {"file": "z.wav", "start": 8.0, "end": 12.0, "warping": False},
    ]}]}  # fmt: skip
    have = mc.held_clips(found, 400.0)
    assert have == [("a.wav", 400.0, 4.0, False)] and mc.differs(want, have) is None
    assert "no clip of A at beat 400" in mc.differs(want, [("a.wav", 404.0, 4.0, False)])
    assert "does not want" in mc.differs(want, [*have, ("b.wav", 410.0, 1.0, False)])
    assert "warped" in mc.differs([{**want[0], "warp": 8.0}], have)


@pytest.mark.browser  # it opens a WebKit of its own
def test_check_moves_makes_a_piece_and_leaves_nothing(coll, api):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    said = []
    client = AppClient("cli", url=api.url, token=api.token)
    stages = {s.name: s for s in mc.check(coll.url, client, audio=False, say=said.append)}
    if stages["open"].state == "skipped":
        pytest.skip("WebKit is not available")
    assert {n: s.state for n, s in stages.items()} == {n: "ok" for n in mc.STAGES} | {"repeat": "ok"}, [
        (s.name, s.said) for s in said if s.state != "ok"
    ]
    assert [s.name for s in said] == list(mc.STAGES)
    # the clip placed by hand is still there, and nothing of the piece
    assert [round(c.start_time, 3) for i in coll.lanes for c in coll.live.song.tracks[i].arrangement_clips] == [4.0]
