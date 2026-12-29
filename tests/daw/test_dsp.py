"""The sound code in Rust (zpkt.daw.dsp, zpkt-daw/crates/zpkt-dsp), held to the Python that it takes the place of.

CI's `rust` job builds the library and names it. Here: `make rust`, then this file as it is.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.audio import audiolog, brief, checks
from zpkt.daw import drumrack, dsp, native

RATE, FRAMES = 44100, 30000
CLOSE_DB = -130.0  # where a processor or a system's own mathematics round the last bit in another way
here = np.random.default_rng(5)


@pytest.fixture(autouse=True)
def built() -> None:
    if not dsp.lib():
        pytest.skip("the sound code in Rust is not built: make rust")


@pytest.fixture
def python(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Any]]:
    """Call something as if there were no Rust."""

    def call(what: Callable[..., Any], *args: Any, **more: Any) -> Any:
        with monkeypatch.context() as without:
            without.setattr(dsp, "lib", lambda: None)
            return what(*args, **more)

    yield call


def noise(frames: int = FRAMES, level: float = 0.3) -> np.ndarray:
    return np.asarray(here.standard_normal((2, frames)) * level, dtype=np.float32)


def alike(rust: np.ndarray, python: np.ndarray, name: str = "") -> None:
    assert rust.shape == python.shape and rust.dtype == python.dtype, name
    apart, loud = float(np.abs(rust - python).max(initial=0.0)), float(np.abs(python).max(initial=0.0))
    assert np.isfinite(rust).all() and loud > 0 and apart <= loud * 10 ** (CLOSE_DB / 20), f"{name}: {apart / loud:g}"


def eq(**more: Any) -> dict[str, Any]:
    def bands() -> list[dict[str, Any]]:
        return [
            {"mode": int(mode), "freq": float(10 ** here.uniform(1.6, 4.2)), "gain": float(here.uniform(-12, 12)),
             "q": float(10 ** here.uniform(-0.5, 0.8))}
            for mode in here.permutation(8)[: here.integers(1, 9)]
        ]  # fmt: skip

    return {"device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": 0.0, "adaptive": True, "factor": 1.12,
            "shelves": False, "legacy": False, "bands": bands(), "bands_b": bands(), **more}  # fmt: skip


def utility(**more: Any) -> dict[str, Any]:
    return {"device": "StereoGain", "dc": False, "invert_l": False, "invert_r": False, "channels": 1, "width": 1.0,
            "ms_on": False, "ms": 1.0, "mono": False, "bass_mono": False, "bass_freq": 120.0, "balance": 0.0,
            "gain": 0.7, "mute": False, **more}  # fmt: skip


def compressor(**more: Any) -> dict[str, Any]:
    return {"device": "Compressor2", "threshold": 0.1, "ratio": 4.0, "attack": 1.0, "release": 30.0, "knee": 6.0,
            "peak": False, "look": 0, "gain": 0.0, "makeup": True, "wet": 1.0, "key_cut": None, **more}  # fmt: skip


SETTINGS = {
    **{f"eq {n}": eq() for n in range(8)},
    "eq left and right": eq(channels=1, gain_db=-3.0),
    "eq middle and side": eq(channels=2, scale=0.5, shelves=True),
    "eq from Live 8": eq(legacy=True, adaptive=False),
    "eq with nothing on": eq(bands=[], gain_db=2.0),
    "utility": utility(),
    "utility, swapped": utility(channels=3, invert_l=True, gain=1.0),
    "utility, wide": utility(width=1.4, balance=-0.3, channels=2),
    "utility, bass in the middle": utility(bass_mono=True, dc=True, invert_r=True),
    "utility, middle and side": utility(ms_on=True, ms=1.3, bass_mono=True, bass_freq=300.0),
    "utility, mono": utility(mono=True, bass_mono=True, channels=0),
    "compressor": compressor(),
    "compressor, peaks": compressor(peak=True, knee=0.0, makeup=False, wet=0.4),
    "compressor that looks ahead": compressor(look=2, attack=0.1, gain=-2.0),
    "compressor with a key": compressor(keyed=True, look=1, key_cut=[200.0, 0.9]),
    "saturator": {"device": "Saturator", "wet": 0.0},
}


@pytest.mark.parametrize("name", SETTINGS)
def test_a_device_makes_the_same_sound(name: str) -> None:
    settings, sound = SETTINGS[name], noise()
    key = noise(level=0.1) if settings.get("keyed") else None
    alike(native.run(settings, sound, RATE, key), native.run_here(settings, sound, RATE, key), name)
    whole, memory, pieces = native.run(settings, sound, RATE, key), native.Memory(), []
    for start, stop in ((0, 500), (500, 501), (501, 9000), (9000, FRAMES)):
        heard = key[:, start:stop] if key is not None else None
        if stop == FRAMES:  # what goes on from a copy leaves the first one as it was
            native.run(settings, sound[:, :50], RATE, None, memory.copy(), True)
        pieces.append(native.run(settings, sound[:, start:stop], RATE, heard, memory, stop == FRAMES))
    assert np.array_equal(np.concatenate(pieces, axis=1), whole)


def element(tag: str, **values: Any) -> bytes:
    """A device of Live's as a set holds it, as far as it is read."""
    root = ET.Element(tag)
    for path, value in values.items():
        at = root
        for name in path.replace("__", "/").replace("Bands_", "Bands.").split("/"):
            found = at.find(name)
            at = found if found is not None else ET.SubElement(at, name)
        ET.SubElement(at, "Manual", Value=str(value).lower() if isinstance(value, bool) else str(value))
    return ET.tostring(root)


