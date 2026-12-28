"""zpkt.daw.speed: how fast a hosted plug-in renders, and what is read of a Mac plug-in and a Mac's profile."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

from tests.daw import toy
from zpkt.daw import fpu, host, speed
from zpkt.daw.model import Device

REPORT = """Analysis of sampling python3.12 (pid 1) every 1 millisecond
Call graph:
    1000 Thread_1   DispatchQueue_1: com.apple.main-thread  (serial)
    + 1000 start  (in dyld) + 6000  [0x1]
    +   1000 _PyEval_EvalFrameDefault  (in python3.12) + 100  [0x2]
    +     900 ???  (in Some Reverb)  load address 0x10a000000 + 0x1f2e4  [0x10a01f2e4]
    +     ! 300 sinf  (in libsystem_m.dylib) + 12  [0x3]
    +     ! 100 Voice::render(float*, int)  (in Some Reverb) + 8  [0x4]
    +     60 _PyEval_EvalFrameDefault  (in python3.12) + 300  [0x5]
    900 Thread_2: a helper of the plug-in
      900 thread_start  (in libsystem_pthread.dylib) + 8  [0x6]
        900 __semwait_signal  (in libsystem_kernel.dylib) + 8  [0x7]

Total number in stack (recursive counted multiple, when >=5):

Sort by top of stack, same collapsed (when >= 5):
        __semwait_signal  (in libsystem_kernel.dylib)        900
"""


@pytest.fixture(scope="session")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return toy.build(tmp_path_factory.mktemp("toy"))


def test_a_vst2_is_hosted_on_linux(built: Path, tmp_path: Path) -> None:
    sound = np.zeros((2, 4096), dtype=np.float32)
    sound[:, 100] = 0.5
    with host.open_device(toy.device(built, tmp_path, feedback=0.5, delay=1000), tmp_path, 44100) as fx:
        out = fx.run(sound, frames=4096, tempo=120.0, start_beat=0.0)
    assert out[0, 100] == 0.5
    assert out[0, 1100] == pytest.approx(0.25, abs=1e-6)
    assert out[0, 2100] == pytest.approx(0.125, abs=1e-6)


def test_a_plug_in_is_timed_in_a_process_of_its_own(built: Path, tmp_path: Path) -> None:
    gone = speed.as_it_opens(tmp_path / "gone.vst")
    said: list[str] = []
    jobs = [(toy.device(built, tmp_path), tmp_path), (gone, tmp_path)]
    good, bad = speed.measure(jobs, profile=False, log=said.append)
    assert good["name"] == "toy (vst2)"
    assert good["music_x"] > 1 and good["quiet_x"] > 1 and good["live_mode_x"] > 1
    assert "no plug-in at" in bad["error"]
    assert len(said) == 2 and "x real time" in said[0]
    speed.keep([good])
    speed.keep([bad])
    assert set(speed.load()["plugins"]) == {"toy (vst2)", "gone (vst2)"}


def test_a_plug_in_runs_with_tiny_numbers_rounded_to_zero(built: Path, tmp_path: Path) -> None:
    """The echo of a single sample halves each pass: after some 115 of them it is below what is rounded."""
    sound = np.zeros((2, 44100), dtype=np.float32)
    sound[:, 0] = 1e-3
    made = {}
    for name, fpu.wanted in (("plain", False), ("rounded", True)):
        fx = host.open_device(toy.device(built, tmp_path, feedback=0.5), tmp_path, 44100)
        assert isinstance(fx, host.HostedVst2)
        made[name] = fx.fx.process(sound)
        fx.close()
    assert not fpu.is_on()  # the thread is as it was
    assert np.abs(made["plain"] - made["rounded"]).max() < 1e-37
    assert np.count_nonzero(made["plain"]) > np.count_nonzero(made["rounded"])


def test_each_plug_in_is_timed_once() -> None:
    a = speed.as_it_opens(Path("/a.vst"))
    others: list[dict[str, Any]] = [
        {**a, "state": "2"},
        {"kind": "live", "name": "Eq8"},
        {**a, "name": "B", "on": False},
    ]
    assert speed.unique([a, *(cast(Device, other) for other in others)]) == [a]


def test_a_profile_names_where_the_rendering_thread_was() -> None:
    found = speed.hottest(REPORT)
    assert [(f["function"], f["in"], f["share"]) for f in found] == [
        ("???", "Some Reverb", 0.5),
        ("sinf", "libsystem_m.dylib", 0.3),
        ("_PyEval_EvalFrameDefault", "python3.12", 0.1),
        ("Voice::render(float*, int)", "Some Reverb", 0.1),
    ]


@pytest.mark.parametrize(
    ("head", "kinds"),
    [
        (struct.pack(">IIIIIIIIIIII", 0xCAFEBABE, 2, 0x01000007, 3, 0, 0, 0, 0x0100000C, 0, 0, 0, 0),
         ["x86_64", "arm64"]),
        (struct.pack("<II", 0xFEEDFACF, 0x01000007), ["x86_64"]),
        (b"not a binary", []),
    ],
)  # fmt: skip
def test_what_a_mac_plug_in_is_built_for(tmp_path: Path, head: bytes, kinds: list[str]) -> None:
    binary = tmp_path / "x.vst" / "Contents" / "MacOS" / "x"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(head)
    assert speed.architectures(tmp_path / "x.vst") == kinds


def test_a_delay_that_was_not_taken_out_is_named() -> None:
    noise = np.random.default_rng(1).standard_normal((2, 20000)).astype(np.float32)
    assert speed.shifted_db(noise[:, 100:], noise[:, 63:-37], 1000)[0] == 37
    shift, apart = speed.shifted_db(noise[:, :-37], noise[:, 37:], 1000)
    assert shift == -37 and apart < -200


def test_an_instrument_says_after_which_change_of_a_note_it_sounds_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speed, "SONG_S", 12.0)
    instrument = toy.build(tmp_path, instrument=True)
    remembers = speed.forgets(toy.device(instrument, tmp_path, motion=0.2), tmp_path, 44100)
    assert remembers["gone"] is None and remembers["one more"] is None  # another voice takes each note from there on
    assert remembers["softer"] == 0.0  # it does not listen to how hard a note is played
    assert 0 < (remembers["higher"] or 0) < 3 and 0 < (remembers["shorter"] or 0) < 3
