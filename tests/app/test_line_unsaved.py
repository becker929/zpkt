"""Opening a project over a set with changes the app cannot save (8 December 2026: the open hung on Live's
"Save changes?" prompt). The songs sheet on /line/, in WebKit against a canned app: a 409 that names the set turns
the sheet's keys into "Open without saving" and "Stay"; the first sends the same open again, dropping the changes."""

from __future__ import annotations

import json

from tests.app.test_lane_page import page  # noqa: F401  (the fixture: the real page, a canned app)

PROJECTS = {"current": "HW9", "projects": [{"id": "HW9", "title": "Nine", "state": "open", "steps": [
    {"key": "collage", "numeral": "I", "title": "Collage", "set": "song_nine", "exists": True, "open": False}]}]}  # fmt: skip
SONGS = {"current": "S", "songs": [{"name": "S", "title": "Now", "desk": False, "current": True}]}


def lists(pg):
    def serve(got):
        return lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(got))

    pg.route("http://zpkt.test/api/songs", serve(SONGS))
    pg.route("http://zpkt.test/api/projects", serve(PROJECTS))


def test_an_open_over_unsaved_changes_asks_once_then_opens_without_saving(page):  # noqa: F811
    tries = []

    def api(route):
        body = json.loads(route.request.post_data or "{}")
        page.sent.append(body)
        if body.get("kind") == "project.open":
            tries.append(body["args"])
            if body["args"].get("unsaved") != "discard":
                no = {"error": "open: Untitled has unsaved changes", "unsaved": "Untitled"}
                return route.fulfill(status=409, content_type="application/json", body=json.dumps(no))
            return route.fulfill(
                status=200, content_type="application/json", body=json.dumps({"ok": True, "name": "song_nine"})
            )
        route.fallback()

    page.route("http://zpkt.test/api/command", api)
    lists(page)
    page.locator("#lset").click()
    page.locator('#lsheet [data-s="popen"]').click()
    page.wait_for_selector('#lsheet [data-s="discard"]')
    assert "Untitled" in page.locator("#lsheet .unsaved").inner_text()
    assert page.locator('#lsheet [data-s="popen"]').count() == 0  # one question at a time
    page.locator('#lsheet [data-s="discard"]').click()
    page.wait_for_function("() => document.querySelector('#lsheet').hidden")
    assert tries == [{"id": "HW9", "step": "collage"}, {"id": "HW9", "step": "collage", "unsaved": "discard"}]
    assert page.errors == []


def test_stay_puts_the_song_keys_back(page):  # noqa: F811
    def api(route):
        body = json.loads(route.request.post_data or "{}")
        if body.get("kind") == "project.open":
            no = {"error": "x", "unsaved": "Untitled"}
            return route.fulfill(status=409, content_type="application/json", body=json.dumps(no))
        route.fallback()

    page.route("http://zpkt.test/api/command", api)
    lists(page)
    page.locator("#lset").click()
    page.locator('#lsheet [data-s="popen"]').click()
    page.locator('#lsheet [data-s="keep"]').click()
    assert page.locator('#lsheet [data-s="popen"]').count() == 1 and page.locator("#lsheet .unsaved").count() == 0
