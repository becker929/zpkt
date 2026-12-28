"""Collage on the Song tab, in WebKit, against the app on FakeLive: the key in, the lanes by role, the snap switch,
a drag that sends the right move, a nudge, a tray sound placed by two taps, and nothing scrolls at 375 x 812,
812 x 375 and 1200 x 800. The clip's sheet: each grip dragged sends one collage.edit with the right numbers, the
step keys, Split, Copy, Reverse, and the lane's effects (collage.fx). Warp: the strip's grip dragged sends one
collage.warp with the clip's new length, and the keys theirs; the head's key switches Live's metronome. The page
makes no sound: every edit is a command, and Live has the clips."""

from __future__ import annotations

import json

import numpy as np
import pytest
import soundfile as sf

from tests.app.conftest import wait_for
from zpkt.ableton_live import config
from zpkt.ableton_live.testing.sets import add_collage, others_play_instruments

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
        others_play_instruments(rig.live.song)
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


# ---- the clip's sheet -----------------------------------------------------------------------------------------------

CHANGES = (
    "collage.edit",
    "collage.split",
    "collage.duplicate",
    "collage.own_lane",
    "collage.fx",
    "collage.move",
    "collage.warp",
    "collage.metronome",
)


def open_sheet(browser, rig, viewport=PHONE, snap="smooth"):
    """Collage with the clip on Synths 1 chosen and its sheet open; `pg.sent` collects the changes the page sends."""
    pg = enter(browser, rig, viewport)
    sent: list[tuple[str, dict]] = []

    def keep(request):
        if request.url.endswith("/api/command") and request.method == "POST":
            body = json.loads(request.post_data or "{}")
            if body.get("kind") in CHANGES:
                sent.append((body["kind"], body["args"]))

    pg.on("request", keep)
    pg.sent = sent  # type: ignore[attr-defined]
    pg.locator(f'#cg-snap [data-v="{snap}"]').click()
    pg.locator(".cg-clip").first.click()
    pg.locator('#cg-sel [data-cg="edit"]').click()
    pg.wait_for_selector("#cs-wave .cs-g", state="attached")
    assert wait_for(lambda: pg.locator("#cs-wave path.lit").get_attribute("d"))  # the source's waveform came
    return pg


def grip(pg, name):
    """The middle of a grip of the sheet's waveform, in page pixels."""
    box = pg.locator(f'#cs-wave .cs-g[data-h="{name}"]').bounding_box()
    return box["x"] + box["width"] / 2, box["y"] + box["height"] / 2


def drag(pg, start, to):
    pg.mouse.move(*start)
    pg.mouse.down()
    pg.mouse.move((start[0] + to[0]) / 2, (start[1] + to[1]) / 2, steps=3)
    pg.mouse.move(*to, steps=3)
    pg.mouse.up()


def settled(pg, n):
    """`n` changes were sent and Live's answers are in (no clip is still pending)."""
    assert wait_for(lambda: len(pg.sent) == n), pg.sent
    pg.wait_for_selector(".cg-clip.sel:not(.pend)")
    pg.wait_for_timeout(50)
    assert len(pg.sent) == n, pg.sent


def the_clip(rig, index=None):
    lanes = rig.desk.bus.submit(__import__("zpkt.app.bus", fromlist=["Command"]).Command("collage.read", "you", {}))[1]
    lane = next(x for x in lanes["lanes"] if x["index"] == (rig.lanes[0] if index is None else index))
    return lane["clips"]


