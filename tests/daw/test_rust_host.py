"""The plug-in host in Rust (`zpkt-daw/crates/zpkt-host`) against `zpkt.daw.host`: the same samples.

    ZPKT_RUST_HOST=zpkt-daw/target/debug/zpkt-seat uv run pytest tests/daw/test_rust_host.py

The toy plug-in is always tried. So is every free plug-in below that the machine has (on Ubuntu: `apt install
dpf-plugins-vst dpf-plugins-vst3 dragonfly-reverb-vst dragonfly-reverb-vst3 lsp-plugins-vst`). `test_kept.py` with the
same setting tries a plug-in that is kept open."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from tests.daw import toy
from zpkt.daw import host, rust_host

RATE, SECONDS = 44100, 8
FREE = [
    *(f"/usr/lib/vst/{name}-vst.so" for name in ("3BandEQ", "MVerb", "MaBitcrush", "SoulForce", "Kars", "Nekobi")),
    *(f"/usr/lib/vst/lsp-plugins/{name}-stereo.so" for name in ("compressor", "mb-compressor", "limiter")),
    *(f"/usr/lib/lxvst/Dragonfly{name}Reverb-vst.so" for name in ("Hall", "Plate")),
    *(f"/usr/lib/vst3/{name}.vst3" for name in ("3BandEQ", "MVerb", "MaPitchshift", "SoulForce", "Kars", "Nekobi")),
    *(f"/usr/lib/vst3/Dragonfly{name}Reverb.vst3" for name in ("Hall", "Plate")),
]
NOTES = [[40 + 7 * k % 24, k / 2, 0.45, 60 + k % 60] for k in range(4 * SECONDS)]
KNOBS = [
    {"path": None, "param": param, "events": [[0, 0.2], [8, 0.9], [8, 0.1], [16, 0.6]], "range": [0.0, 1.0],
     "step": False} for param in (0, 1)
]  # fmt: skip

pytestmark = pytest.mark.skipif(rust_host.program() is None, reason="ZPKT_RUST_HOST names no program")

# Each in a process of its own: a plug-in may keep something from the one before it.
SAVE = """
import sys, struct
from pathlib import Path
from zpkt.daw import vst2, vst3
path, out = sys.argv[1:]
if path.endswith(".vst3"):
    with vst3.Vst3(path, rate=44100) as fx: state = fx.state()
else:
    with vst2.Vst2(path, rate=44100) as fx:
        state = fx.chunk() if fx.has_chunks else bytes(28) + struct.pack(f"<{fx.params}f", *map(fx.get, range(fx.params)))
Path(out).write_bytes(state)
"""
RUN = "import sys, json; from zpkt.daw import host; host.run_chain(json.loads(sys.argv[1]))"


def python(*args: str) -> None:
    subprocess.run([sys.executable, "-c", *args], check=True, timeout=60)


def rust(job: dict[str, Any]) -> dict[str, Any]:
    process = rust_host.Process("--chain")
    line = rust_host.Line(process.end)
    line.say({key: job[key] for key in ("devices", "blobs", "rate")})
    assert "open" in line.hear()[0]
    line.say({"job": job})
    answer, _sound = line.hear()
    process.join(5)
    line.close()
    return answer


def compared(folder: Path, devices: list[Any], instrument: bool = False) -> dict[str, Any]:
    """The chain in both, over noise with a pause in it, or over notes. Answers Rust's record."""
    sound = np.random.default_rng(1).standard_normal((2, SECONDS * RATE)).astype(np.float32) * np.float32(0.1)
    sound[:, 3 * RATE : 5 * RATE] = 0
    np.save(folder / "in.npy", sound)
    job = {
        "rate": RATE, "frames": SECONDS * RATE, "tempo": 153.0, "start_beat": 3.7, "keys": {}, "devices": devices,
        "notes": NOTES if instrument else [], "input": None if instrument else str(folder / "in.npy"),
        "blobs": str(folder),
    }  # fmt: skip
    python(RUN, json.dumps({**job, "output": str(folder / "python.npy")}))
    answer = rust({**job, "output": str(folder / "rust.npy")})
    assert "done" in answer, answer
    right, made = np.load(folder / "python.npy"), np.load(folder / "rust.npy")
    assert np.array_equal(right, made), f"apart by {np.abs(right - made).max()}"
    return dict(answer["done"])


def test_a_chain_is_the_same_samples(tmp_path: Path) -> None:
    built = toy.build(tmp_path)
    kinds: list[dict[str, Any]] = [{"feedback": 0.5, "delay": 3000}, {"motion": 0.5, "delay": 77}, {"feedback": 0.2}]
    chain = [{**toy.device(built, tmp_path, **kind), "moves": KNOBS[:1]} for kind in kinds]
    row = {"kind": "parallel", "name": "side by side", "parallel": [chain[:1], chain[1:]]}
    found = compared(tmp_path, [*chain, row])
    assert [device["name"] for device in found["devices"]] == ["toy", "toy", "toy", "side by side"]


def test_an_instrument_is_the_same_samples(tmp_path: Path) -> None:
    built = toy.build(tmp_path, instrument=True)
    compared(tmp_path, [toy.device(built, tmp_path, motion=0.2)], instrument=True)


def test_what_is_wrong_is_said(tmp_path: Path) -> None:
    job = {"rate": RATE, "frames": RATE, "tempo": 120.0, "start_beat": 0.0, "blobs": str(tmp_path), "output": "x"}
    unit = str(tmp_path)  # it is there, and no Audio Unit is opened
    for device, why in (
        ({"kind": "vst3", "name": "Gone", "path": "/gone.vst3"}, "Gone: no plug-in at /gone.vst3"),
        ({"kind": "au", "name": "Unit", "path": unit}, "Unit is an Audio Unit"),
        ({"kind": "vst2", "name": "Folder", "path": unit}, "did not load"),
        ({"kind": "live", "name": "Operator"}, "Operator: no plug-in at (no path)"),
    ):
        assert why in rust({**job, "devices": [device]})["failed"]
        with pytest.raises((RuntimeError, ImportError, ValueError)):
            host.run_chain({**job, "devices": [device]})


@pytest.mark.parametrize("path", [pytest.param(path, id=path.removeprefix("/usr/lib/")) for path in FREE])
def test_a_free_plug_in_is_the_same_samples(path: str, tmp_path: Path) -> None:
    if not Path(path).exists():
        pytest.skip("not installed")
    python(SAVE, path, str(tmp_path / "saved"))
    name = Path(path).stem.removesuffix("-vst")
    device = {"kind": "vst3" if path.endswith(".vst3") else "vst2", "name": name, "path": path, "moves": KNOBS}
    if (tmp_path / "saved").stat().st_size:
        device["state"] = "saved"
    compared(tmp_path, [device], instrument=name in ("Kars", "Nekobi"))
