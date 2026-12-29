"""A plug-in's knob, turned by its name with `zpkt daw set` in Rust: it sounds as if the set had saved it so, it stays over
versions and an undo, and Python reads the same song. The plug-in is `toy_vst3.c`."""

from __future__ import annotations

import json
import os
import platform
import struct
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import edits, runs
from zpkt.daw.model import MAIN_ID, Project, ProjectError
from zpkt.daw.render import Render

PROGRAM = os.environ.get("ZPKT_RUST_PROGRAM", "")
pytestmark = [
    pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program"),
    pytest.mark.skipif(sys.platform != "linux", reason="the toy is built for Linux"),
]
RATE = 44100
START = (0.5, 1.0, 0.0, 0.0, 0.0)  # Drive, Cutoff, Type, Tone and Size as the set saved them


def state(*knobs: float) -> bytes:
    return struct.pack("<5d", *knobs)


class Song:
    """A track of noise through the toy, and one through a device of Live's that the toy stands in for."""

    def __init__(self, folder: Path, name: str, toy: Path, knobs: tuple[float, ...] = START) -> None:
        self.folder = folder
        project = Project.new(folder / "daw" / name, name, 120.0)
        noise = np.random.default_rng(1).uniform(-0.2, 0.2, (4 * RATE, 2)).astype(np.float32)
        sf.write(folder / "noise.wav", noise, RATE, subtype="FLOAT")
        clip = {"kind": "audio", "file": str(folder / "noise.wav"), "start": 0.0, "end": 8.0, "from_s": 0.0, "to_s": 4.0,
                "gain": 1.0, "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True, "warped": False, "loop": False,
                "mode": 0, "bpm": None, "at_s": 0.0}  # fmt: skip
        base = {"index": 0, "on": True, "automated": False}
        xml = project.put(b"<PluginDevice/>")
        plug = {**base, "kind": "vst3", "name": "Toy 1.5", "tag": "PluginDevice", "path": str(toy), "xml": xml,
                "print": f"toy {knobs}", "state": project.put(state(*knobs))}  # fmt: skip
        glue = {
            **base,
            "kind": "live",
            "name": "Glue",
            "tag": "GlueCompressor",
            "xml": project.put(b"<GlueCompressor/>"),
        }
        row = {"kind": "audio", "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": True, "sends": [],
               "flags": []}  # fmt: skip
        project.data["tracks"] = [
            {**row, "id": 1, "name": "Kick", "clips": [clip], "devices": [plug], "xml": "a"},
            {**row, "id": 2, "name": "Bus", "clips": [clip], "devices": [glue], "xml": "b"},
            {
                **row,
                "id": MAIN_ID,
                "name": "Main",
                "kind": "main",
                "out": "none",
                "clips": [],
                "devices": [],
                "xml": "c",
            },
        ]
        (folder / "glue.state").write_bytes(state(*START))
        stands = {"name": "Stand", "path": str(toy), "state": str(folder / "glue.state")}
        table = [{"track": "Bus", "index": 0, "tag": "GlueCompressor", "with": [stands]}]
        (project.dir / "substitutes.json").write_text(json.dumps(table))
        project.save()
        runs.register(project)
        self.dir, self.name = project.dir, name

    @property
    def project(self) -> Project:
        return Project.load(self.dir)

    def zpkt(self, *words: str, code: int = 0) -> str:
        env = {**os.environ, "ZPKT_DATA_DIR": str(self.folder), "ZPKT_DAW_RUST": "on", "ZPKT_PYTHON": "off",
               "ZPKT_DAW_KEEP": "on"}  # fmt: skip
        ran = subprocess.run([PROGRAM, "daw", *words], env=env, capture_output=True, text=True, timeout=120)
        assert ran.returncode == code, ran.stdout + ran.stderr
        return ran.stdout + ran.stderr

    def sound(self, *more: str) -> np.ndarray[Any, Any]:
        said = self.zpkt("render", self.name, *more)
        file = next(line for line in reversed(said.splitlines()) if line.startswith("Main: "))
        return np.asarray(sf.read(file.removeprefix("Main: "))[0])


def build(bundle: Path, *flags: str) -> None:
    inside = bundle / f"Contents/{platform.machine()}-linux"
    inside.mkdir(parents=True)
    source = Path(__file__).with_name("toy_vst3.c")
    subprocess.run(["cc", "-shared", "-fPIC", "-O2", *flags, "-o", inside / "toy3.so", source, "-lm"], check=True)


