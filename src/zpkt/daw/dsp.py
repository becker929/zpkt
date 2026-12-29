"""The sound code in Rust (`zpkt-daw/crates/zpkt-dsp`), where it is built: `make rust`.

It makes what `zpkt.daw.native` and `zpkt.daw.drumrack` make, faster: the same samples, so the cache holds for both.
Without it they do it themselves. `ZPKT_DSP=off` says so too, and `ZPKT_DSP=PATH` names another library.

    if dsp.lib():
        out = dsp.run(settings, audio, rate)

A call lets go of Python's lock, so the pads of a rack and the chains of a song run side by side in threads.
"""

from __future__ import annotations

import ctypes
import functools
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

VERSION = 3  # of the functions (ffi.rs)
FILE = Path(sys.prefix) / "lib" / ("libzpkt_dsp.dylib" if sys.platform == "darwin" else "libzpkt_dsp.so")
AT, SIZE, REAL = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_double
TEXT = [ctypes.c_char_p, SIZE]
FUNCTIONS: dict[str, tuple[Any, list[Any]]] = {
    "zpkt_dsp_version": (ctypes.c_uint32, []),
    "zpkt_dsp_error": (SIZE, [ctypes.c_char_p, SIZE]),
    "zpkt_memory_new": (AT, [AT]),
    "zpkt_memory_free": (None, [AT]),
    "zpkt_run": (ctypes.c_int64, [*TEXT, AT, SIZE, AT, REAL, AT, ctypes.c_bool, AT, SIZE]),
    "zpkt_run_device": (ctypes.c_int64, [*TEXT, *TEXT, AT, SIZE, AT, REAL, REAL, REAL, AT]),
    "zpkt_mixer_gains": (ctypes.c_int64, [*TEXT, REAL, REAL, SIZE, REAL, REAL, REAL, AT]),
    "zpkt_send_gains": (ctypes.c_int64, [*TEXT, SIZE, REAL, REAL, REAL, AT]),
    "zpkt_simpler": (ctypes.c_int64, [*TEXT, AT, SIZE, REAL, AT, SIZE, SIZE, REAL, AT]),
    "zpkt_measure": (ctypes.c_int64, [AT, SIZE, SIZE, REAL, ctypes.c_int64, REAL, AT, SIZE]),
}


@functools.cache
def lib() -> Any:
    """The library, or None: not built, switched off, or of another version than this."""
    said = os.environ.get("ZPKT_DSP", "")
    if said.lower() in ("off", "0", "no", "false"):
        return None
    file = Path(said) if said else FILE
    if not said and not file.exists():
        return None
    found = ctypes.CDLL(str(file))
    if not hasattr(found, "zpkt_dsp_version") or found.zpkt_dsp_version() != VERSION:
        return None
    for name, (answers, takes) in FUNCTIONS.items():
        getattr(found, name).restype, getattr(found, name).argtypes = answers, takes
    return found


class Held:
    """What a device keeps from one piece of a sound to the next."""

    def __init__(self, of: Held | None = None) -> None:
        self.at: int = lib().zpkt_memory_new(of.at if of else None)

    def __del__(self) -> None:
        lib().zpkt_memory_free(self.at)


def _text(value: Any) -> tuple[bytes, int]:
    text = json.dumps(value).encode()
    return text, len(text)


def _stereo(audio: Any, frames: int | None = None) -> np.ndarray:
    """Two sides one after the other, `frames` long: what is not there is silence."""
    audio = np.ascontiguousarray(audio, dtype=np.float64)
    if frames is not None and audio.shape[1] != frames:
        fitted = np.zeros((2, frames))
        fitted[:, : audio.shape[1]] = audio[:, :frames]
        return fitted
    return audio


def _made(answer: int) -> int:
    if answer < 0:
        why = ctypes.create_string_buffer(2000)
        long = lib().zpkt_dsp_error(why, len(why))
        raise ValueError(f"the sound code: {why.raw[:long].decode(errors='replace')}")
    return answer


