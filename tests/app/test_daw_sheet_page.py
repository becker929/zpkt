"""The page of a blind test (/daw/sheet): on a phone, and closed to everybody but the person. All of it is invented."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from tests.app.test_daw_examples_page import PHONES, raw
from zpkt.app.adapters.daw import PlansMount, SheetMount
from zpkt.daw import sheet

PAGE = "/daw/sheet"
ROWS = [
    {"id": f"a{n}", "ask": ask, "options": [{"steps": ["Lower the Hats by 2 dB in bars 33 to 64", "Raise the Kick by 1 dB"], "whose": ["one"]},
                                            {"steps": ["Mute the Clap"], "whose": ["other"]}, {"steps": [], "whose": ["third"]}]}
    for n, ask in enumerate(["The drop feels weak", "Make it sleepier", "Let it end like a sigh"])
]  # fmt: skip


@pytest.fixture
def app(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(tmp_path / "config"))
    rig.desk.settings = dataclasses.replace(rig.desk.settings, page_secret_file=tmp_path / "page-secret")
    rig.desk.mounts.add(PAGE, SheetMount())
    rig.desk.mounts.add("/daw/plans", PlansMount())  # it has the look of both
    sheet.make("invented", "Which of these would you want to hear?", ROWS, 2)
    return rig


def test_only_a_tap_on_the_page_counts(app: Any) -> None:
    cookie = {"Cookie": raw(app, "GET", PAGE, {})[2]["Set-Cookie"].split(";")[0]}
    page = {**cookie, "Origin": app.url}
    assert raw(app, "GET", f"{PAGE}/next.json", {})[0] == 401
    got = raw(app, "GET", f"{PAGE}/next.json", cookie)[1]
    assert b"other" not in got and json.loads(got)["left"] == 3  # it doesn't say whose plan it is
    for nobody in ({}, cookie):
        assert raw(app, "POST", f"{PAGE}/answer", nobody, {"id": "a0", "good": [0]})[0] == 401
    for body, code in (
        ({"id": "a9", "good": []}, 409),
        ({"id": "a0", "good": [3]}, 409),
        ({"id": "a0"}, 400),
        ([], 400),
    ):
        assert raw(app, "POST", f"{PAGE}/answer", page, body)[0] == code, body
    assert sheet.answers("invented") == []


@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_a_few_taps_on_a_phone(app: Any, browser: Any, viewport: Any) -> None:
    pg = browser.new_context(viewport=viewport).new_page()
    pg.goto(app.url + PAGE)
    pg.get_by_text("The drop feels weak").wait_for()
    assert pg.locator("#left").inner_text() == "1 of 2" and pg.locator("#next").inner_text() == "None of these"
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    small = "all => all.filter(b => b.offsetParent && (b.offsetHeight < 44 || b.offsetWidth < 44)).map(b => b.id)"
    assert pg.locator("button").evaluate_all(small) == []
    pg.get_by_label("Anything else").fill("but gentler")
    pg.get_by_text("Raise the Kick by 1 dB").click()
    pg.get_by_text("Change nothing").click()
    pg.get_by_role("button", name="These 2 are good").click()
    pg.get_by_text("Make it sleepier").wait_for()
    pg.get_by_role("button", name="None of these").click()
    pg.get_by_text("enough for a first answer").wait_for()
    assert sheet.answers("invented") == [{"id": "a0", "good": ["one", "third"]}, {"id": "a1", "good": []}]
    pg.get_by_role("button", name="Undo").click()
    pg.get_by_text("Make it sleepier").wait_for()
    pg.get_by_role("button", name="None of these").click()
    pg.get_by_role("button", name="1 more").click()
    pg.get_by_text("Let it end like a sigh").wait_for()
    assert pg.locator("#left").inner_text() == "1 of 1"
    pg.get_by_text("Mute the Clap").click()
    pg.get_by_role("button", name="This one is good").click()
    pg.get_by_text("That was the last one").wait_for()
