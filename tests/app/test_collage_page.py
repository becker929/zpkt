"""Collage on the Song tab, in WebKit, against the app on FakeLive: the key in, the lanes by role, the snap switch,
a drag that sends the right move, a nudge, a tray sound placed by two taps, and nothing scrolls at 375 x 812,
812 x 375 and 1200 x 800. The page makes no sound: every edit is a command, and Live has the clips."""

from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf

from tests.app.conftest import wait_for
from zpkt.live import config
from zpkt.live.testing.sets import add_collage

playwright_sync = pytest.importorskip("playwright.sync_api")

PHONE = {"width": 375, "height": 812}
LANDSCAPE = {"width": 812, "height": 375}
DESKTOP = {"width": 1200, "height": 800}
LANES = ("Synths 1", "Synths 2", "Bass warbles 1", "Fills 1", "Fills 2", "Fills 3", "Voices 1")


def wav(path, seconds):
    sr = 8000
    t = np.arange(int(seconds * sr)) / sr
    sf.write(str(path), (0.4 * np.sin(2 * np.pi * 110 * t) * np.linspace(1, 0, len(t))).astype("float32"), sr)
    return path


@pytest.fixture()
def browser():
    with playwright_sync.sync_playwright() as p:
        try:
            b = p.webkit.launch()
        except Exception as exc:
            pytest.skip(f"WebKit is not available: {str(exc)[:80]}")
        yield b
        b.close()


@pytest.fixture()
def coll(rig):
    """A Collage group of seven lanes, a tray of three sounds, and one clip on Synths 1 at bar 2."""
    with rig.live.main_thread():
        rig.lanes = add_collage(rig.live.song, LANES)
    folder = config.rig().sets_dir / "collage" / rig.desk.settings.set_name
    folder.mkdir(parents=True)
    for name, secs in (("pad", 3.0), ("hit", 0.4), ("voice", 1.5)):
        wav(folder / f"{name}.wav", secs)
    sounds = [
        {"id": "pad", "name": "Warm pad", "role": "Synths", "file": "pad.wav", "seconds": 3.0},
        {"id": "hit", "name": "Metal hit", "role": "Fills", "file": "hit.wav", "seconds": 0.4},
        {"id": "voice", "name": "Whisper", "role": "Voices", "file": "voice.wav", "seconds": 1.5},
    ]
    (folder / "tray.json").write_text(json.dumps({"sounds": sounds}))
    per = 4.0
    code, got = rig.desk.bus.submit(
        __import__("zpkt.app.bus", fromlist=["Command"]).Command(
            "collage.add", "you", {"track": rig.lanes[0], "sound": "pad", "at": per}
        )
    )
    assert code == 200, got
    return rig


def clips(rig, index):
    return [round(c.start_time, 4) for c in rig.live.song.tracks[index].arrangement_clips]


def no_scroll(pg) -> bool:
    return pg.evaluate(
        "document.documentElement.scrollHeight <= innerHeight && document.documentElement.scrollWidth <= innerWidth"
        " && [...document.querySelectorAll('#song, #song *')].every(e => e.scrollHeight <= e.clientHeight + 1 ||"
        " getComputedStyle(e).overflowY === 'visible' || getComputedStyle(e).overflowY === 'hidden')"
    )


def small_keys(pg) -> list:
    return pg.evaluate(
        "[...document.querySelectorAll('#collage button')].filter(b => b.offsetParent && !b.hidden)"
        ".map(b => [b.getAttribute('aria-label') || b.textContent, b.getBoundingClientRect().width,"
        " b.getBoundingClientRect().height]).filter(([, w, h]) => w < 43.9 || h < 43.9)"
    )


def enter(browser, rig, viewport=PHONE):
    pg = browser.new_page(viewport=viewport)
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.errors = errors  # type: ignore[attr-defined]
    pg.add_init_script("localStorage.clear()")
    pg.goto(rig.url + "/app/#song")
    pg.wait_for_selector('#songnew [data-cg="open"]')
    pg.locator('#songnew [data-cg="open"]').click()
    pg.wait_for_selector("#collage .cg-clip")
    pg.wait_for_selector("#cg-tray .cg-chip:visible")
    return pg


def test_collage_shows_lanes_by_role_and_a_drag_moves_a_clip_by_the_snap(browser, coll):
    pg = enter(browser, coll)
    syn1, syn2 = coll.lanes[0], coll.lanes[1]
    assert pg.locator(".cg-role .cg-rn").all_inner_texts() == ["Synths", "Bass warbles", "Fills", "Voices"]
    assert pg.locator('.cg-role[data-role="Fills"] .cg-lane').count() == 3
    assert pg.locator("#cg-snap .key.on").inner_text() == "Beat"  # the default snap
    assert wait_for(lambda: pg.locator(".cg-clip .wv").count() == 1)  # its waveform came
    assert no_scroll(pg) and small_keys(pg) == [] and pg.errors == []

    # bar snap, kept across a reload
    pg.locator('#cg-snap [data-v="bar"]').click()
    assert pg.evaluate("localStorage.getItem('zpkt.collage.snap')") == "bar"

    # drag the clip about a bar and a half later and down onto Synths 2: it lands on a bar line there
    clip = pg.locator(".cg-clip").first
    box = clip.bounding_box()
    track = pg.locator(f'.cg-lane[data-track="{syn1}"] .cg-tr').bounding_box()
    to_lane = pg.locator(f'.cg-lane[data-track="{syn2}"] .cg-tr').bounding_box()
    beat_px = track["width"] / (16 * 4)  # 16 bars in view
    pg.mouse.move(box["x"] + 4, box["y"] + box["height"] / 2)
    pg.mouse.down()
    pg.mouse.move(box["x"] + 4 + beat_px * 3, to_lane["y"] + to_lane["height"] / 2, steps=6)
    pg.mouse.move(box["x"] + 4 + beat_px * 5.4, to_lane["y"] + to_lane["height"] / 2, steps=4)
    pg.mouse.up()
    assert wait_for(lambda: clips(coll, syn2) == [8.0])
    assert clips(coll, syn1) == []
    pg.wait_for_selector(f'.cg-lane[data-track="{syn2}"] .cg-clip.sel:not(.pend)')
    assert pg.locator("#cg-pos").inner_text() == "bar 3 beat 1"

    # a nudge by the unit: one bar; then smooth: 10 ms at the tempo
    pg.locator('#cg-sel [data-cg="nudge"][data-by="1"]').click()
    assert wait_for(lambda: clips(coll, syn2) == [12.0])
    pg.wait_for_selector("#cg-sel #cg-pos:text('bar 4 beat 1')")
    pg.locator('#cg-snap [data-v="smooth"]').click()
    pg.locator('#cg-sel [data-cg="nudge"][data-by="-1"]').click()
    step = round(0.01 * coll.live.song.tempo / 60, 4)
    assert wait_for(lambda: clips(coll, syn2) == [round(12.0 - step, 4)])
    assert wait_for(lambda: coll.desk.history.view()["entries"][-1].get("count") == 3)  # one run of moves: one row
    assert coll.desk.history.view()["entries"][-1]["what"] == "move"
    assert pg.errors == []