def test_the_sheet_opens_and_each_grip_sends_one_edit_with_the_right_numbers(browser, coll):
    pg = open_sheet(browser, coll)
    bps = coll.live.song.tempo / 60
    wave = pg.locator("#cs-wave").bounding_box()
    sec = wave["width"] / 3.0  # the pad is 3 s long: pixels in a second of the source
    assert pg.locator("#cs-val").inner_text().split() == ["Start", "bar", "2", "beat", "1"]
    assert no_scroll(pg) and small_keys(pg) == []

    # the start, smooth: one edit when the hand lets go, with only "in"; the sound stays where it was, so the clip
    # starts a second later
    x, y = grip(pg, "start")
    drag(pg, (x, y), (x + sec * 1.0, y - 3))
    settled(pg, 1)
    kind, args = pg.sent[0]
    assert kind == "collage.edit" and set(args) == {"track", "start", "in"} and args["start"] == 4.0
    assert args["in"] == pytest.approx(1.0, abs=0.03)
    clip = the_clip(coll)[0]
    assert clip["edit"]["in"] == args["in"] and clip["start"] == pytest.approx(4.0 + args["in"] * bps, abs=1e-4)
    assert clip["end"] == pytest.approx(4.0 + 3.0 * bps, abs=1e-3)

    # the end, on the beat: the clip's end lands on a beat line
    pg.locator('#cs-tabs [data-v="fx"]').click()  # the snap switch is above the lanes: it stays in reach
    pg.locator('#cg-snap [data-v="beat"]').click()
    pg.locator('#cs-tabs [data-v="clip"]').click()
    x, y = grip(pg, "end")
    drag(pg, (x, y), (x - sec * 0.6, y))
    settled(pg, 2)
    kind, args = pg.sent[1]
    assert kind == "collage.edit" and set(args) == {"track", "start", "out"}
    clip = the_clip(coll)[0]
    assert clip["end"] == pytest.approx(round(clip["end"]), abs=1e-3) and 2.0 < clip["edit"]["out"] < 2.8
    assert pg.locator("#cs-val").inner_text().startswith("End")

    # the fades: the corners of the envelope
    x, y = grip(pg, "fin")
    drag(pg, (x, y), (x + sec * 0.5, y))
    settled(pg, 3)
    assert set(pg.sent[2][1]) == {"track", "start", "fade_in"} and pg.sent[2][1]["fade_in"] == pytest.approx(
        0.5, abs=0.03
    )
    assert "fade 0." in pg.locator("#cs-val").inner_text()
    x, y = grip(pg, "fout")
    drag(pg, (x, y), (x - sec * 0.25, y))
    settled(pg, 4)
    assert set(pg.sent[3][1]) == {"track", "start", "fade_out"}
    assert pg.sent[3][1]["fade_out"] == pytest.approx(0.25, abs=0.03)

    # the volume: the envelope's top, dragged down
    x, y = grip(pg, "vol")
    drag(pg, (x, y), (x, y + 20))
    settled(pg, 5)
    assert set(pg.sent[4][1]) == {"track", "start", "gain_db"} and -16 < pg.sent[4][1]["gain_db"] < -6
    assert pg.locator("#cs-val").inner_text() == f"Volume  {pg.sent[4][1]['gain_db']:.1f} dB"
    clip = the_clip(coll)[0]
    assert clip["gain_db"] == pytest.approx(pg.sent[4][1]["gain_db"], abs=0.05)
    assert clip["edit"]["fade_in"] == pg.sent[2][1]["fade_in"] and clip["edit"]["fade_out"] == pg.sent[3][1]["fade_out"]
    # one run of edits of one clip: one History row
    top = coll.desk.history.view()["entries"][-1]
    assert top["what"] == "edit" and top["count"] == 5
    assert no_scroll(pg) and small_keys(pg) == [] and pg.errors == []


