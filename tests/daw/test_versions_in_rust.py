"""The tests of versions, exports and old renders once more, with the commands done by the program in Rust."""

from __future__ import annotations

import pytest

from tests.daw import test_versions
from tests.daw.test_versions import *  # noqa: F403

pytestmark = pytest.mark.skipif(not test_versions.RUST, reason="ZPKT_RUST_PROGRAM names no program")


@pytest.fixture(autouse=True)
def by_rust(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(test_versions, "BY", "rust")
