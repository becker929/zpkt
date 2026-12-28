"""The CI guard that turns a skipped browser test into a failure (tests/conftest.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import browser_required, is_browser_skip, part

pytest_plugins = ["pytester"]


def test_browser_skip_reasons_are_recognised():
    assert is_browser_skip("WebKit is not available: Executable doesn't exist")
    assert is_browser_skip("Skipped: could not import 'playwright.sync_api'")
    assert not is_browser_skip("no MiniLab on this machine")


@pytest.mark.parametrize(("value", "expected"), [("", False), ("0", False), ("1", True), ("yes", True)])
def test_switch_reads_the_environment(monkeypatch, value, expected):
    monkeypatch.setenv("ZPKT_REQUIRE_BROWSER", value)
    assert browser_required() is expected


def test_the_parts_hold_every_test_once():
    items = list(range(11))
    parts = [part(items, i, 4) for i in (1, 2, 3, 4)]
    assert sorted(x for p in parts for x in p) == items and [len(p) for p in parts] == [3, 3, 3, 2]


PAGES = """
import pytest

@pytest.fixture()
def browser():
    pytest.skip("WebKit is not available: no such file")

def test_page(browser): ...
def test_no_page(): ...
def test_one_that_does_not_say_so():
    pytest.skip("WebKit is not available: no such file")
"""


@pytest.fixture()
def suite(pytester, monkeypatch):
    monkeypatch.delenv("ZPKT_REQUIRE_BROWSER", raising=False)
    pytester.makeconftest(Path(__file__).with_name("conftest.py").read_text())
    pytester.makepyfile(test_pages=PAGES)
    return lambda *args: pytester.runpytest_subprocess("-p", "no:cacheprovider", *args)


def test_a_browser_fixture_marks_its_test_and_an_unmarked_skip_fails(suite, monkeypatch):
    suite("-m", "not browser", "-k", "test_no_page").assert_outcomes(passed=1, deselected=2)
    suite("-m", "browser").assert_outcomes(skipped=1, deselected=2)  # a laptop without WebKit
    unmarked = suite("-k", "say_so")
    unmarked.assert_outcomes(failed=1, deselected=2)
    unmarked.stdout.fnmatch_lines(["*does not say so*"])
    monkeypatch.setenv("ZPKT_REQUIRE_BROWSER", "1")
    suite("-m", "browser").assert_outcomes(errors=1, deselected=2)  # an error: it stops in the fixture
