"""The lane editor on /line/ (Anthony, 7 December 2026: "I need an audio lane editor"; it opens from the lane, not
from a clip). The real page runs in WebKit against a canned app: a tap on an audio lane's name opens the lane, a
sideways drag moves a clip, an upward drag raises its gain over unity, the corner dot fades it, Split cuts the clip
at the playhead, and each edit sends the whole lane back once (lane.put). Skipped without playwright's WebKit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zpkt.app import line_commands

STATIC = Path(line_commands.__file__).parent / "static"
SONG = {"set": "S", "beats_per_bar": 4, "bars": 16, "locators": [], "tracks": [
    {"id": "t3", "name": "Bass", "color": "#a33", "muted": False, "midi": True, "drum_rack": False, "lane": False,
     "regions": []},
    {"id": "t4", "name": "Click", "color": "#999", "muted": False, "midi": False, "drum_rack": False, "lane": False,
     "regions": [{"id": "t4@0", "start": 0, "end": 4, "name": "Click", "color": "#999", "muted": False}]},
    {"id": "t5", "name": "Fills 1", "color": "#3a7", "muted": False, "midi": False, "drum_rack": False, "lane": True,
     "regions": [{"id": "t5@0", "start": 0, "end": 8, "name": "Pad", "color": "#3a7", "muted": False}]},
    {"id": "t6", "name": "Keys 1", "color": "#36c", "muted": False, "midi": True, "drum_rack": False, "lane": True,
     "regions": [{"id": "t6@0", "start": 0, "end": 8, "name": "Riff", "color": "#36c", "muted": False}]},
]}  # fmt: skip
PAD = {"id": "a1", "source": "/s/pad.wav", "in": 0, "out": 4, "reversed": False, "at": 0, "bpm": None,
       "mode": "beats", "gain_db": 0, "fade_in": 0, "fade_out": 0, "name": "Pad", "color": "#3a7", "muted": False,
       "seconds": 4}  # fmt: skip
LANE = {"ok": True, "track": 5, "name": "Fills 1", "role": "Fills", "color": "#3a7", "tempo": 120,
        "beats_per_bar": 4, "song_beats": 64, "rev": "r1", "regions": [PAD],
        "outlines": {"/s/pad.wav": {"rate": 50, "seconds": 4, "peaks": [200] * 200}}}  # fmt: skip

RIFF = {
    **PAD,
    "id": "m1",
    "source": "midi:abc",
    "midi": True,
    "name": "Riff",
    "color": "#36c",
    "notes": [[60, 0, 1, 100, False], [64, 2, 1, 90, False], [67, 5, 1, 80, False]],
}  # 8 beats: 4 s at 120 BPM
KEYS = {**LANE, "track": 6, "name": "Keys 1", "role": "Keys", "color": "#36c", "midi": True, "regions": [RIFF],
        "outlines": {}}  # fmt: skip

playwright_sync = pytest.importorskip("playwright.sync_api")


@pytest.fixture()
def page():
    with playwright_sync.sync_playwright() as p:
        try:
            b = p.webkit.launch()
        except Exception as exc:
            pytest.skip(f"WebKit is not available: {str(exc)[:80]}")
        pg = b.new_page(viewport={"width": 420, "height": 760})
        pg.sent = []
        pg.errors = []
        pg.on("pageerror", lambda e: pg.errors.append(str(e)))

        def api(route):
            body = json.loads(route.request.post_data or "{}")
            kind = body.get("kind")
            pg.sent.append(body)
            canned = {"arrangement.read": SONG, "arrangement.clips": {"ok": True, "clips": {}}, "lane.read": LANE}
            canned["line.read"] = {"ok": True, "state": {"marks": [], "notes": [], "lanes": []}}
            if kind == "lane.read" and body.get("args", {}).get("track") == 6:
                canned["lane.read"] = KEYS
            got = canned.get(kind, {"ok": True, "changed": True, "words": "done", "rev": "r1"})
            route.fulfill(status=200, content_type="application/json", body=json.dumps(got))

        def static(route):
            path = route.request.url.split("zpkt.test", 1)[1].split("?")[0]
            if path == "/line/":
                return route.fulfill(
                    status=200, content_type="text/html", body=(STATIC / "line/index.html").read_text()
                )
            if path.startswith("/app/shell/") and (STATIC / "shell" / path[11:]).is_file():
                ctype = "text/css" if path.endswith(".css") else "application/javascript"
                return route.fulfill(status=200, content_type=ctype, body=(STATIC / "shell" / path[11:]).read_bytes())
            if path.startswith("/events"):
                return route.fulfill(status=200, content_type="text/event-stream", body="")
            route.fulfill(status=200, content_type="application/json", body="{}")

        pg.route("http://zpkt.test/**", static)
        pg.route("http://zpkt.test/api/command", api)  # the later route is asked first
        pg.goto("http://zpkt.test/line/")
        pg.wait_for_selector('.ln[data-lane="5"]')
        yield pg
        b.close()


def puts(page):
    return [b["args"] for b in page.sent if b.get("kind") == "lane.put"]


def box(page, sel):
    return page.locator(sel).bounding_box()


def drag(page, x, y, dx, dy):
    page.mouse.move(x, y)
    page.mouse.down()
    for k in range(1, 6):
        page.mouse.move(x + dx * k / 5, y + dy * k / 5)
    page.mouse.up()


def test_only_a_collage_lanes_name_opens_the_lane(page):
    assert page.locator('.ln[data-lane="3"]').count() == 0  # a track the app says is no lane (lane: false)
    assert page.locator('.ln[data-lane="4"]').count() == 0  # nor the Click
    page.click('.ln[data-lane="5"]')
    page.wait_for_selector("#tllane .lr")
    assert page.locator("#tllane .cn b").inner_text().strip() == "Fills 1"
    assert {"kind": "lane.read", "args": {"track": 5}} in page.sent
    page.keyboard.press("Escape")
    assert page.locator("#tllane").is_hidden() and page.errors == []


def test_drag_gain_fade_and_split_each_send_the_lane_once(page):
    page.click('.ln[data-lane="5"]')
    page.wait_for_selector("#tllane .lr")
    r = box(page, "#tllane .lr")
    # sideways: the clip moves on, snapped to the 16th
    drag(page, r["x"] + r["width"] / 2, r["y"] + r["height"] / 2, r["width"] / 4, 0)
    page.wait_for_function("() => !window.zpktLane.state.busy")
    (sent,) = puts(page)
    assert sent["track"] == 5 and sent["rev"] == "r1" and sent["regions"][0]["at"] > 0
    assert sent["regions"][0]["at"] * 4 == int(sent["regions"][0]["at"] * 4)
    # the lane was read again (the canned app gives the clip back at 0); up: the gain goes over unity
    r = box(page, "#tllane .lr")
    drag(page, r["x"] + r["width"] / 2, r["y"] + r["height"] * 0.7, 0, -r["height"] * 0.3)
    page.wait_for_function("() => !window.zpktLane.state.busy")
    assert puts(page)[-1]["regions"][0]["gain_db"] > 3
    # the fade-in dot of the chosen clip
    page.evaluate("() => { window.zpktLane.state.sel = 'a1'; }")
    page.evaluate("() => window.dispatchEvent(new Event('resize'))")
    f = box(page, '#tllane .fh[data-h="fade_in"]')
    drag(page, f["x"] + f["width"] / 2, f["y"] + f["height"] / 2, 40, 0)
    page.wait_for_function("() => !window.zpktLane.state.busy")
    assert puts(page)[-1]["regions"][0]["fade_in"] > 0
    # Split at the playhead, 4 beats in (2 s at 120 BPM): two regions that meet there
    page.evaluate("() => { window.zpktLine.state.pos = 4; }")
    page.wait_for_function("() => !document.querySelector('#tllane [data-k=split]').disabled")
    page.click('#tllane [data-k="split"]')
    page.wait_for_function("() => !window.zpktLane.state.busy")
    left, right = sorted(puts(page)[-1]["regions"], key=lambda x: x["at"])
    assert (left["in"], left["out"], right["in"], right["out"], right["at"]) == (0, 2, 2, 4, 4)
    assert len(puts(page)) == 4 and page.errors == []


def test_a_tap_between_clips_moves_the_playhead(page):
    page.click('.ln[data-lane="5"]')
    page.wait_for_selector("#tllane .lr")
    p, r = box(page, "#tllane .lplot"), box(page, "#tllane .lr")
    page.mouse.click(r["x"] + r["width"] + 30, p["y"] + p["height"] / 2)
    seek = [b["args"] for b in page.sent if b.get("kind") == "transport"]
    assert seek and seek[-1]["action"] == "seek" and seek[-1]["beat"] > 8 and puts(page) == []


def test_a_midi_lane_draws_its_notes_drags_and_splits_them_with_no_gain_or_fades(page):
    page.click('.ln[data-lane="6"]')
    page.wait_for_selector("#tllane .lr .nt")
    assert page.locator("#tllane .lr .gl").count() == 0 and page.locator("#tllane .lr .wv").count() == 0
    r = box(page, "#tllane .lr")
    # up: no gain on a MIDI clip; the drag moves it along, or nothing
    drag(page, r["x"] + r["width"] / 2, r["y"] + r["height"] * 0.7, 0, -r["height"] * 0.3)
    page.wait_for_function("() => !window.zpktLane.state.busy")
    assert all(x["gain_db"] == 0 for p in puts(page) for x in p["regions"])
    page.evaluate("() => { window.zpktLane.state.sel = 'm1'; window.dispatchEvent(new Event('resize')); }")
    assert page.locator("#tllane .fh").count() == 0 and page.locator('#tllane .lsel [data-k="g+"]').count() == 0
    # Split at beat 4 (2 s in): the halves meet there
    page.evaluate("() => { window.zpktLine.state.pos = 4; }")
    page.wait_for_function("() => !document.querySelector('#tllane [data-k=split]').disabled")
    page.click('#tllane [data-k="split"]')
    page.wait_for_function("() => !window.zpktLane.state.busy")
    left, right = sorted(puts(page)[-1]["regions"], key=lambda x: x["at"])
    assert (left["in"], left["out"], right["in"], right["out"], right["at"]) == (0, 2, 2, 4, 4)
    assert puts(page)[-1]["track"] == 6 and page.errors == []


def test_a_lane_the_app_will_not_open_says_why_in_the_middle(page):
    page.route(
        "http://zpkt.test/api/command",
        lambda r: r.fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps({"error": "Pad at beat 0 is trimmed in Live"}),
        )
        if "lane.read" in (r.request.post_data or "")
        else r.fallback(),
    )
    page.click('.ln[data-lane="5"]')
    page.wait_for_selector("#tllane .cerr")
    assert "trimmed in Live" in page.locator("#tllane .cerr").inner_text()
    assert page.locator("#tllane .lr").count() == 0 and page.errors == []