def move(path: str, *events: tuple[float, Any], step: bool = False) -> dict[str, Any]:
    return {"path": path, "step": step, "events": [list(event) for event in events]}


BAND = {"IsOn": True, "Mode": 3, "Freq": 900.0, "Gain": 6.0, "Q": 1.0}
EQ = {"AdaptiveQ": True, "GlobalGain": -1.0, "Scale": 1.0, "Mode": 0} | {
    f"Bands_{n}__{side}__{name}": value
    for n in (0, 4)
    for side in ("ParameterA", "ParameterB")
    for name, value in BAND.items()
}
COMPRESSOR = {"Model": 1, "LogEnvelope": True, "Threshold": 0.1, "Ratio": 4.0, "Gain": 0.0, "GainCompensation": True}
MOVES: dict[str, tuple[bytes, list[dict[str, Any]], list[list[Any]]]] = {
    "eq, a frequency": (
        element("Eq8", **EQ), [move("Bands.0/ParameterA/Freq", (0.0, 200.0), (0.7, 6000.0))], []),
    "eq, several": (
        element("Eq8", **EQ),
        [move("Bands.4/ParameterA/Gain", (0.1, -9.0), (0.1, 3.0), (0.9, 9.0)), move("Scale", (0.2, 1.0), (0.4, 0.5)),
         move("Bands.4/ParameterA/Q", (0.0, 0.5), (1.0, 5.0)), move("GlobalGain", (0.5, 0.0), (0.6, -6.0)),
         move("Bands.0/ParameterA/IsOn", (0.0, False), (0.3, True), (0.8, False), step=True)], []),
    "eq, its channels and mode": (
        element("Eq8", **EQ),
        [move("Mode", (0.0, 0), (0.3, 2), (0.6, 1), (0.8, 0), step=True),
         move("Bands.0/ParameterB/Mode", (0.0, 3), (0.5, 7), step=True)], []),
    "eq, off and on": (
        element("Eq8", **EQ), [move("Bands.0/ParameterA/Freq", (0.0, 200.0), (0.7, 6000.0))],
        [[0.0, True], [0.25, False], [0.5, True], [0.9, False]]),
    "utility": (
        element("StereoGain", Gain=1.0, StereoWidth=1.0, Balance=0.0, Mute=False),
        [move("Gain", (0.0, 1.0), (0.4, 0.1), (0.4, 0.9)), move("StereoWidth", (0.0, 1.0), (0.8, 2.0)),
         move("Balance", (0.2, 0.0), (0.5, -1.0)), move("Mute", (0.0, False), (0.7, True), (0.75, False), step=True)],
        []),
    "compressor": (
        element("Compressor2", **COMPRESSOR),
        [move("Threshold", (0.0, 0.5), (0.4, 0.05)), move("Ratio", (0.3, 2.0), (0.3, 8.0)),
         move("Gain", (0.1, 0.0), (0.6, 6.0))], []),
    "compressor that looks ahead, off and on": (
        element("Compressor2", **COMPRESSOR | {"LookAhead": 1, "GainCompensation": False}),
        [move("Gain", (0.1, 0.0), (0.6, 6.0))], [[0.0, False], [0.25, True], [0.5, False], [0.7, True]]),
}  # fmt: skip


@pytest.mark.parametrize("name", MOVES)
@pytest.mark.parametrize("start", [0.0, 0.31])
def test_a_device_that_moves_makes_the_same_sound(name: str, start: float, python: Callable[..., Any]) -> None:
    xml, moves, switch = MOVES[name]
    device: Any = {"name": name, "native": native.read(ET.fromstring(xml)), "moves": moves, "switch": switch}
    sound = noise()
    made = native.run_device(device, sound, RATE, 96.0, start, None, xml)
    alike(made, python(native.run_device, device, sound, RATE, 96.0, start, None, xml), name)


