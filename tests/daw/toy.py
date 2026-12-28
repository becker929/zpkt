"""The toy plug-in of the host's tests (toy_vst2.c), built once a session, and devices that carry it."""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import cast

import pytest

from zpkt.daw.model import Device

SOURCE = Path(__file__).with_name("toy_vst2.c")


def build(folder: Path, *, instrument: bool = False) -> Path:
    """The toy as a VST2 the host can load. Skips the test where it cannot be: no C compiler, or a Mac, whose host
    loads bundles."""
    compiler = shutil.which("cc")
    if compiler is None or sys.platform != "linux":
        pytest.skip("the toy plug-in is built with a C compiler, on Linux")
    made = folder / "toy.so"
    kind = ["-DINSTRUMENT"] if instrument else []
    subprocess.run([compiler, *kind, "-O2", "-shared", "-fPIC", "-o", str(made), str(SOURCE), "-lm"], check=True)
    return made


def device(
    toy: Path,
    blobs: Path,
    *,
    feedback: float = 0.0,
    motion: float = 0.0,
    delay: int = 1,
    alone: float = 0.0,
    sleeps: bool = False,
    secret: bool = False,
    crumbs: bool = False,
) -> Device:
    """The toy with these settings, saved as a set saves a VST2 without chunks."""
    state = b"toy".ljust(28, b"\0") + struct.pack(
        "<7f", feedback, motion, (delay - 1) / 99999, alone, sleeps, secret, crumbs
    )
    blobs.mkdir(parents=True, exist_ok=True)
    name = f"toy-{feedback:g}-{motion:g}-{delay}-{alone:g}-{sleeps:d}{secret:d}{crumbs:d}"
    (blobs / name).write_bytes(state)
    made = {"kind": "vst2", "name": "toy", "path": str(toy), "state": name, "index": 0, "tag": "toy", "xml": name,
            "on": True}  # fmt: skip
    return cast(Device, made)