@pytest.fixture
def made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Path, Path]]:
    monkeypatch.setenv("ZPKT_DATA_DIR", str(tmp_path))
    build(tmp_path / "toy3.vst3")
    yield tmp_path, tmp_path / "toy3.vst3"
    env = {**os.environ, "ZPKT_DATA_DIR": str(tmp_path)}
    subprocess.run([PROGRAM, "daw", "keep", "--stop"], env=env, capture_output=True)


def apart(one: np.ndarray[Any, Any], other: np.ndarray[Any, Any]) -> float:
    return float(np.abs(one - other).max())


def test_a_turned_knob_sounds_as_if_the_set_had_saved_it(made: tuple[Path, Path]) -> None:
    song = Song(made[0], "one", made[1])
    before = song.sound()
    # Tone is taken over only with a whole state: the program finds that out by itself.
    song.zpkt("set", "one", "Kick/Toy 1.5.Drive=80%", "Kick/Toy 1.5.tone=50")
    assert song.project.data["edits"] == [
        "Kick/Toy 1.5.param100=0.8 (Drive: 80 %)",
        "Kick/Toy 1.5.param103=0.5 (Tone (Late): 50)",
    ]
    turned = song.sound()
    saved = Song(made[0], "saved", made[1], (0.8, 1.0, 0.0, 0.5, 0.0)).sound()
    assert apart(turned, saved) < 1e-6 < 0.01 < apart(turned, before)
    assert apart(turned, song.sound("--on-its-own", "--exact", "--fresh")) < 1e-6
    # A version has it, and so has the song that it is opened in.
    song.zpkt("save", "one", "loud")
    song.zpkt("set", "one", "Kick/Toy 1.5.Drive-=30%")
    assert song.project.data["edits"][-1] == "Kick/Toy 1.5.param100=0.5 (Drive: 50 %)"
    assert apart(turned, song.sound()) > 0.01
    song.zpkt("open", "one", "loud")
    assert apart(turned, song.sound()) == 0.0
    # Back to what the set has: nothing is left of it.
    song.zpkt("set", "one", "Kick/Toy 1.5.Drive=saved", "Kick/Toy 1.5.Tone=saved")
    assert "knobs" not in song.project.data["tracks"][0]["devices"][0]
    assert apart(before, song.sound()) == 0.0


def test_a_stand_in_s_knob_is_turned_by_the_name_of_what_it_stands_in_for(made: tuple[Path, Path]) -> None:
    song = Song(made[0], "one", made[1])
    before = song.sound()
    first = song.zpkt("knobs", "one", "Bus/Glue")
    assert "Drive: 50 %" in first and "Stand" in first
    song.zpkt("set", "one", "Bus/Glue.Drive=100%")
    device = song.project.data["tracks"][1]["devices"][0]
    assert device["knobs"] == [{"param": 100, "value": 1.0, "name": "Drive", "shows": "100 %", "of": 1000}]
    assert apart(before, song.sound()) > 0.01
    assert "Drive: 100 %" in song.zpkt("knobs", "one", "Bus/Stand")
    assert [line.split(":")[0] for line in song.zpkt("knobs").splitlines()] == ["Stand (vst3)", "Toy 1.5 (vst3)"]
    sure = song.zpkt("knobs", "--sure", "--find", "stand")
    assert "Toy 1.5" not in sure and "25 of 25 tries right" in sure
    assert "Drive from 50 % to 20 %: heard, -12 dB. It takes what it is told" in sure
    assert "Tone (Late) from 0 to 30: heard, -15 dB. It needs a whole state" in sure
    assert "proven: 3 of 3 knobs heard" in sure and "missed" not in sure


def test_a_state_that_lacks_the_turn_is_not_used(made: tuple[Path, Path]) -> None:
    """COLDFIRE's VST3 hands out the state that it was given, so a turn by a whole state was no turn (December 29, 2026)."""
    toy = made[0] / "forgets/toy3.vst3"
    build(toy, "-DFORGETS")
    song = Song(made[0], "one", toy)
    before = song.sound()
    song.zpkt("set", "one", "Kick/Toy 1.5.Drive=100%")
    assert apart(before, song.sound()) > 0.01


def test_a_turn_that_nobody_hears_says_nothing_of_the_next(made: tuple[Path, Path]) -> None:
    song = Song(made[0], "one", made[1])
    before = song.sound()
    song.zpkt("set", "one", "Kick/Toy 1.5.Tone=0.01")
    assert apart(before, song.sound()) < 0.001
    song.zpkt("set", "one", "Kick/Toy 1.5.Tone=100")  # it takes this one only out of a whole state
    assert apart(before, song.sound()) > 0.01


