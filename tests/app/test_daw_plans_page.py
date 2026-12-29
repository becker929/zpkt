"""The page of plans (/daw/plans): on a phone, and closed to everybody but the person. All of it is invented."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from tests.app.test_daw_examples_page import PHONES, raw
from zpkt.app.adapters.daw import PlansMount
from zpkt.daw import planlog, plans

PAGE = "/daw/plans"


@pytest.fixture
def app(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(tmp_path / "config"))
    rig.desk.settings = dataclasses.replace(rig.desk.settings, page_secret_file=tmp_path / "page-secret")
    rig.desk.mounts.add(PAGE, PlansMount())
    return rig


def test_only_a_tap_on_the_page_counts(app: Any) -> None:
    cookie = {"Cookie": raw(app, "GET", PAGE, {})[2]["Set-Cookie"].split(";")[0]}
    page = {**cookie, "Origin": app.url}
    assert raw(app, "GET", f"{PAGE}/next.json", {})[0] == 401
    assert json.loads(raw(app, "GET", f"{PAGE}/next.json", cookie)[1])["plan"]["id"] == "t0"
    for path, body in (
        ("/answer", {"id": "t0", "answer": "neither"}),
        ("/undo", {}),
        ("/again", {}),
        ("/step", {"text": "a"}),
    ):
        for nobody in ({}, cookie):
            assert raw(app, "POST", PAGE + path, nobody, body)[0] == 401
    for body, code in (
        ({"id": "t0", "answer": "yes"}, 409),
        ({"id": "t0", "answer": "keep", "steps": []}, 409),
        ({}, 400),
        ([], 400),
    ):
        assert raw(app, "POST", f"{PAGE}/answer", page, body)[0] == code, body
    assert raw(app, "GET", f"{PAGE}/plans.html", cookie)[0] == 404 and planlog.events(planlog.TRYOUT) == []


@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_a_plan_is_changed_heard_and_kept_on_a_phone(app: Any, browser: Any, viewport: Any) -> None:
    pg = browser.new_context(viewport=viewport).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.get_by_text("The drop doesn't hit").wait_for()
    texts, keep = pg.locator("#steps .text"), pg.locator("#keep")
    assert texts.count() == 3 and keep.inner_text() == "Keep this plan"
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    small = (
        "all => all.filter(b => b.offsetParent && (b.offsetHeight < 44 || b.offsetWidth < 44)).map(b => b.outerHTML)"
    )
    assert pg.locator("button").evaluate_all(small) == []

    pg.get_by_role("button", name="Less: by, step 1").click()  # a number by a tap, and its words follow
    pg.get_by_text("Lower the Hats by 2.5 dB in bars 33 to 64").wait_for()
    assert keep.inner_text() == "Keep, with my changes"
    pg.get_by_role("button", name="Lower the Pad").click()  # a step in other words
    pg.get_by_label("in your own words", exact=False).first.fill("pad down a little in the drop")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth") and keep.is_disabled()
    pg.get_by_role("button", name="Remove", exact=True).click()
    pg.get_by_role("button", name="Add a step").click()
    pg.locator("#step").fill("Turn the Ride down a little")
    pg.get_by_role("button", name="Done").click()
    pg.get_by_text("By how much?").wait_for()
    pg.get_by_role("button", name="2 dB quieter?").click()
    pg.get_by_text("Lower the Ride by 2 dB").wait_for()
    assert texts.all_inner_texts() == [
        "Lower the Hats by 2.5 dB in bars 33 to 64",
        "Raise the Kick by 1.5 dB",
        "Lower the Ride by 2 dB",
    ]

    pg.locator("#where", has_text="bars 31 to 34").wait_for()
    gains = pg.evaluate("S.gains")
    assert (
        set(gains) == {"before", "plan", "agent"} and gains["before"] == 0 and gains["plan"] != 0
    )  # as loud as the others
    pg.get_by_role("button", name="With the plan").click()
    pg.get_by_role("button", name="Before", exact=True).click()
    assert (
        pg.locator("[data-v=before]").get_attribute("aria-pressed") == "true"
        and pg.locator("#play").inner_text() == "■"
    )
    pg.get_by_label("Anything else").fill("more subtle")
    bar = pg.locator("#tap button").evaluate_all("all => all.map(b => b.getBoundingClientRect().bottom)")
    assert len(bar) == 3 and max(bar) <= viewport["height"]
    keep.click()

    pg.get_by_text("Vocal is buried").wait_for()
    (one,) = planlog.records(planlog.TRYOUT)
    assert [op["do"] for op in one["changes"][0]["ops"]] == ["remove", "number", "add"] and one["changes"][0][
        "words"
    ] == "more subtle"
    assert {row["id"] for row in one["picks"][0]["among"]} == {"as it was", "t0/plan"} and one["picks"][0][
        "picked"
    ] == "t0/plan"

    pg.get_by_role("button", name="Undo").click()  # it is there again, with what was changed
    pg.get_by_text("Lower the Ride by 2 dB").wait_for()
    assert pg.locator("#words").input_value() == "more subtle" and plans.state()["done"] == 0
    pg.get_by_role("button", name="Use these steps").click()
    assert texts.all_inner_texts() == ["Lower the Hats by 2 dB in bars 33 to 64", "Raise the Kick by 1 dB"]
    pg.locator("#words").fill("")
    pg.get_by_role("button", name="Wrong idea").click()
    pg.get_by_label("What did they mean?").fill("shorter, not quieter")
    pg.get_by_role("button", name="Save: wrong idea").click()
    pg.get_by_text("Vocal is buried").wait_for()
    assert planlog.records(planlog.TRYOUT)[0]["verdicts"][0]["what"] == "wrong idea"

    for _ in range(3):
        before = pg.locator("#message").inner_text()
        pg.get_by_role("button", name="Later").click()
        pg.wait_for_function("was => document.querySelector('#message').innerText !== was", arg=before)
    while pg.locator("#none").is_hidden():
        before = pg.locator("#left").inner_text()
        pg.get_by_role("button", name="nothing to do", exact=False).click()
        pg.wait_for_function("was => document.querySelector('#left').innerText !== was", arg=before)
    pg.get_by_role("button", name="Start over").click()
    pg.get_by_text("The drop doesn't hit").wait_for()
    assert wrong == []


def test_a_look(app: Any, browser: Any) -> None:
    import base64

    pg = browser.new_context(viewport=PHONES[0], device_scale_factor=2).new_page()
    pg.goto(app.url + PAGE)
    pg.locator("#where", has_text="bars").wait_for()
    shots = [pg.screenshot(type="jpeg", quality=60, full_page=True)]
    pg.get_by_role("button", name="Lower the Hats").first.click()
    shots.append(pg.screenshot(type="jpeg", quality=60, full_page=True))
    pg.get_by_role("button", name="Done").click()
    print("GAINS", pg.evaluate("S.gains"))
    pg.get_by_role("button", name="Later").click()
    pg.get_by_text("Vocal is buried").wait_for()
    pg.get_by_role("button", name="Later").click()
    pg.get_by_text("Add a riser").wait_for()
    pg.locator("#where", has_text="can't be heard").wait_for()
    shots.append(pg.screenshot(type="jpeg", quality=60, full_page=True))
    print("GAINS", pg.evaluate("S.gains"))
    for n, shot in enumerate(shots):
        text = base64.b64encode(shot).decode()
        for k in range(0, len(text), 3000):
            print(f"SHOT{n} {k // 3000} {text[k : k + 3000]}")
    raise AssertionError("a look")
