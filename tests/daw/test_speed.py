"""zpkt.daw.speed: how fast a hosted plug-in renders, and what is read of a Mac plug-in and a Mac's profile."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest

from tests.daw import toy
from zpkt.daw import host, speed

REPORT = """Call graph:
    1200 Thread_1   DispatchQueue_1: com.apple.main-thread  (serial)

Total number in stack (recursive counted multiple, when >=5):

Sort by top of stack, same collapsed (when >= 5):
        mach_msg2_trap  (in libsystem_kernel.dylib)        1200
        ???  (in Some Reverb)  load address 0x10a000000 + 0x1f2e4  [0x10a01f2e4]        600
        sinf  (in libsystem_m.dylib)        300
        Voice::render(float*, int)  (in Some Reverb)        100

Binary Images:
       0x10a000000 -        0x10a0fffff +Some Reverb (1.0) <ABC> /Library/x (in y)        5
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
    gone = {"kind": "vst2", "name": "gone", "path": str(tmp_path / "gone.vst")}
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


def test_each_plug_in_is_timed_once() -> None:
    a = {"kind": "vst2", "name": "A", "path": "/a.vst", "state": "1"}
    rows = speed.unique([a, {**a, "state": "2"}, {"kind": "live", "name": "Eq8"}, {**a, "name": "B", "on": False}])
    assert rows == [a]


def test_a_profile_names_what_was_on_top_of_the_stack() -> None:
    found = speed.hottest(REPORT)
    assert [(f["function"], f["in"], f["share"]) for f in found] == [
        ("???", "Some Reverb", 0.6),
        ("sinf", "libsystem_m.dylib", 0.3),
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