def test_a_switch_alone_and_a_key(python: Callable[..., Any]) -> None:
    device: Any = {"name": "c", "native": compressor(keyed=True), "switch": [[0.0, True], [0.4, False], [0.6, True]]}
    sound, key = noise(), noise(level=0.2)
    made = native.run_device(device, sound, RATE, 120.0, 0.0, key)
    alike(made, python(native.run_device, device, sound, RATE, 120.0, 0.0, key))


def test_a_mixer_moves_the_same(python: Callable[..., Any]) -> None:
    moves = {"volume": [[0.0, 1.0], [0.5, 0.001], [0.5, 0.3], [0.9, 0.0]], "pan": [[0.1, -1.0], [0.8, 0.7]],
             "on": [[0.0, True], [0.4, False], [0.45, False], [0.6, True]]}  # fmt: skip
    for some in ({}, moves, {"on": moves["on"]}, {"volume": moves["volume"]}, {"pan": moves["pan"]}):
        args = (some, 0.8, 0.2, FRAMES, RATE, 100.0, 0.05)
        alike(native.mixer_gains(*args), python(native.mixer_gains, *args), str(list(some)))
    for events in ([[0.0, 1.0], [0.7, 0.0003], [0.9, 0.5]], [[0.2, 0.5]]):
        send = (events, FRAMES, RATE, 100.0, 0.05)
        alike(native.send_gains(*send), python(native.send_gains, *send))


@pytest.mark.parametrize("snap", [False, True])
def test_a_pad_plays_its_sample_the_same(tmp_path: Path, python: Callable[..., Any], snap: bool) -> None:
    file = tmp_path / "hit.wav"
    fade = np.exp(-np.arange(9000) / 2000)
    sf.write(file, (here.standard_normal((9000, 2)) * 0.3) * fade[:, None], 48000, subtype="FLOAT")
    pad: Any = {"file": str(file), "start": 20, "end": 8000, "root": 60, "transpose": 0.0, "volume_db": -3.0,
                "velocity": 0.45, "fade_out_ms": 5.0, "snap": snap}  # fmt: skip
    notes = [(60, 0.02, 1, 100), (60, 0.2, 1, 127), (63, 0.45, 1, 64.5), (55, -0.05, 1, 90), (60, 0.2001, 1, 30)]
    for more in ({}, {"transpose": -5.0, "fade_out_ms": 0.0}, {"transpose": 7.5}):
        args = ({**pad, **more}, notes, FRAMES, 100.0, RATE)
        alike(drumrack.simpler(*args), python(drumrack.simpler, *args), str(more))
    assert not drumrack.simpler(pad, [], 100, 100.0, RATE).any()


def test_a_file_is_measured_the_same() -> None:
    time = np.arange(5 * RATE) / RATE
    beat = np.sin(2 * np.pi * 55 * time) * np.exp(-(time % 0.5) * 8)
    song = np.stack([beat + 0.1 * here.standard_normal(len(time)), beat + 0.05 * here.standard_normal(len(time))], 1)
    sounds = {"song": song * 0.5, "clipped": np.clip(song * 3, -0.8, 0.8), "one side": song[:, :1] * 0.5,
              "quiet": song * 1e-4, "nothing": np.zeros((9000, 2)), "short": song[:9000] * 0.3,
              "clipped left": np.clip(song * [4.0, 0.2], -0.7, 0.7)}  # fmt: skip
    for name, x in sounds.items():
        crushed = checks.crush(x, RATE)
        python = {**brief._brief(x, RATE), "crush": {k: v for k, v in crushed.items() if k != "by_channel"}}
        python |= {"notes": [note]} if (note := checks.crush_note(crushed)) else {}
        sheet, bars = dsp.measured(x, RATE, 5, 1.7)
        assert sheet == python, name
        blocks = audiolog.bar_blocks(x, RATE, 5, 1.7)
        assert list(bars) == list(blocks)
        for bar, (powers, peak) in blocks.items():
            assert bars[bar][1] == peak and bars[bar][0] == pytest.approx(powers, rel=1e-9, abs=1e-20)
    assert dsp.measured(sounds["song"], RATE)[1] == {}


def test_what_rust_cannot_do_is_said(python: Callable[..., Any]) -> None:
    with pytest.raises(ValueError, match="missing field"):
        dsp.run({"device": "Compressor2"}, noise(10), RATE)
    device: Any = {"name": "eq", "native": eq(), "moves": [move("Unheard/Of", (0.0, 1.0))]}
    with pytest.raises(ValueError, match="nothing is known of how Unheard/Of glides"):
        dsp.run_device(device, noise(10), RATE, 120.0, 0.0, None, element("Eq8", **EQ))
