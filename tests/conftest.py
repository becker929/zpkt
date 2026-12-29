"""Shared pytest setup: which tests need a browser, and `--shard i/n`, which runs one of n parts of the suite (CI runs
the parts side by side).

A test that uses the `browser` or `webkit` fixture (tests/app/conftest.py) is marked `browser` by itself; one that
starts a browser of its own says `@pytest.mark.browser`. CI runs `-m browser` in the job that installs WebKit and
`-m "not browser"` everywhere else, so a new page test is run without naming its file anywhere.

Those tests skip when WebKit is missing, which is right on a laptop. CI sets ZPKT_REQUIRE_BROWSER=1 in the job that has
it, so a broken install turns red rather than green. A test that skips for want of a browser and is not marked fails
everywhere: CI would never have run it.
"""

from __future__ import annotations

import os
from collections.abc import Generator
from typing import Any

import pytest
from hypothesis import settings

# A test's render starts no process that stays (zpkt.daw.keep.start); the test of that asks for it.
os.environ["ZPKT_DAW_KEEP"] = "off"
# Python does `zpkt daw` in the tests, also where somebody has built the program. A test of that switches it on.
os.environ["ZPKT_DAW_RUST"] = "off"

# One profile for every property test: few examples and no per-example deadline (the machine is shared and busy).
settings.register_profile("zpkt", max_examples=50, deadline=None)
settings.load_profile("zpkt")

BROWSER_WORDS = ("webkit", "playwright")
BROWSER_FIXTURES = {"browser", "webkit"}


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--shard", default="", help="i/n: run only part i (1..n) of n; each test belongs to one part")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "browser: needs WebKit (set by itself for a test that uses the browser fixture)")


def pytest_itemcollected(item: pytest.Item) -> None:
    if BROWSER_FIXTURES & set(getattr(item, "fixturenames", ())):
        item.add_marker("browser")


def part(items: list[Any], i: int, n: int) -> list[Any]:
    """Part i of n: every n-th test. A file whose tests are slow is so spread over all parts, which then take about
    as long as each other."""
    return items[i - 1 :: n]


@pytest.hookimpl(trylast=True)  # after -m and -k have left out theirs: the parts share what is really run
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    raw = config.getoption("--shard")
    if not raw:
        return
    try:
        i, n = (int(x) for x in str(raw).split("/"))
    except ValueError:
        raise pytest.UsageError(f"--shard takes i/n, like 2/4, not {raw!r}") from None
    if not 1 <= i <= n:
        raise pytest.UsageError(f"--shard {raw}: i is 1..n")
    keep = part(items, i, n)
    chosen = {id(it) for it in keep}
    gone = [it for it in items if id(it) not in chosen]
    if gone:
        config.hook.pytest_deselected(items=gone)
    items[:] = keep


def browser_required() -> bool:
    return os.environ.get("ZPKT_REQUIRE_BROWSER", "") not in ("", "0")


def is_browser_skip(reason: str) -> bool:
    low = reason.lower()
    return any(word in low for word in BROWSER_WORDS)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, Any, None]:
    outcome = yield
    report = outcome.get_result()
    if not report.skipped or hasattr(report, "wasxfail"):  # an expected failure is reported as a skip
        return
    longrepr = report.longrepr
    reason = longrepr[2] if isinstance(longrepr, tuple) else str(longrepr)
    if not is_browser_skip(reason):
        return
    marked = item.get_closest_marker("browser") is not None
    if browser_required() or not marked:
        report.outcome = "failed"
        report.longrepr = (
            f"ZPKT_REQUIRE_BROWSER is set, but the browser test was skipped: {reason}"
            if marked
            else f"this test needs a browser and does not say so (@pytest.mark.browser), so CI never runs it: {reason}"
        )


@pytest.fixture(autouse=True)
def plain_cli_help(monkeypatch: pytest.MonkeyPatch) -> None:
    """--help as plain text in every test. Typer draws Rich panels with colour codes when GITHUB_ACTIONS is set,
    so a help test that passes on a Mac would fail in CI."""
    import typer.core

    monkeypatch.setattr(typer.core, "HAS_RICH", False)


@pytest.fixture(autouse=True)
def no_app_running_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test sees no zpkt app, whether or not one runs on this Mac (it does on the rig): a change sent --direct is
    refused while the app runs (cli_options.connect), and a test of that says so itself."""
    monkeypatch.setenv("ZPKT_DIRECT_OVER_APP", "1")


@pytest.fixture(autouse=True)
def no_foreign_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty screen for zpkt.ableton_live.sysprompts in every test: session.check and rig.check list foreign prompts
    through System Events, which no test may run. Tests of the detector replace `_read` again."""
    from zpkt.ableton_live import sysprompts

    monkeypatch.setattr(sysprompts, "_read", lambda: "front=Live")
