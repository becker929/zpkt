"""The finished song as a file: what an edit did not change is not written again (zpkt.daw.wav)."""

import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import places, render, runs, wav
from zpkt.daw.model import MAIN_ID, Project

RATE = 44100


@pytest.fixture
def cloned(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk that can clone files: here they are copied."""
    monkeypatch.setattr(wav, "_last", type(wav._last)())
    monkeypatch.setattr(wav, "clone", lambda file, to: bool(shutil.copy2(file, to)))


def heard(file: Path) -> np.ndarray:
    return np.asarray(sf.read(file, dtype="float32")[0]).T


def without_time(file: Path) -> bytes:
    """The file's bytes, but for when its loudest sample was noted down."""
    said, at = bytearray(file.read_bytes()), file.read_bytes()[:4096].index(b"PEAK") + 12
    said[at : at + 4] = bytes(4)
    return bytes(said)


@pytest.mark.usefixtures("cloned")
def test_only_what_an_edit_changed_is_written(tmp_path: Path) -> None:
    song = np.random.default_rng(1).uniform(-0.5, 0.5, (2, 10 * RATE)).astype(np.float32)
    first, second, whole = tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "whole.wav"
    assert not wav.write(first, song, RATE, "Main")
    after = song.copy()
    after[:, 3 * RATE : 4 * RATE] = 0
    after[1, 3 * RATE + 7] = -0.9
    assert wav.write(second, after, RATE, "Main")
    wav.write(whole, after, RATE)
    assert np.array_equal(heard(second), after) and np.array_equal(heard(first), song)
    assert without_time(second) == without_time(whole)
    assert wav.write(first, after, RATE, "Main") and np.array_equal(heard(first), after)  # nothing changed
    assert not list(tmp_path.glob("*.tmp.wav"))


@pytest.mark.usefixtures("cloned")
def test_a_file_that_is_another_by_now_is_not_cloned(tmp_path: Path) -> None:
    song = np.random.default_rng(1).uniform(-0.5, 0.5, (2, 4 * RATE)).astype(np.float32)
    file, after = tmp_path / "a.wav", song.copy()
    after[:, :100] = 0
    wav.write(file, song, RATE, "Main")
    sf.write(file, np.zeros((4 * RATE, 2)), RATE, subtype="FLOAT")
    assert not wav.write(file, after, RATE, "Main") and np.array_equal(heard(file), after)
    assert not wav.write(file, after[:, :RATE], RATE, "Main")  # another length
    assert not wav.write(file, 0.5 * after[:, :RATE], RATE, "Main")  # nearly all of it is new
    file.unlink()
    assert not wav.write(file, 0.5 * after[:, :RATE], RATE, "Main") and heard(file).shape == (2, RATE)


def test_a_disk_without_clones_gets_the_whole_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    song = np.random.default_rng(1).uniform(-0.5, 0.5, (2, RATE)).astype(np.float32)
    file, after = tmp_path / "a.wav", song.copy()
    after[:, :100] = 0
    wav.write(file, song, RATE, "Main")
    copy = tmp_path / "copy.wav"
    if wav.clone(file, copy):
        assert copy.read_bytes() == file.read_bytes()
    else:
        assert not copy.exists()
    monkeypatch.setattr(wav, "clone", lambda _file, _to: False)
    assert not wav.write(file, after, RATE, "Main") and np.array_equal(heard(file), after)


@pytest.fixture
def slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, list[Callable[[], object]]]:
    """A project's folder on a slow disk, one on a fast disk, and what is left for when nobody waits."""
    folder, near, left = tmp_path / "renders", tmp_path / "near", list[Callable[[], object]]()
    folder.mkdir()
    near.mkdir()
    monkeypatch.setattr(wav, "_last", type(wav._last)())
    monkeypatch.setattr(wav, "_near", set())
    monkeypatch.setattr(wav, "_apart", lambda *_both: True)
    monkeypatch.setattr(wav, "later", left.append)
    monkeypatch.setattr(wav, "CALM_S", 0.0)
    return folder, near, left


