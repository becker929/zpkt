"""What a monkey test of /line/ found (8 December 2026), in WebKit against a canned app: Undo and Redo name the row
they take back and the caption says what went; a fresh load does not say an old answer; the songs sheet follows a
song opened in another tab and says when the app does not answer, then asks again; undo keys come back after a lost
connection; the lane editor keeps a gain change made just before Back, never zooms or pans past the song, and keeps
its header on screen; Esc closes only the topmost panel and cancels a name being typed; the song shows by its title."""

from __future__ import annotations

import json
import re
import time

from tests.app.test_lane_page import SONG, box, page, puts  # noqa: F401  (the fixture: the real page, a canned app)

HIST = {"t": "hist", "entries": [], "pos": 0, "can_undo": True, "can_redo": False, "checkpoints": [],
        "undo": {"id": 7, "count": 0, "values": [], "words": "mark 1"}, "redo": None}  # fmt: skip
SONGS = {"current": "S", "songs": [{"name": "S", "title": "Now", "current": True},
                                   {"name": "T", "title": "Then", "current": False}]}  # fmt: skip
PROJECTS = {"current": None, "projects": []}


def serve(got):
    return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(got))


def until(fn, s=3.0):
    end = time.time() + s
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def reload(pg):
    pg.reload()
    pg.wait_for_selector('.ln[data-lane="5"]')


def test_undo_names_the_row_and_the_caption_says_what_went(page):  # noqa: F811
    def undo(route):  # the app names the row it took back (its "words")
        body = json.loads(route.request.post_data or "{}")
        if body.get("kind") == "history.undo":
            page.sent.append(body)
            return route.fulfill(status=200, content_type="application/json",
                                 body=json.dumps({"ok": True, "entry": None, "words": "mark 1"}))  # fmt: skip
        route.fallback()

    page.route("http://zpkt.test/api/history", serve(HIST))
    page.route("http://zpkt.test/api/command", undo)
    reload(page)
    page.wait_for_function("() => document.querySelector('#lundo').getAttribute('aria-label') === 'Undo mark 1'")
    page.click("#lundo")
    page.wait_for_function("() => document.querySelector('#mqt').textContent.includes('mark 1')")
    assert "Undone" in page.locator("#mqt").inner_text()
    assert [b for b in page.sent if b.get("kind") == "history.undo"] == [
        {"kind": "history.undo", "args": {"expect": 7}}
    ]
    assert page.errors == []


def test_a_fresh_load_does_not_say_the_last_sessions_answer(page):  # noqa: F811
    old = [
        {"type": "prompt", "text": "halve the voices"},
        {"type": "message", "role": "assistant", "content": "Voices 1 is one half-speed clip again."},
        {"type": "run_end"},
    ]
    page.route(re.compile(r".*/app/ask/api/main\?kind=line$"), serve({"session": {"id": "s1"}}))
    page.route(re.compile(r".*/sessions/s1/events\?turns=1$"), serve({"events": old, "next": 3, "running": False}))
    page.route(
        re.compile(r".*/sessions/s1/stream.*"),
        lambda route: route.fulfill(status=200, content_type="text/event-stream", body=""),
    )
    reload(page)
    page.wait_for_function("() => window.zpktLine.next === 3")  # the conversation was read
    assert page.locator("#mqt").text_content() == "" and page.errors == []


def test_the_songs_sheet_follows_a_song_opened_elsewhere_and_shows_its_title(page):  # noqa: F811
    songs, other = json.loads(json.dumps(SONGS)), {}

    def arrangement(route):
        body = json.loads(route.request.post_data or "{}")
        if body.get("kind") == "arrangement.read" and other:
            return route.fulfill(status=200, content_type="application/json", body=json.dumps({**SONG, "set": "T"}))
        route.fallback()

    def events(route):
        said = f"data: {json.dumps({'t': 'song', 'name': 'T'})}\n\n" if other else ""
        route.fulfill(status=200, content_type="text/event-stream", body="retry: 200\n\n" + said)

    page.route(re.compile(r".*/api/songs$"), lambda route: serve(songs)(route))
    page.route(re.compile(r".*/api/projects$"), serve(PROJECTS))
    page.route(re.compile(r".*/events\?app=1$"), events)
    page.route("http://zpkt.test/api/command", arrangement)
    reload(page)
    page.wait_for_function("() => document.querySelector('#lset').textContent === 'Now'")  # the title, not the set
    page.click("#lset")
    page.wait_for_function("() => document.querySelector('#lsheet h3').textContent === 'Now'")
    # another tab opens T
    songs["current"] = "T"
    songs["songs"][0]["current"], songs["songs"][1]["current"] = False, True
    other["T"] = True
    page.wait_for_function("() => document.querySelector('#lsheet h3').textContent === 'Then'", timeout=5000)
    rows = page.locator("#lsheet .row2").all_inner_texts()
    assert any("Then" in r and "open" in r for r in rows) and not any("Now" in r and "open" in r for r in rows)
    assert page.locator("#lset").inner_text() == "Then" and page.errors == []