def run(
    settings: Mapping[str, Any], audio: np.ndarray, rate: float, key: np.ndarray | None = None,
    held: Held | None = None, last: bool = True,
) -> np.ndarray:  # fmt: skip
    """`native.run`."""
    fed = _stereo(audio)
    heard = _stereo(key, fed.shape[1]) if key is not None else None
    room = fed.shape[1] + round(rate / 50)  # a Compressor that looks ahead gives back what it held: 10 ms at most
    out = np.empty((2, room), dtype=np.float32)
    frames = _made(
        lib().zpkt_run(
            *_text(settings),
            fed.ctypes.data,
            fed.shape[1],
            heard.ctypes.data if heard is not None else None,
            float(rate),
            held.at if held else None,
            last,
            out.ctypes.data,
            room,
        )
    )
    return np.ascontiguousarray(out[:, :frames])


def run_device(
    device: Mapping[str, Any], audio: np.ndarray, rate: float, tempo: float, start_beat: float,
    key: np.ndarray | None = None, xml: bytes | None = None,
) -> np.ndarray:  # fmt: skip
    """`native.run_device`."""
    fed = _stereo(audio)
    frames = fed.shape[1]
    heard = _stereo(key, frames) if key is not None else None
    out = np.empty((2, frames), dtype=np.float32)
    _made(
        lib().zpkt_run_device(
            *_text({name: device.get(name) for name in ("native", "moves", "switch", "fade_s")}),
            xml,
            len(xml or b""),
            fed.ctypes.data,
            frames,
            heard.ctypes.data if heard is not None else None,
            float(rate),
            float(tempo),
            float(start_beat),
            out.ctypes.data,
        )
    )
    return out


def mixer_gains(
    moves: Mapping[str, Any], volume: float, pan: float, frames: int, rate: float, tempo: float, start_beat: float
) -> np.ndarray:
    """`native.mixer_gains`."""
    out = np.empty((2, frames))
    _made(lib().zpkt_mixer_gains(*_text(moves), volume, pan, frames, rate, tempo, start_beat, out.ctypes.data))
    return out


def send_gains(events: Sequence[Any], frames: int, rate: float, tempo: float, start_beat: float) -> np.ndarray:
    """`native.send_gains`."""
    out = np.empty(frames)
    _made(lib().zpkt_send_gains(*_text(events), frames, rate, tempo, start_beat, out.ctypes.data))
    return out


def simpler(
    settings: Mapping[str, Any], sample: np.ndarray, its_rate: int, notes: Sequence[Sequence[float]], frames: int,
    tempo: float, rate: int,
) -> np.ndarray:  # fmt: skip
    """`drumrack.simpler`, given the sample."""
    per_beat = 60.0 / tempo * rate
    hits = np.array([(start * per_beat, pitch, velocity) for pitch, start, _long, velocity in notes], dtype=np.float64)
    out = np.empty((2, frames))
    fed = _stereo(sample)
    _made(
        lib().zpkt_simpler(
            *_text(settings),
            fed.ctypes.data,
            fed.shape[1],
            float(its_rate),
            hits.ctypes.data,
            len(hits),
            frames,
            float(rate),
            out.ctypes.data,
        )
    )
    return out


def measured(
    x: np.ndarray, rate: int, first_bar: int = 1, bar_s: float = 0.0
) -> tuple[dict[str, Any], dict[int, tuple[list[float], float]]]:
    """`brief.short_sheet` and `audiolog.bar_blocks` (no bars without a `bar_s`) of a sound, a row for each frame."""
    fed, room = np.ascontiguousarray(x, dtype=np.float64), 1 << 20
    while True:
        out = ctypes.create_string_buffer(room)
        long = _made(lib().zpkt_measure(fed.ctypes.data, *fed.shape, float(rate), first_bar, bar_s, out, room))
        if long <= room:
            break
        room = long
    made = json.loads(out.raw[:long])
    return made["sheet"], {bar: (powers, peak) for bar, powers, peak in made["bars"]}