def test_the_slow_disk_gets_the_file_when_nobody_waits(
    slow: tuple[Path, Path, list[Callable[[], object]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, near, left = slow
    song = np.random.default_rng(1).uniform(-0.5, 0.5, (2, 4 * RATE)).astype(np.float32)
    first, second, place = folder / "a_0.5-1.wav", folder / "b.wav", folder / "first.wav"
    wav.write(first, song, RATE, "Main", near)
    wav.write(place, song[:, :RATE], RATE, near=near)
    assert first.is_symlink() and np.array_equal(heard(first), song)
    wav.write(place, song[:, RATE : 2 * RATE], RATE, near=near)  # before the slow disk had the one before
    for work in left:
        work()
    assert not first.is_symlink() and np.array_equal(heard(first), song)
    assert not place.is_symlink() and np.array_equal(heard(place), song[:, RATE : 2 * RATE])
    assert {file.name for file in near.iterdir()} == {first.name, place.name}  # who followed the link finds it still
    monkeypatch.setattr(wav, "LEFT_S", 0.0)
    wav.follow(near, folder)
    assert [file.name for file in near.iterdir()] == [first.name]  # the next one is cloned from it
    wav.write(second, 0.5 * song, RATE, "Main", near)
    wav.finish()  # the process ends before its turn came
    assert not second.is_symlink() and np.array_equal(heard(second), 0.5 * song)
    assert not list(near.iterdir()) and len(list(folder.iterdir())) == 3


def test_without_links_the_file_is_written_where_it_belongs(
    slow: tuple[Path, Path, list[Callable[[], object]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    def none(*_both: Path) -> None:
        raise OSError("not on this disk")

    folder, near, left = slow
    monkeypatch.setattr(wav, "_link", none)
    wav.write(folder / "a.wav", np.full((2, RATE), 0.5, np.float32), RATE, "Main", near)
    assert not (folder / "a.wav").is_symlink() and np.all(heard(folder / "a.wav") == 0.5)
    assert not left and not list(near.iterdir())


def test_the_slow_disk_waits_until_edits_have_stopped(
    slow: tuple[Path, Path, list[Callable[[], object]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, near, left = slow
    monkeypatch.setattr(wav, "CALM_S", 0.4)
    wav.write(folder / "a.wav", np.full((2, RATE), 0.5, np.float32), RATE, "Main", near)
    began, copies = time.monotonic(), threading.Thread(target=left[0])
    copies.start()
    time.sleep(0.2)
    wav.quiet.clear()  # another edit
    time.sleep(0.4)
    assert (folder / "a.wav").is_symlink()
    wav.quiet.set()
    copies.join()
    assert time.monotonic() - began > 1.0 and not (folder / "a.wav").is_symlink()


def test_the_edited_place_is_not_written_to_the_slow_disk(
    slow: tuple[Path, Path, list[Callable[[], object]]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _folder, near, left = slow
    monkeypatch.setattr(places, "near", lambda _project: near)
    project = Project.new(tmp_path / "song", "song", 120.0)
    project.data["tracks"] = [{"id": MAIN_ID, "name": "Main", "kind": "main", "clips": [], "devices": []}]
    old = project.dir / "renders" / "Main_first.wav"
    old.parent.mkdir(exist_ok=True)
    old.write_bytes(b"of another time")
    one = render.Render(project, 0, 8, rate=RATE)
    file = one.write_first("Main", np.full((2, RATE), 0.5, np.float32))
    assert file == near / "first" / "Main_first.wav" and heard(file)[0, 0] == 0.5
    for work in left:
        work()
    assert not old.exists() and file.exists()
    assert one.write_first("Main", np.zeros((2, RATE), np.float32), "abcdefghij").parent == old.parent  # one to keep


def test_a_run_is_written_down_behind_and_in_order(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    project = Project.new(tmp_path / "song", "song", 120.0)
    runs.write_behind(True)
    try:
        assert runs._behind is not None
        busy = threading.Event()
        runs._behind.submit(busy.wait)  # a slow disk
        with runs.Run(project, "render") as one, runs.Run(project, "render") as other:
            one.log("first")
            one.log("second")
        assert "second" in capsys.readouterr().out and not list(one.dir.iterdir()) and one.id != other.id
        busy.set()
    finally:
        runs.write_behind(False)
    found = next(run for run in runs.recent(project) if run["id"] == one.id)
    assert found["state"] == "done" and [line[9:] for line in found["lines"]] == ["first", "second"]