def test_after_a_lost_connection_the_keys_come_back_and_the_sheet_asks_again(page):  # noqa: F811
    down = {"on": True}

    def hist(route):
        return route.abort() if down["on"] else serve(HIST)(route)

    def cmd(route):
        body = json.loads(route.request.post_data or "{}")
        if body.get("kind") == "history.undo" and down["on"]:
            return route.abort()
        route.fallback()

    page.route("http://zpkt.test/api/history", serve(HIST))
    reload(page)
    page.wait_for_function("() => !document.querySelector('#lundo').disabled")
    page.route("http://zpkt.test/api/history", hist)
    page.route("http://zpkt.test/api/command", cmd)
    page.route(re.compile(r".*/api/songs$"), lambda route: route.abort() if down["on"] else serve(SONGS)(route))
    page.route(re.compile(r".*/api/projects$"), serve(PROJECTS))
    page.click("#lundo")
    page.wait_for_function("() => document.querySelector('#mq').className === 'bad'")
    page.wait_for_function("() => !document.querySelector('#lundo').disabled")  # not stuck off
    page.click("#lset")
    page.wait_for_selector('#lsheet [data-s="retry"]')  # not "Loading" for ever
    down["on"] = False
    page.wait_for_function("() => document.querySelector('#lsheet .rows').textContent.includes('Then')", timeout=6000)
    assert page.locator('#lsheet [data-s="retry"]').count() == 0 and page.errors == []


def test_a_gain_key_then_back_at_once_still_sends_the_change(page):  # noqa: F811
    page.click('.ln[data-lane="5"]')
    page.wait_for_selector("#tllane .lr")
    page.evaluate("() => { window.zpktLane.state.sel = 'a1'; window.dispatchEvent(new Event('resize')); }")
    page.click('#tllane [data-k="g+"]')
    page.click('#tllane [data-k="close"]')  # well within the 450 ms a run of gain keys waits
    assert until(lambda: puts(page)), "the gain change was dropped"
    (sent,) = puts(page)
    assert sent["regions"][0]["gain_db"] == 1 and page.locator("#tllane").is_hidden() and page.errors == []


def test_the_lane_editor_stays_inside_the_song(page):  # noqa: F811
    page.click('.ln[data-lane="5"]')
    page.wait_for_selector("#tllane .lr")
    p = box(page, "#tllane .lplot")
    page.mouse.move(p["x"] + p["width"] / 2, p["y"] + p["height"] / 2)
    for _ in range(8):
        page.mouse.wheel(4000, 0)
    end = 16 * 4 + 4  # the song's 16 bars and one more
    v = page.evaluate("() => window.zpktLane.state.view")
    assert v[0] >= 0 and v[1] <= end + 1e-6, v
    for _ in range(10):
        page.click('#tllane [data-k="out"]')
    v = page.evaluate("() => window.zpktLane.state.view")
    assert v[0] >= 0 and v[1] - v[0] <= end + 1e-6, v


def test_escape_closes_the_topmost_panel_and_cancels_a_name(page):  # noqa: F811
    page.click('.trk .rg[data-r="t5@0"]')
    page.wait_for_selector("#tlclip .ch")
    page.evaluate("() => window.zpktLane.open(5, 'Fills 1', '#3a7')")
    page.wait_for_selector("#tllane .ch")
    page.keyboard.press("Escape")
    assert page.locator("#tllane").is_hidden() and page.locator("#tlclip").is_visible()
    page.keyboard.press("Escape")
    assert page.locator("#tlclip").is_hidden()
    page.click("#lset")
    page.click('#lsheet [data-s="saveas"]')
    page.locator("#lsname").press("Escape")
    page.wait_for_selector('#lsheet [data-s="save"]')
    assert page.locator("#lsname").count() == 0 and page.errors == []


