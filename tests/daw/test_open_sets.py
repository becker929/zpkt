"""scripts/open_sets.py without Live: what it opens, and what it says of a Live that quits or stays."""

from __future__ import annotations

import contextlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.daw.test_liveset import a_set
from zpkt.ableton_live import als
from zpkt.daw import edits, importer, liveset

FILE = Path(__file__).parents[2] / "scripts" / "open_sets.py"


@pytest.fixture
def script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The script beside a Live of three lines: a set with "bad" in its name makes it quit 5 s after it loaded."""
    spec = importlib.util.spec_from_file_location("open_sets", FILE)
    assert spec is not None and spec.loader is not None
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    live: dict[str, Any] = {"now": 0.0, "set": None, "opened": 0.0, "log": []}

    def running() -> bool:
        return bool(live["set"]) and not ("bad" in live["set"] and live["now"] - live["opened"] > 8)

    def opened(argv: list[str], **_how: Any) -> None:
        live.update(set=Path(argv[-1]).stem, opened=live["now"])
        live["log"].append(live["set"])

    # names of the script's own, so the modules everybody else uses stay as they are
    made.time = SimpleNamespace(  # type: ignore[attr-defined]
        sleep=lambda s: live.update(now=live["now"] + s), monotonic=lambda: live["now"]
    )
    made.subprocess = SimpleNamespace(run=opened)  # type: ignore[attr-defined]
    rig = SimpleNamespace(live_app="Live", set_path=lambda n: tmp_path / f"{n}.als")
    made.config = SimpleNamespace(rig=lambda: rig)  # type: ignore[attr-defined]
    made.hold = SimpleNamespace(using_live=lambda _what, wait_s: contextlib.nullcontext())  # type: ignore[attr-defined]
    for name, does in (
        ("live_running", running), ("log_size", lambda: 0), ("log_since", lambda _at: []), ("open_dialogs", lambda: 0),
        ("set_window", lambda: live["set"] if live["now"] - live["opened"] > 3 else None),
        ("quit_live", lambda _report, keep: live.update(set=None)),
    ):  # fmt: skip
        monkeypatch.setattr(made.rig, name, does)
    monkeypatch.setattr(made.crash, "reports", lambda: [Path("Live-1.ips")] if live["set"] and not running() else [])
    monkeypatch.setattr(made.crash, "line", lambda file, _frames: f"{file.name}: 12, Live 0xff")
    made.live, made.folder = live, tmp_path
    return made


def test_it_says_which_set_live_quits_on_and_leaves_live_closed(script: Any, capsys: Any) -> None:
    for name in ("lab_export_good", "lab_export_bad"):
        (script.folder / f"{name}.als").touch()
    assert script.main(["lab_export_good", "lab_export_bad"]) == 0
    said = capsys.readouterr().out.split("RESULT\n")[1].splitlines()
    assert said == [
        "lab_export_good: stayed open for 45 s after it had loaded",
        "lab_export_bad: QUIT 5 s after it had loaded", "  Live-1.ips: 12, Live 0xff",
    ]  # fmt: skip
    assert script.live["set"] is None


def test_it_opens_nothing_while_live_is_open_and_never_a_song(script: Any, capsys: Any) -> None:
    (script.folder / "song.als").touch()
    assert script.main(["song"]) == 2 and "nothing was opened" in capsys.readouterr().out
    script.live["set"] = "song"
    assert script.main(["lab_export_good"]) == 2 and "Close it first" in capsys.readouterr().out
    assert script.live["log"] == []


def test_the_set_it_writes_holds_new_parts_and_no_fault(script: Any, tmp_path: Path) -> None:
    source, _wav = a_set(tmp_path)
    project = importer.from_als(source, tmp_path / "proj")
    lines = script.edits_for(project)
    assert "mi: cut 1 2" in lines and "+track In3 audio" in lines
    made = liveset.export(edits.apply(project, lines), tmp_path / "lab_export_now.als")
    root = als.load(made["set"]).getroot()
    assert root is not None and als.faults(root) == []


def test_live_has_a_set_once_its_log_says_so(script: Any) -> None:
    before = 'Loading document "/sets/other.als"', "Default App: End ExchangeDocument"
    named = 'Loading document "/sets/lab_export_x.als"'
    path = Path("/sets/lab_export_x.als")
    assert not script.has_loaded(path, [*before, named, "Default App: Begin ExchangeDocument"])
    assert script.has_loaded(path, [*before, named, "Default App: End ExchangeDocument"])
