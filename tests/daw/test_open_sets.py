"""scripts/open_sets.py without Live: what it opens, and what it says of a Live that quits or stays."""

from __future__ import annotations

import contextlib
import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.daw.test_liveset import a_set
from zpkt.ableton_live import als
from zpkt.daw import edits, importer, liveset, runs

FILE = Path(__file__).parents[2] / "scripts" / "open_sets.py"


@pytest.fixture
def script(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The script beside a Live of three lines: a set with "bad" in its name makes it quit 5 s after it loaded."""
    spec = importlib.util.spec_from_file_location("open_sets", FILE)
    assert spec is not None and spec.loader is not None
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    live: dict[str, Any] = {"now": 0.0, "set": None, "opened": 0.0, "log": [], "boxes": [], "up": 0}

    def running() -> bool:
        return bool(live["set"]) and not ("bad" in live["set"] and live["now"] - live["opened"] > 8)

    def opened(argv: list[str], **_how: Any) -> None:
        live.update(set=Path(argv[-1]).stem, opened=live["now"])
        live["log"].append(live["set"])

    # names of the script's own, so the modules everybody else uses stay as they are
    made.time = SimpleNamespace(  # type: ignore[attr-defined]
        sleep=lambda s: live.update(now=live["now"] + s), monotonic=lambda: live["now"], strftime=lambda _how: "now"
    )
    made.subprocess = SimpleNamespace(run=opened)  # type: ignore[attr-defined]
    rig = SimpleNamespace(
        live_app="Live", set_path=lambda n: tmp_path / f"{n}.als", live_prefs_dir=tmp_path / "Live 12"
    )
    made.config = SimpleNamespace(rig=lambda: rig)  # type: ignore[attr-defined]
    made.hold = SimpleNamespace(using_live=lambda _what, wait_s: contextlib.nullcontext())  # type: ignore[attr-defined]
    for name, does in (
        ("live_running", running), ("log_size", lambda: 0), ("log_since", lambda _at: [f"Message Box: {b}" for b in live["boxes"]]),
        ("open_dialogs", lambda: live["up"]), ("press", lambda key: live["log"].append(key)),
        ("set_window", lambda: live["set"] if live["now"] - live["opened"] > 3 else None),
        ("quit_live", lambda _report, keep: live.update(set=None)),
    ):  # fmt: skip
        monkeypatch.setattr(made.rig, name, does)
    monkeypatch.setattr(made.crash, "reports", lambda: [Path("Live-1.ips")] if live["set"] and not running() else [])
    monkeypatch.setattr(made.sysprompts, "open_prompts", lambda: [])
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


RECOVER = 'Live unexpectedly quit while you were working on the Live Set "x.als." Would you like to recover your work?'


@pytest.mark.parametrize(
    ("box", "loads", "says"),
    [
        (RECOVER, False, "HELD 1 s in, while loading, by Live's own message"),
        ("A serious program error has occurred.", True, "QUIT 0 s after it had loaded, by Live's own message"),
        ("A plug-in could not be opened.", False, "HELD 46 s in, while loading, by a message that stays up"),
        ("A plug-in could not be opened.", True, "HELD 42 s after it had loaded, by a message that stays up"),
    ],
)
def test_a_live_with_a_message_up_never_counts_as_one_that_stayed_open(
    script: Any, box: str, loads: bool, says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    script.live.update(boxes=[box], up=1)
    monkeypatch.setattr(script, "has_loaded", lambda _path, _lines: loads and script.live["now"] >= 4)
    if loads and "serious" in box:  # it comes up once the set is there
        monkeypatch.setattr(script.rig, "message_boxes", lambda _l: [box] if script.live["now"] >= 4 else [])
    assert script.look(script.folder / "lab_export_good.als", 45.0).startswith(says)


def test_what_live_would_offer_to_recover_is_out_of_its_way_and_then_back(script: Any) -> None:
    prefs = script.folder / "Live 12"
    (prefs / "Undo").mkdir(parents=True)
    (prefs / "Undo" / "mine").write_text("a song")
    with script.nothing_to_recover() as aside:
        assert not (prefs / "Undo").exists()
        for name in ("lab_export_a", "lab_export_b"):  # each test set that crashes leaves its own
            (prefs / "Undo").mkdir()
            (prefs / "Undo" / name).touch()
            (prefs / "CrashDetection.cfg").touch()
            aside.move(name)
            assert not (prefs / "Undo").exists() and not (prefs / "CrashDetection.cfg").exists()
        (prefs / "Undo").mkdir()
    assert (prefs / "Undo" / "mine").read_text() == "a song"
    assert (aside.folder / "lab_export_a" / "Undo" / "lab_export_a").exists()


def test_a_bad_set_is_copied_with_one_leftover_cleaned_at_a_time(
    script: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    source, _wav = a_set(tmp_path)
    project = importer.from_als(source, tmp_path / "proj")
    bad = tmp_path / "lab_export_bad.als"
    liveset.export(edits.apply(project, ["+track New audio"]), bad)
    tree = als.load(bad)
    new = next(t for t in als.all_tracks(tree) if als.track_name(t) == "New")
    ET.SubElement(new, "SelectedDevice", Value="3")
    ET.SubElement(new, "LomId", Value="7")
    als.save(tree, bad, overwrite=True)
    monkeypatch.setattr(runs, "find", lambda _song: SimpleNamespace(data={"source": {"als": str(source)}}))

    made = {p.stem.split("_")[3]: als.load(p).getroot() for p in script.write_cleaned(bad, "song")}
    assert set(made) == {"lanes", "numbers"}  # nothing of the other kinds was left over
    held = {
        k: [e.get("Value") for e in root.iter() if e.tag in ("SelectedDevice", "LomId")] for k, root in made.items()
    }
    assert ("3" in held["lanes"], "7" in held["lanes"]) == (False, True)
    assert ("3" in held["numbers"], "7" in held["numbers"]) == (True, False)
    assert "New: SelectedDevice=3" in capsys.readouterr().out


def test_a_set_of_empty_new_tracks_is_opened_three_times(
    script: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    source, _wav = a_set(tmp_path)
    monkeypatch.setattr(runs, "find", lambda _song: importer.from_als(source, tmp_path / "proj"))
    assert script.main(["--song", "song", "--with", "empty", "parts"]) == 0
    said = capsys.readouterr().out
    assert script.live["log"] == ["lab_export_empty_now"] * 3 + ["lab_export_parts_now"]
    assert "lab_export_empty_now: written with +track Zz audio; +track In3 audio" in said.split("\n  left")[0]
