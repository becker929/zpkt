"""Live's meters read off its window: does the screen show sound? No model looks at anything.

`snapshot` takes a picture of Live's main window through Hammerspoon (the app that holds the Mac's screen-recording
grant on a rig; the same route zpkt.ableton_live.ui takes for System Events) and reads it as pixels. `lit` compares a
picture taken while a sound plays with one taken in silence and finds the meters: pixels that are dark in silence
and meter-coloured (green, yellow or red, well saturated) with sound, standing as thin upright bars under the
window's toolbar. It answers with how many there are, where, and which is Main's. In the Arrangement a track's
meter is a pair of short bars in its row, and Main's row is pinned under the tracks, so Main's meter is the lowest
short bar (the rightmost one in that row: the row's routing chooser shows a smaller meter to its left). Tall bars
are the meters of the devices shown under the tracks.

This is a check of what a person would see, not a measurement of level: `zpkt.ableton_live.probe` reads the meters as
numbers. A rig without Hammerspoon, or without the grant, raises ScreenError with what to do.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from zpkt.ableton_live import ui

TOOLBAR_PX = 70  # the transport's play key lights up too: nothing above this row counts
MIN_BAR_PX = 3  # a meter that shows sound is at least this high
MAX_BAR_W = 14  # and no wider than this
ROW_BAR_PX = 40  # a track's meter in an Arrangement row is at most this high; a device's meter is higher


class ScreenError(RuntimeError):
    """Live's window could not be photographed. The message says why and what to do."""


def read_bmp(path: Path) -> Any:
    """A BMP file (24 or 32 bits, uncompressed) as an array of height x width x 3, red green blue, top row first."""
    import numpy as np

    raw = path.read_bytes()
    if raw[:2] != b"BM":
        raise ScreenError(f"{path.name} is not a BMP picture")
    offset, _, width, height, _, bits = struct.unpack_from("<IIiiHH", raw, 10)
    if bits not in (24, 32):
        raise ScreenError(f"{path.name} has {bits} bits a pixel; 24 or 32 can be read")
    step = bits // 8
    row = (width * step + 3) & ~3
    rows = abs(height)
    data = np.frombuffer(raw, dtype=np.uint8, count=row * rows, offset=offset).reshape(rows, row)
    px = data[:, : width * step].reshape(rows, width, step)[:, :, 2::-1]  # blue green red (alpha) -> red green blue
    return px if height < 0 else px[::-1]


TRIES = 3


def snapshot(timeout: float = 6.0) -> Any:
    """Live's main window as pixels (height x width x 3). Live is not brought to the front and nothing is clicked."""
    if not shutil.which("hs"):
        raise ScreenError("Hammerspoon's command line (hs) is not on this Mac: Live's window cannot be photographed")
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "live.bmp"
        lua = (
            f'local a = hs.application.find("{ui.PROCESS}"); local w = a and a:mainWindow(); '
            'if not w then return "ZPKT no window" end; local img = w:snapshot(); '
            f'if not img then return "ZPKT no picture" end; img:saveToFile([[{out}]], "bmp"); return "ZPKT ok"'
        )
        # Hammerspoon answers in about 0.1 s. `hs` is given an empty stdin: with one it inherits and that stays open
        # (a browser test's, a pipe's) it never comes back. Short waits and more tries cover a busy Hammerspoon.
        run = None
        for _ in range(TRIES):
            try:
                run = subprocess.run(
                    ["hs", "-c", lua], capture_output=True, text=True, timeout=timeout / TRIES, stdin=subprocess.DEVNULL
                )
                break
            except subprocess.TimeoutExpired:
                continue
        if run is None:
            raise ScreenError(f"Hammerspoon did not answer in {timeout:g} s ({TRIES} tries)")
        said = next((line for line in run.stdout.splitlines() if line.startswith("ZPKT ")), "")
        if said == "ZPKT no window":
            raise ScreenError("Live has no main window (is Live running?)")
        if said != "ZPKT ok" or not out.exists():
            raise ScreenError(
                "Hammerspoon could not photograph Live's window: allow Hammerspoon under Screen & System Audio "
                f"Recording in System Settings ({(run.stderr or run.stdout).strip()[-200:]})"
            )
        return read_bmp(out)


def meter_coloured(px: Any) -> Any:
    """Which pixels have a meter's colour: bright, well saturated, and green, yellow, orange or red (no blue)."""
    import numpy as np

    p = px.astype(np.int16)
    r, g, b = p[:, :, 0], p[:, :, 1], p[:, :, 2]
    top, low = np.maximum(r, g), np.minimum(np.minimum(r, g), b)
    return (top >= 140) & (top - low >= 90) & (b <= top - 80)


def lit(sound: Any, quiet: Any) -> dict[str, Any]:
    """The meters that show sound: {"pixels" (how many lit), "bars": [{"x", "y", "w", "h"}] (each upright run of
    lit pixels, top to bottom), "main": Main's meter ({"x", "y", "w", "h", "fill": the lit share of its well, 0 to
    1}) or None when no track's meter is lit, "size": [width, height]}. `sound` and `quiet` are two `snapshot`s of
    the same window."""
    import numpy as np

    if sound.shape != quiet.shape:
        raise ScreenError("Live's window changed size between the two pictures")
    dark = quiet.astype(np.int16).max(axis=2) < 110
    on = meter_coloured(sound) & dark & ~meter_coloured(quiet)
    on[:TOOLBAR_PX] = False
    bars: list[dict[str, int]] = []
    cols = np.flatnonzero(on.any(axis=0))
    groups = np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1) if len(cols) else []
    for g in groups:
        if not 1 <= len(g) <= MAX_BAR_W:
            continue
        rows = np.flatnonzero(on[:, g[0] : g[-1] + 1].any(axis=1))
        for run in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
            if len(run) >= MIN_BAR_PX:
                bars.append({"x": int(g[0]), "y": int(run[0]), "w": len(g), "h": len(run)})
    bars.sort(key=lambda b: (b["y"] + b["h"], b["x"]))
    main: dict[str, Any] | None = None
    short = [b for b in bars if b["h"] <= ROW_BAR_PX]
    if short:
        low = max(b["y"] + b["h"] for b in short)
        main = dict(max((b for b in short if low - (b["y"] + b["h"]) <= 6), key=lambda b: b["x"]))
        well = quiet[:, main["x"]].astype(np.int16).max(axis=1) < 110  # the meter's dark well, in silence
        top, bottom = main["y"], main["y"] + main["h"] - 1
        while top > 0 and well[top - 1]:
            top -= 1
        while bottom < len(well) - 1 and well[bottom + 1]:
            bottom += 1
        main["fill"] = round(main["h"] / (bottom - top + 1), 2)
    return {
        "pixels": int(sum(b["w"] * b["h"] for b in bars)),
        "bars": bars,
        "main": main,
        "size": [int(sound.shape[1]), int(sound.shape[0])],
    }
