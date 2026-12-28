"""Shared pytest setup: in CI a browser test that cannot run fails instead of skipping, and `--shard i/n` runs one
of n parts of the suite (CI runs the parts side by side).

The Playwright tests skip when WebKit (or the playwright package) is missing, which is right on a laptop. CI sets
ZPKT_REQUIRE_BROWSER=1 in the job that installs the browser, so a broken install turns red rather than green.
"""

from __future__ import annotations

import os
import zlib
from collections.abc import Generator
from typing import Any

import pytest
from hypothesis import settings

# One profile for every property test: few examples and no per-example deadline (the machine is shared and busy).
settings.register_profile("zpkt", max_examples=50, deadline=None)
settings.load_profile("zpkt")

BROWSER_WORDS = ("webkit", "playwright")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        default="",
        help="i/n: run only part i (1..n) of n; each test belongs to one part by a hash of its id",
    )


def shard_of(nodeid: str, n: int) -> int:
    """1..n, the same on every machine and every xdist worker."""
    return zlib.crc32(nodeid.encode()) % n + 1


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
    keep = [it for it in items if shard_of(it.nodeid, n) == i]
    gone = [it for it in items if shard_of(it.nodeid, n) != i]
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
    if not browser_required() or not report.skipped:
        return
    longrepr = report.longrepr
    reason = longrepr[2] if isinstance(longrepr, tuple) else str(longrepr)
    if is_browser_skip(reason):
        report.outcome = "failed"
        report.longrepr = f"ZPKT_REQUIRE_BROWSER is set, but the browser test was skipped: {reason}"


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
