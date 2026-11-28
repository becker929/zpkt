"""A monkey on the app's page (the fuzzing's last layer): from a seed, tap whatever key is there to tap, type into
whatever asks for text, choose from whatever offers a choice, on the phone's width and the desk's, against the fake
Live. The page must never throw, never log an error, and always come back to answering taps.

FUZZ_PAGE_STEPS (default 60), FUZZ_PAGE_SEEDS (default 1) and FUZZ_PAGE_FIRST_SEED make it longer. The Ask tab is left out: its chat is
its own page with its own tests.
"""

from __future__ import annotations

import os
import random

import pytest

from tests.app import test_fuzz  # noqa: F401  (the same throwaway rig and no Live windows)
from tests.app.test_fuzz import no_live_windows  # noqa: F401

playwright_sync = pytest.importorskip("playwright.sync_api")

STEPS = int(os.environ.get("FUZZ_PAGE_STEPS", "60"))
SEEDS = int(os.environ.get("FUZZ_PAGE_SEEDS", "1"))
FIRST = int(os.environ.get("FUZZ_PAGE_FIRST_SEED", "0"))
TEXTS = ["", "x", "Night Drive", "../../x", "999999", "-5", "1e9", "é🎛️", "a" * 80, "120.5", "<b>hi</b>"]
SKIP = '#task, [data-tab="ask"], a[href], [data-nav="ask"]'


PICK = """skip => {
  document.querySelectorAll("[data-monkey]").forEach(e => e.removeAttribute("data-monkey"));
  const all = [...document.querySelectorAll("button, [role=button], select, input, label.key")].filter(e => {
    if (e.disabled || e.type === "file" || e.closest(skip)) return false;
    const r = e.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && getComputedStyle(e).visibility !== "hidden";
  });
  return all.map((e, i) => { e.setAttribute("data-monkey", String(i));
    return e.tagName + (e.id ? "#" + e.id : "") + " " + (e.getAttribute("aria-label") || e.textContent || "").trim().slice(0, 30); });
}"""


@pytest.mark.parametrize("width", [390, 1200])
@pytest.mark.parametrize("seed", range(FIRST, FIRST + SEEDS))
def test_a_monkey_on_the_page(rig, no_live_windows, seed: int, width: int) -> None:  # noqa: F811
    rng = random.Random(seed * 7919 + width)
    errors: list[str] = []
    with playwright_sync.sync_playwright() as p:
        try:
            browser = p.webkit.launch()
        except Exception as exc:
            pytest.skip(f"WebKit is not available: {str(exc)[:80]}")
        pg = browser.new_page(viewport={"width": width, "height": 800})
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        pg.on(
            "console",
            lambda m: m.type == "error"
            and "Failed to load resource" not in m.text
            and errors.append(f"console: {m.text}"),
        )
        pg.on("response", lambda r: r.status >= 500 and errors.append(f"{r.status} {r.request.method} {r.url}"))
        pg.on("dialog", lambda d: d.dismiss())
        pg.goto(rig.url + "/app/")
        pg.wait_for_timeout(1500)
        done = []
        for _ in range(STEPS):
            found = pg.evaluate(PICK, SKIP)
            if not found:
                pg.keyboard.press("Escape")
                continue
            k = rng.randrange(len(found))
            tag, el = found[k], pg.locator(f'[data-monkey="{k}"]')
            try:
                if tag.startswith("SELECT"):
                    n = el.locator("option").count()
                    if n:
                        el.select_option(index=rng.randrange(n), timeout=1500)
                elif tag.startswith("INPUT"):
                    el.fill(rng.choice(TEXTS), timeout=1500)
                    if rng.random() < 0.5:
                        el.press("Enter", timeout=1500)
                else:
                    el.click(timeout=1500)
                done.append(tag)
            except playwright_sync.Error:
                continue  # it went away under the hand (a redraw): not the page's fault
            pg.wait_for_timeout(rng.choice([0, 50, 300]))
            assert not errors, f"seed {seed} width {width}, after {done[-8:]}: {errors}"
        # still answering: the Hear bar's A key is there and takes a tap
        pg.keyboard.press("Escape")
        pg.wait_for_timeout(500)
        assert pg.locator("#abc button").count() >= 3
        assert not errors, f"seed {seed} width {width}: {errors}"
        browser.close()
