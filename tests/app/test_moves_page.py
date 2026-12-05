"""Moves in Collage's place, in WebKit, against the app on FakeLive: the piece starts with one sound far behind the
clips placed by hand, a sound is added after it, a repeat makes a second clip, undo takes it away, a dealt move is
kept, and nothing scrolls at 375 x 812. The page makes no sound: every move is the collage's own commands."""

from __future__ import annotations

import pytest

from tests.app.conftest import wait_for
from tests.app.test_collage_page import PHONE, browser, coll, enter, no_scroll  # noqa: F401

pytest.importorskip("playwright.sync_api")

ORIGIN = 400.0  # bar 101, in beats of four to the bar


def starts(rig, index):
    return [round(c.start_time, 3) for c in rig.live.song.tracks[index].arrangement_clips]


def piece(rig):
    """The piece's clips: (lane, start, length) of every clip from bar 101 on."""
    return sorted(
        (i, round(c.start_time, 3), round(c.end_time - c.start_time, 3))
        for i in rig.lanes
        for c in rig.live.song.tracks[i].arrangement_clips
        if c.start_time >= ORIGIN
    )


def slot(beats: float) -> float:
    return max(4.0, round(beats / 4.0 + 1e-9) * 4.0) if beats >= 4.0 else max(1.0, float(round(beats)))


def test_a_piece_is_made_one_move_at_a_time(browser, coll):  # noqa: F811
    pg = enter(browser, coll, PHONE)
    tempo = coll.live.song.tempo
    syn1, fills1 = coll.lanes[0], coll.lanes[3]
    pad, hit = 3.0 * tempo / 60, 0.4 * tempo / 60
    pg.locator('#collage [data-mv="open"]').click()
    pg.wait_for_selector("#moves .mv-seed")
    assert pg.locator(".mv-seed .key").all_inner_texts() == ["Warm pad", "Metal hit", "Whisper"]
    assert no_scroll(pg)

    # the first sound: on a Synths lane at bar 101, as long as it is; the clip placed by hand stays
    pg.locator(".mv-seed .key", has_text="Warm pad").click()
    assert wait_for(lambda: starts(coll, syn1) == [4.0, ORIGIN])
    pg.wait_for_selector("#moves:not(.busy) .mv-compass")
    assert pg.locator(".mv-focus b").inner_text() == "Warm pad"
    assert pg.locator("#mv-strip .mv-r").count() == 1

    # a sound after it: three offered, a sound of another role not yet used first
    pg.locator('.mv-compass [data-k="after"]').click()
    pg.locator("#mv-sheet .mv-snd", has_text="Metal hit").click()
    second = ORIGIN + slot(pad)
    assert wait_for(lambda: starts(coll, fills1) == [second])
    pg.wait_for_selector("#moves:not(.busy) .mv-compass")
    assert pg.locator(".mv-focus b").inner_text() == "Metal hit"

    # repeat it: a second clip right after the first; undo takes it away again
    pg.locator('.mv-compass [data-k="time"]').click()
    pg.locator('#mv-sheet [data-k="repeat"]').click()
    assert wait_for(lambda: len([p for p in piece(coll) if p[1] > second]) == 1)
    assert [p[1] for p in piece(coll)] == [ORIGIN, second, second + slot(hit)]
    pg.wait_for_selector("#moves:not(.busy) .mv-compass")
    assert pg.locator("#mv-n").inner_text() == "3 moves"
    pg.locator('.mv-foot [data-mv="undo"]').click()
    assert wait_for(lambda: [p[1] for p in piece(coll)] == [ORIGIN, second])
    pg.wait_for_selector("#moves:not(.busy) .mv-compass")

    # this or that: two moves dealt; keeping one makes Live hold it
    pg.locator('.mv-head [data-k="duel"]').click()
    pg.wait_for_selector(".mv-cand.b")
    assert no_scroll(pg)
    before = piece(coll)
    pg.locator('[data-mv="keepdeal"][data-i="0"]').click()
    assert wait_for(lambda: piece(coll) != before)
    pg.wait_for_selector("#moves:not(.busy) .mv-cand")
    assert pg.locator("#mv-n").inner_text() == "3 moves"

    # versions: the piece is in slot 1; "+" copies it into 2, zero empties Live, and 1 is as it was left
    slots = lambda: pg.locator(".mv-slots .key").all_inner_texts()  # noqa: E731
    on = lambda: pg.locator('.mv-slots .key[aria-pressed="true"]').inner_text()  # noqa: E731
    assert slots() == ["0", "1", "+"] and on() == "1" and no_scroll(pg)
    kept = piece(coll)
    pg.locator('.mv-slots [data-mv="plus"]').click()
    pg.wait_for_selector('.mv-slots .key[data-k="2"][aria-pressed="true"]')
    assert slots() == ["0", "1", "2", "+"] and piece(coll) == kept and no_scroll(pg)
    pg.locator('.mv-slots [data-k="0"]').click()
    assert wait_for(lambda: piece(coll) == [])
    pg.wait_for_selector("#moves:not(.busy) .mv-seed")
    assert on() == "0" and pg.locator('.mv-foot [data-mv="reset"]').is_disabled()
    pg.locator('.mv-slots [data-k="1"]').click()
    assert wait_for(lambda: sorted(piece(coll)) == sorted(kept))
    pg.wait_for_selector("#moves:not(.busy) .mv-cand, #moves:not(.busy) .mv-compass")
    # the bin asks first; the second tap takes version 2 away
    pg.locator('.mv-slots [data-k="2"]').click()
    pg.wait_for_selector('#moves:not(.busy) .mv-slots .key[data-k="2"][aria-pressed="true"]')
    pg.locator('.mv-foot [data-mv="reset"]').click()
    assert "Delete 2?" in pg.locator('.mv-foot [data-mv="reset"]').inner_text() and slots() == ["0", "1", "2", "+"]
    pg.locator('.mv-foot [data-mv="reset"]').click()
    pg.wait_for_selector('#moves:not(.busy) .mv-slots .key[data-k="0"][aria-pressed="true"]')
    assert slots() == ["0", "1", "+"] and piece(coll) == []
    pg.locator('.mv-slots [data-k="1"]').click()
    assert wait_for(lambda: sorted(piece(coll)) == sorted(kept))
    pg.wait_for_selector("#moves:not(.busy) .mv-cand, #moves:not(.busy) .mv-compass")

    # the piece is kept by the app, and a copy in the browser, by set; the lanes key goes back to the collage
    assert pg.evaluate("Object.keys(localStorage).some(k => k.startsWith('zpkt.moves.'))")
    pg.locator('.mv-head [data-mv="lanes"]').click()
    pg.wait_for_selector("#collage .cg-clip")
    assert starts(coll, syn1)[0] == 4.0 and pg.errors == []
