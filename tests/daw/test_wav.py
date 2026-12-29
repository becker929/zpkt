"""The finished song as a file: what an edit did not change is not written again (zpkt.daw.wav)."""

import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import wav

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
