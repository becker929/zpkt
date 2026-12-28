"""The projects in the Songs sheet, at a phone's size (WebKit)."""

from __future__ import annotations

import pytest

from zpkt.ableton_live import config

playwright_sync = pytest.importorskip("playwright.sync_api")

from tests.app.test_layout import browser, open_app  # noqa: E402, F401  (the fixture)


def test_a_project_is_one_row_of_seven_steps_and_nothing_scrolls(browser, rig):  # noqa: F811
    name = rig.desk.settings.set_name
    for ident, text in (
        ("HW9", f'title = "Nine"\n[steps.collage]\nset = "{name}"\n'),
        ("HW8", 'title = "Eight"\nstate = "released"\n[steps.mix]\nset = "not_there"\n'),
    ):
        folder = config.rig().projects / ident
        folder.mkdir(parents=True)
        (folder / "project.toml").write_text(text)
    pg, errors = open_app(browser, rig, 375)
    pg.locator("#setname").click()
    pg.wait_for_selector("#projs .projrow")
    rows = pg.locator("#projs .projrow")
    assert rows.count() == 2 and "released" in rows.nth(0).inner_text()
    nine = rows.nth(1)
    keys = nine.locator(".projsteps .key")
    assert keys.all_inner_texts() == ["I", "II", "III", "IV", "V", "VI", "VII"]
    assert keys.nth(0).get_attribute("aria-pressed") == "true"  # the open set's step
    assert keys.nth(1).get_attribute("data-projnext") == "drums" and keys.nth(1).is_enabled()  # the next one starts it
    assert all(keys.nth(i).is_disabled() for i in range(2, 7))
    assert rows.nth(0).locator(".projsteps .key:enabled").count() == 0  # a set with no file opens nothing
    box = pg.evaluate(
        "() => { const s = document.querySelector('#sheet'), r = document.querySelector('#projs').getBoundingClientRect();"
        " return {over: document.documentElement.scrollWidth - innerWidth, inside: r.right <= s.getBoundingClientRect().right + 1,"
        " small: [...document.querySelectorAll('.projsteps .key')].filter(k => k.getBoundingClientRect().height < 44).length}; }"
    )
    assert box == {"over": 0, "inside": True, "small": 0} and errors == []