def test_a_focused_lane_name_never_scrolls_the_lane_editors_header_away(page):  # noqa: F811
    many = {**SONG, "tracks": [
        {"id": f"t{k}", "name": f"Lane {k}", "color": "#3a7", "muted": False, "midi": False, "drum_rack": False,
         "lane": True, "regions": [{"id": f"t{k}@0", "start": 0, "end": 8, "name": "Pad", "color": "#3a7", "muted": False}]}
        for k in range(5, 65)]}  # fmt: skip

    def arrangement(route):
        body = json.loads(route.request.post_data or "{}")
        if body.get("kind") == "arrangement.read":
            return route.fulfill(status=200, content_type="application/json", body=json.dumps(many))
        route.fallback()

    page.set_viewport_size({"width": 390, "height": 844})
    page.route("http://zpkt.test/api/command", arrangement)
    reload(page)
    frame = "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    tops = "() => ['#tl', '#tlrows', '.trks'].map(s => document.querySelector(s).scrollTop)"
    page.click('[data-z="tall"]')
    page.click('[data-z="tall"]')  # zoomed in on the tracks: the last lane is below the view
    page.focus('.ln[data-lane="64"]')
    page.evaluate(frame)
    assert page.evaluate(tops) == [0, 0, 0]  # no hidden scroll; the lane was brought into the view instead
    row, trks = box(page, '.ln[data-lane="64"]'), box(page, ".trks")
    assert trks["y"] - 1 <= row["y"] and row["y"] + row["height"] <= trks["y"] + trks["height"] + 1
    page.evaluate("() => { document.querySelector('#tl').scrollTop = 407; }")  # as the monkey found it
    page.evaluate(frame)
    assert page.evaluate(tops) == [0, 0, 0]
    page.keyboard.press("Enter")
    page.wait_for_selector("#tllane .ch")
    tl, back = box(page, "#tl"), box(page, '#tllane [data-k="close"]')
    assert back["y"] >= tl["y"] - 1 and back["y"] + back["height"] <= 844 and page.errors == []


def test_an_open_from_another_page_makes_the_songs_sheet_wait(page):  # noqa: F811
    """The app says when an open starts and ends ({"t": "busy"}), so every page's keys wait, not only the asker's."""
    said = {"what": "Opening"}

    def events(route):
        route.fulfill(status=200, content_type="text/event-stream",
                      body="retry: 200\n\n" + f"data: {json.dumps({'t': 'busy', 'what': said['what']})}\n\n")  # fmt: skip

    page.route(re.compile(r".*/api/songs$"), serve(SONGS))
    page.route(re.compile(r".*/api/projects$"), serve(PROJECTS))
    page.route(re.compile(r".*/events\?app=1$"), events)
    reload(page)
    page.click("#lset")
    page.wait_for_function(
        "() => (document.querySelector('#lsheet .busy[role=status]') || {}).textContent === 'Opening'"
    )
    assert page.locator('#lsheet [data-s="open"]').first.is_disabled()
    said["what"] = ""  # the open is over
    page.wait_for_function("() => !document.querySelector('#lsheet .busy[role=status]')", timeout=5000)
    assert page.locator('#lsheet [data-s="open"]').first.is_enabled() and page.errors == []


def test_a_lane_name_opens_on_the_lift_even_when_the_rows_redraw_first(page):  # noqa: F811
    # iOS sends the click up to 300 ms after the lift; a redraw in between left it on a name no longer there
    reload(page)
    page.evaluate("""() => {
      const ln = document.querySelector('.ln[data-lane="5"]'), r = ln.getBoundingClientRect();
      const at = {bubbles: true, pointerId: 9, isPrimary: true, pointerType: 'touch', clientX: r.x + 9, clientY: r.y + 4};
      ln.dispatchEvent(new PointerEvent('pointerdown', at));
      window.dispatchEvent(new Event('resize'));  // the rows are drawn anew: the name touched is gone
      document.querySelector('#tlrows').dispatchEvent(new PointerEvent('pointerup', at));
    }""")
    page.wait_for_selector("#tllane .ch")
    page.mouse.click(5, 5)  # the click iOS sends after the lift presses nothing
    assert page.locator("#tllane .ch").count() == 1 and page.errors == []
