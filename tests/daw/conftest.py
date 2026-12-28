"""Every DAW test gets a rig data folder of its own.

None reads or writes this Mac's list of projects, trust list, settings, audio log or note of the set left in front.
A rig that keeps its caches on a fast disk (zpkt.daw.places) would otherwise get every test project's cache there
too, and a test would pass or fail by what the rig happens to trust.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from zpkt.ableton_live import config


@pytest.fixture(autouse=True)
def a_rig_data_folder_of_its_own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ZPKT_DATA_DIR", str(tmp_path / "rig-data"))
    config.rig.cache_clear()
    yield
    config.rig.cache_clear()