def test_a_volume_in_percent_and_db_is_turned_by_either(made: tuple[Path, Path]) -> None:
    """Serum 2's volumes had no numbers for zpkt, so "3 dB down" was none of their values (December 29, 2026)."""
    toy = made[0] / "two/toy3.vst3"
    build(toy, "-DTWO_UNITS")
    song = Song(made[0], "one", toy)
    assert "Drive: 50 % (-12.0 dB)   (0 % to 100 %, or -inf dB to 0.0 dB)" in song.zpkt("knobs", "one", "Kick/Toy 1.5")
    device = "Kick/Toy 1.5.Drive"
    for edit, shows in (("+=3dB", "60 % (-9.0 dB)"), ("=-6dB", "71 % (-6.0 dB)"), ("=50%", "50 % (-12.0 dB)"),
                        ("-=10%", "40 % (-15.9 dB)"), ("=59% (-9.0 dB)", "59 % (-9.2 dB)")):  # fmt: skip
        song.zpkt("set", "one", device + edit)
        assert song.project.data["edits"][-1].endswith(f"(Drive: {shows})")
    song.zpkt("save", "one", "loud")
    song.zpkt("open", "one", "loud")  # its line is read back
    assert song.project.data["tracks"][0]["devices"][0]["knobs"][0]["shows"] == "59 % (-9.2 dB)"
    assert "tries right" in (sure := song.zpkt("knobs", "--sure", "--find", "toy")) and "read as names" not in sure


def test_a_pan_is_turned_by_its_side(made: tuple[Path, Path]) -> None:
    """Serum 2's pans had no numbers for zpkt (December 29, 2026)."""
    toy = made[0] / "pan/toy3.vst3"
    build(toy, "-DPANS")
    song = Song(made[0], "one", toy, (0.5, 1.0, 0.0, 0.5, 0.0))
    assert "Tone (Late): center   (50L to 50R)" in song.zpkt("knobs", "one", "Kick/Toy 1.5")
    for edit, shows in (("=20 left", "20L"), ("+=5R", "15L"), ("-=10", "25L"), ("=R30", "30R"), ("=center", "center")):
        song.zpkt("set", "one", "Kick/Toy 1.5.Tone" + edit)
        assert song.project.data["edits"][-1].endswith(f"(Tone (Late): {shows})")


def test_python_reads_the_song_and_does_not_render_it(made: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_PROGRAM", PROGRAM)
    song = Song(made[0], "one", made[1])
    song.zpkt("set", "one", "Kick/Toy 1.5.type=hard", "Bus/Stand.Cutoff=1kHz")
    lines = song.project.data["edits"]
    fresh = Song(made[0], "two", made[1]).project
    assert edits.apply(fresh, lines).data["tracks"] == song.project.data["tracks"]
    with pytest.raises(ProjectError, match="only zpkt in Rust renders those"):
        Render(song.project)
    with pytest.raises(ProjectError, match="it goes from 0 % to 100 %"):
        edits.apply(fresh, ["Kick/Toy 1.5.Drive=180%"])
    monkeypatch.setenv("ZPKT_PROGRAM", "/not/there")
    with pytest.raises(ProjectError, match="needs `zpkt` in Rust"):
        edits.apply(fresh, ["Kick/Toy 1.5.Drive=80%"])


def test_what_cannot_be_turned_says_why(made: tuple[Path, Path]) -> None:
    song = Song(made[0], "one", made[1])

    def why(line: str) -> str:
        return song.zpkt("set", "one", line, code=1).splitlines()[-1].partition(": ")[2]

    assert "goes from 0 % to 100 %" in why("Kick/Toy 1.5.Drive=140%")
    assert "has no knob 'Wobble'" in why("Kick/Toy 1.5.Wobble=1").replace('"', "'")
    assert "Off, Soft, Hard" in why("Kick/Toy 1.5.Type=fuzz")
    assert "Kick has no such device: 0 Toy 1.5" in why("Kick/Toy.Drive=1")
    project = song.project
    moves = [{"path": None, "param": 100, "events": [[0.0, 0.1], [4.0, 0.9]], "step": False, "range": [0.0, 1.0]}]
    project.data["tracks"][0]["devices"][0].update(automated=True, followed=True, automation=moves, moves=moves)
    project.save()
    assert "an envelope moves Drive" in why("Kick/Toy 1.5.Drive=40%")