def test_the_step_keys_move_the_handle_in_hand_by_its_unit(browser, coll):
    pg = open_sheet(browser, coll, snap="bar")
    bps = coll.live.song.tempo / 60
    more, less = (
        pg.locator('#cg-sheet [data-cg="step"][data-by="1"]'),
        pg.locator('#cg-sheet [data-cg="step"][data-by="-1"]'),
    )
    # the end, a bar earlier: the pad (3 s from bar 2) ends on a bar line
    pg.locator('#cs-hands [data-v="end"]').click()
    less.click()
    settled(pg, 1)
    clip = the_clip(coll)[0]
    assert set(pg.sent[0][1]) == {"track", "start", "out"} and clip["end"] % 4 == pytest.approx(0.0, abs=1e-3)
    assert pg.locator("#cs-val").inner_text().split()[:3] == ["End", "bar", str(int(clip["end"] // 4) + 1)]
    # a fade: 10 ms a step
    pg.locator('#cs-hands [data-v="fin"]').click()
    more.click()
    settled(pg, 2)
    assert pg.sent[1][1] == {"track": coll.lanes[0], "start": 4.0, "fade_in": 0.01}
    # the volume: half a decibel a step
    pg.locator('#cs-hands [data-v="vol"]').click()
    less.click()
    settled(pg, 3)
    assert pg.sent[2][1] == {"track": coll.lanes[0], "start": 4.0, "gain_db": -0.5}
    assert pg.locator("#cs-val").inner_text() == "Volume  -0.5 dB"
    # the start, smooth: 10 ms, and the clip starts as much later
    pg.locator('#cs-tabs [data-v="fx"]').click()
    pg.locator('#cg-snap [data-v="smooth"]').click()
    pg.locator('#cs-tabs [data-v="clip"]').click()
    pg.locator('#cs-hands [data-v="start"]').click()
    more.click()
    settled(pg, 4)
    assert pg.sent[3][1]["in"] == pytest.approx(0.01) and set(pg.sent[3][1]) == {"track", "start", "in"}
    assert the_clip(coll)[0]["start"] == pytest.approx(4.0 + 0.01 * bps, abs=1e-5)
    assert pg.errors == []


def test_split_copy_and_reverse_are_keys_and_a_second_tap_opens_the_sheet(browser, coll):
    pg = open_sheet(browser, coll)
    syn1 = coll.lanes[0]
    pg.locator('#cg-sheet [data-cg="sheet-close"]').click()
    pg.wait_for_selector("#cg-tray")
    pg.locator(".cg-clip.sel").click()  # the chosen clip, tapped again
    pg.wait_for_selector("#cs-wave")
    # Reverse is a switch
    pg.locator('#cg-sheet [data-cg="reverse"]').click()
    settled(pg, 1)
    assert pg.sent[0] == ("collage.edit", {"track": syn1, "start": 4.0, "reversed": True})
    assert the_clip(coll)[0]["edit"]["reversed"] is True
    assert pg.locator('#cg-sheet [data-cg="reverse"]').get_attribute("aria-pressed") == "true"
    assert "reversed" in pg.locator("#cs-len").inner_text()
    pg.locator('#cg-sheet [data-cg="reverse"]').click()
    settled(pg, 2)
    assert the_clip(coll)[0]["edit"]["reversed"] is False
    # a tap on the sound says where Split cuts: a third of the way in
    wave = pg.locator("#cs-wave").bounding_box()
    pg.mouse.click(wave["x"] + wave["width"] / 3, wave["y"] + wave["height"] * 0.55)
    pg.wait_for_selector("#cs-cut:not([hidden])", state="attached")
    pg.locator('#cg-sheet [data-cg="split"]').click()
    assert wait_for(lambda: len(clips(coll, syn1)) == 2)
    kind, args = pg.sent[2]
    bps = coll.live.song.tempo / 60
    assert kind == "collage.split" and args["at"] == pytest.approx(4.0 + 1.0 * bps, abs=0.05)
    left, right = the_clip(coll)
    assert left["edit"]["out"] == pytest.approx(right["edit"]["in"]) == pytest.approx(1.0, abs=0.03)
    # the right half is chosen now; Copy puts a copy right after it
    pg.wait_for_selector(".cg-clip.sel:not(.pend)")
    pg.locator('#cg-sheet [data-cg="dup"]').click()
    assert wait_for(lambda: len(clips(coll, syn1)) == 3)
    assert pg.sent[3][0] == "collage.duplicate" and pg.sent[3][1] == {"track": syn1, "start": right["start"]}
    # Delete takes the chosen clip away and closes the sheet
    pg.wait_for_selector(".cg-clip.sel:not(.pend)")
    pg.locator('#cg-sheet [data-cg="delete"]').click()
    assert wait_for(lambda: len(clips(coll, syn1)) == 2)
    pg.wait_for_selector("#cg-tray")
    assert pg.locator("#cg-sheet").count() == 0 and pg.errors == []


def test_the_effects_part_sets_the_lanes_moves_and_gives_a_clip_a_lane_of_its_own(browser, coll, monkeypatch):
    from zpkt.ableton_live import chain

    monkeypatch.setattr(chain.time, "sleep", lambda s: None)
    pg = open_sheet(browser, coll)
    syn1, syn2 = coll.lanes[0], coll.lanes[1]
    pg.locator('#cs-tabs [data-v="fx"]').click()
    assert pg.locator("#cs-lanename").inner_text() == "Synths 1"
    assert pg.locator("#cs-share").inner_text() == "only this clip"
    assert pg.locator('#cg-sheet [data-cg="own"]').is_disabled()
    assert pg.locator(".fx-row .fx-n").all_inner_texts() == ["Reverb", "Delay", "Filter"]  # a page of the rows
    assert pg.locator(".fx-row.quiet").count() == 3
    # the slider: one collage.fx when it is let go
    slider = pg.locator('.fx-row[data-move="reverb"] input')
    box = slider.bounding_box()
    pg.mouse.click(box["x"] + box["width"] * 0.6, box["y"] + box["height"] / 2)
    assert wait_for(lambda: [d.name for d in coll.live.song.tracks[syn1].devices] == ["Reverb"])
    kind, args = pg.sent[0]
    assert kind == "collage.fx" and args["track"] == syn1 and args["move"] == "reverb" and args["character"] == "small"
    assert 45 <= args["amount"] <= 75 and len(pg.sent) == 1
    pg.wait_for_selector('.fx-row[data-move="reverb"]:not(.quiet)')
    assert pg.locator('.fx-row[data-move="reverb"] .fx-v').inner_text() == f"{args['amount']}%"
    why = f"Reverb {args['amount']}% on Synths 1"
    assert wait_for(lambda: coll.desk.history.view()["entries"][-1].get("why") == why)
    # its character
    pg.locator('.fx-row[data-move="reverb"] [data-cg="char"][data-v="big"]').click()
    assert wait_for(lambda: len(pg.sent) == 2)
    assert pg.sent[1][1] == {"track": syn1, "move": "reverb", "amount": args["amount"], "character": "big"}
    pg.wait_for_selector('.fx-row[data-move="reverb"] [data-v="big"].on')
    # the other pages of rows; a move that goes both ways shows its sign
    pg.locator('#cg-sheet [data-cg="fxpage"][data-by="1"]').click()
    assert pg.locator(".fx-row .fx-n").all_inner_texts() == ["EQ", "Pump", "Drive"]
    eq = pg.locator('.fx-row[data-move="eq"] input')
    eq.focus()
    pg.keyboard.press("ArrowRight")
    assert wait_for(lambda: len(pg.sent) == 3)
    assert pg.sent[2][1] == {"track": syn1, "move": "eq", "amount": 51, "character": "low"}
    pg.wait_for_selector('.fx-row[data-move="eq"]:not(.quiet)')
    assert pg.locator('.fx-row[data-move="eq"] .fx-v').inner_text() == "+2%"
    assert no_scroll(pg) and small_keys(pg) == []
    # a second clip on the lane shares its effects: it is lit, and Own lane moves the chosen one to Synths 2
    pg.locator('#cs-tabs [data-v="clip"]').click()
    pg.locator('#cg-sheet [data-cg="dup"]').click()
    assert wait_for(lambda: len(clips(coll, syn1)) == 2)
    pg.wait_for_selector(".cg-clip.sel:not(.pend)")
    pg.locator('#cs-tabs [data-v="fx"]').click()
    assert pg.locator("#cs-share").inner_text() == "with 1 more clip"
    assert pg.locator(".cg-clip.share").count() == 1
    pg.locator('#cg-sheet [data-cg="own"]').click()
    assert wait_for(lambda: len(clips(coll, syn2)) == 1 and len(clips(coll, syn1)) == 1)
    assert pg.sent[-1][0] == "collage.own_lane"
    pg.wait_for_selector("#cs-lanename:text('Synths 2')")
    pg.wait_for_selector("#cs-share:text('only this clip')")
    assert pg.errors == []


@pytest.mark.parametrize("viewport", [PHONE, LANDSCAPE, DESKTOP], ids=["portrait", "landscape", "desktop"])
def test_nothing_scrolls_with_the_sheet_open(browser, coll, viewport):
    pg = open_sheet(browser, coll, viewport)
    for tab in ("clip", "fx", "warp", "clip"):
        pg.locator(f'#cs-tabs [data-v="{tab}"]').click()
        assert no_scroll(pg), (viewport, tab)
        assert small_keys(pg) == [], (viewport, tab)
        inside = pg.evaluate(
            "[...document.querySelectorAll('#cg-sheet button, #cg-sheet input, #cs-wave, #cw-strip')].every(e => {"
            " const r = e.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth + 1 && r.top >= 0"
            " && r.bottom <= innerHeight + 1 })"
        )
        assert inside, (viewport, tab)
    if viewport != LANDSCAPE:  # the lanes stay in sight above the sheet
        lanes = pg.locator(".cg-lane").evaluate_all("els => els.map(e => e.getBoundingClientRect().height)")
        assert len(lanes) == len(LANES) and min(lanes) >= 12, lanes
    assert pg.errors == []


def test_warp_stretches_by_the_grip_and_the_keys_and_the_metronome_key_is_lives(browser, coll):
    pg = open_sheet(browser, coll, snap="beat")
    syn1, tempo = coll.lanes[0], coll.live.song.tempo
    pg.locator('#cs-tabs [data-v="warp"]').click()
    pg.wait_for_selector("#cw-strip #cw-grip")
    assert pg.locator("#cw-bpm").inner_text() == "Not warped"
    was = the_clip(coll)[0]
    length = was["end"] - was["start"]
    # the grip at the sound's end, dragged right by two beats of the strip: one collage.warp, when the hand lets go
    strip = pg.locator("#cw-strip").bounding_box()
    box = pg.locator("#cw-grip").bounding_box()
    at = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    span = round(length / ((at[0] - strip["x"]) / strip["width"]), 3)
    drag(pg, at, (at[0] + strip["width"] * 2 / span, at[1]))
    settled(pg, 1)
    want = round(was["end"]) + 2 - was["start"] if abs(was["end"] - round(was["end"])) < 0.4 else None
    kind, args = pg.sent[0]
    assert kind == "collage.warp" and args["track"] == syn1 and args["start"] == was["start"]
    assert args["beats"] == pytest.approx(want or args["beats"]) and args["beats"] > length + 1
    clip = the_clip(coll)[0]
    assert clip["warping"] is True and clip["end"] - clip["start"] == pytest.approx(args["beats"])
    assert pg.locator("#cw-bpm").inner_text() == f"Sound {clip['bpm']:.1f} BPM"
    assert pg.locator('#cg-sheet [data-cg="warp"]').get_attribute("aria-pressed") == "true"
    # the keys: double, a step shorter, the mode, off
    pg.locator('#cg-sheet [data-cg="wtimes"][data-v="2"]').click()
    settled(pg, 2)
    assert pg.sent[1] == ("collage.warp", {"track": syn1, "start": was["start"], "times": 2})
    pg.locator('#cg-sheet [data-cg="wstep"][data-by="-1"]').click()
    settled(pg, 3)
    assert pg.sent[2][1]["beats"] == pytest.approx(args["beats"] * 2 - 1)
    pg.locator('#cw-modes [data-v="complex"]').click()
    settled(pg, 4)
    assert pg.sent[3][1] == {"track": syn1, "start": was["start"], "mode": "complex"}
    pg.wait_for_selector('#cw-modes [data-v="complex"].on')
    pg.locator('#cg-sheet [data-cg="warp"]').click()
    settled(pg, 5)
    assert pg.sent[4][1] == {"track": syn1, "start": was["start"], "on": False}
    clip = the_clip(coll)[0]
    assert clip["warping"] is False and clip["end"] - clip["start"] == pytest.approx(3.0 * tempo / 60.0)
    assert no_scroll(pg) and small_keys(pg) == []
    # the metronome: Live's own
    pg.locator('#cs-tabs [data-v="clip"]').click()
    pg.locator("#cg-click").click()
    assert wait_for(lambda: coll.live.song.metronome is True)
    assert pg.locator("#cg-click").get_attribute("aria-pressed") == "true"
    pg.locator("#cg-click").click()
    assert wait_for(lambda: coll.live.song.metronome is False)
    assert pg.errors == []