def test_a_tray_sound_is_placed_by_two_taps_and_a_clip_in_the_way_is_refused(browser, coll):
    pg = enter(browser, coll)
    fills = coll.lanes[3:6]
    pg.wait_for_selector("#cg-tray .cg-chip:visible")
    if not pg.locator('#cg-tray [data-id="hit"]').is_visible():  # a phone shows a page of the tray at a time
        pg.locator('#cg-tray [data-cg="tray"][data-by="1"]').click()
    pg.locator('#cg-tray [data-id="hit"]').click()
    assert pg.locator('.cg-role[data-role="Fills"]').get_attribute("class").split().count("fit") == 1
    lane = pg.locator(f'.cg-lane[data-track="{fills[0]}"] .cg-tr').bounding_box()
    beat_px = lane["width"] / 64
    pg.mouse.click(lane["x"] + beat_px * 4.1, lane["y"] + lane["height"] / 2)  # beat snap: beat 4
    assert wait_for(lambda: clips(coll, fills[0]) == [4.0])
    assert coll.desk.history.view()["entries"][-1]["words"] == "Placed Metal hit on Fills at bar 2.1"
    # a beat earlier: the hit is longer than a beat, so the clip is in the way: refused (409), nothing cut, and the
    # other Fills lanes are offered
    pg.mouse.click(lane["x"] + beat_px * 3.1, lane["y"] + lane["height"] / 2)
    pg.wait_for_selector('#cg-sel.offer [data-cg="offer"]')
    assert clips(coll, fills[0]) == [4.0]
    offered = pg.locator('#cg-sel [data-cg="offer"]').all_inner_texts()
    assert offered == ["Fills 2", "Fills 3"]
    pg.locator('#cg-sel [data-cg="offer"]').first.click()
    assert wait_for(lambda: clips(coll, fills[1]) == [3.0])
    # Delete takes the chosen clip away
    pg.wait_for_selector('#cg-sel [data-cg="delete"]')
    pg.locator('#cg-sel [data-cg="delete"]').click()
    assert wait_for(lambda: clips(coll, fills[1]) == [])
    assert pg.errors == []


@pytest.mark.parametrize("viewport", [PHONE, LANDSCAPE, DESKTOP], ids=["portrait", "landscape", "desktop"])
def test_nothing_scrolls_and_keys_are_big_enough(browser, coll, viewport):
    pg = enter(browser, coll, viewport)
    pg.locator('#cg-tray [data-cg="sound"]').first.click()
    pg.locator(".cg-clip").first.click()
    pg.wait_for_selector('#cg-sel [data-cg="delete"]')
    assert no_scroll(pg), viewport
    assert small_keys(pg) == [], viewport
    lanes = pg.locator(".cg-lane").evaluate_all("els => els.map(e => e.getBoundingClientRect().height)")
    assert len(lanes) == len(LANES) and min(lanes) >= 12, lanes  # thin, and still a finger's target
    # the zoom keys and the pan; the whole song shows no pan
    pg.locator('#cg-zoom [data-v="4"]').click()
    assert pg.locator("#cg-rt .bn").first.inner_text() == "1"
    pg.locator('[data-cg="pan"][data-by="1"]').click()
    assert pg.locator("#cg-rt .bn").first.inner_text() == "3"
    pg.locator('#cg-zoom [data-v="0"]').click()
    assert pg.locator('[data-cg="pan"][data-by="1"]').is_disabled()
    assert no_scroll(pg)
    assert pg.errors == []


def test_the_loop_key_loops_the_bars_in_view_and_closing_puts_it_back(browser, coll):
    pg = enter(browser, coll)
    song = coll.live.song
    was = (song.loop, song.loop_start, song.loop_length)
    pg.locator('#cg-zoom [data-v="8"]').click()
    pg.locator("#cg-loopkey").click()
    assert wait_for(lambda: (song.loop, song.loop_start, song.loop_length) == (True, 0.0, 32.0))
    pg.locator('[data-cg="pan"][data-by="1"]').click()  # the loop follows the view
    assert wait_for(lambda: (song.loop_start, song.loop_length) == (16.0, 32.0))
    pg.locator('#collage [data-cg="close"]').click()
    assert wait_for(lambda: (song.loop, song.loop_start, song.loop_length) == was)
    pg.wait_for_selector("#lanes")
    assert pg.errors == []
