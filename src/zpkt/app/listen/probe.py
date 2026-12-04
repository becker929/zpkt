"""A known sound, and a way to say what a stretch of sound is: the two ends of every check of the Listen chain.

The known sound is the test tone: a sine of 400 Hz whose peak is 8 dB under full scale, the same in both channels.
`tone` gives it as the stream's own format (16-bit little-endian stereo), `ToneListener` hands it out in real time as
a listener's queue would, and `write_wav` writes it as a file for Live to play. `measure` reads such PCM back: its
frequency, its peak and RMS in dBFS, how pure it is and whether it has holes. A check plays the tone at one end of a
stretch of the chain and measures at the other; `tone_faults` says in plain words what is wrong with a measurement.

The tone is a test signal, made on the Mac and only played by the page: nothing in the browser makes sound
(contrib/docs/sound.md).
"""

from __future__ import annotations

import math
import struct
import time
import wave
from array import array
from pathlib import Path
from typing import Any

from zpkt.app.listen import CHANNELS, FRAME

TONE_HZ = 400.0
TONE_DBFS = -8.0  # the peak; a sine's RMS is 3.01 dB under its peak
TONE_RATE = 48000
CHUNK_S = 0.02  # the pieces a capture gives
HZ_WITHIN = 1.0
DB_WITHIN = 0.5
PURE = 0.98  # of a clean tone's energy is at its frequency
HOLE_S = 0.005  # a window this long that is nearly silent, inside sound, is a hole


def tone(rate: int = TONE_RATE, seconds: float = 1.0, hz: float = TONE_HZ, dbfs: float = TONE_DBFS) -> bytes:
    """`seconds` of the tone at `rate`, as s16le stereo. One second of it (or any whole number of its cycles) can be
    played end to end without a click."""
    amp = 10 ** (dbfs / 20) * 32767
    step = 2 * math.pi * hz / rate
    out = array("h")
    for i in range(round(seconds * rate)):
        v = round(amp * math.sin(step * i))
        out.append(v)
        out.append(v)
    return out.tobytes() if struct.pack("=h", 1) == struct.pack("<h", 1) else _swapped(out)


def _swapped(a: array[int]) -> bytes:
    a = array("h", a)
    a.byteswap()
    return a.tobytes()


def write_wav(path: Path, rate: int = 44100, seconds: float = 4.0) -> Path:
    """The tone as a WAV file (16-bit stereo), for Live to play. `seconds` of 400 Hz is a whole number of cycles
    whenever seconds * 400 is whole, so the file loops without a click."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(tone(rate, seconds))
    return path


class ToneListener:
    """The tone in real time, with a listener's `get`: a piece every 20 ms, never ahead of the clock by more than
    one piece, so a player's buffer sees what a capture would give it."""

    source = "test tone"
    dropped = 0

    def __init__(self, rate: int = TONE_RATE) -> None:
        self.rate = rate
        self._second = tone(rate, 1.0)
        self._at = 0  # bytes into the second
        self._size = round(rate * CHUNK_S) * FRAME
        self._next = time.monotonic()

    def get(self, timeout: float = 1.0) -> bytes:
        wait = self._next - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._next = max(self._next + CHUNK_S, time.monotonic() - 0.25)  # after a stall, do not flood
        chunk = self._second[self._at : self._at + self._size]
        if len(chunk) < self._size:
            chunk += self._second[: self._size - len(chunk)]
        self._at = (self._at + self._size) % len(self._second)
        return chunk


def measure(pcm: bytes, rate: int) -> dict[str, Any]:
    """What `pcm` (s16le stereo at `rate`) is: {"seconds", "peak_db", "rms_db" (dBFS; -120 for silence), "hz" (the
    strongest frequency; 0 for silence), "pure" (the share of the energy within a few bins of it), "holes" (windows
    of 5 ms that are nearly silent although the sound around them is not), "balance_db" (left minus right)}."""
    import numpy as np

    data = np.frombuffer(pcm[: len(pcm) - len(pcm) % FRAME], dtype="<i2").astype(np.float64) / 32768.0
    frames = data.reshape(-1, CHANNELS)
    n = len(frames)
    if n == 0:
        return {
            "seconds": 0.0,
            "peak_db": -120.0,
            "rms_db": -120.0,
            "hz": 0.0,
            "pure": 0.0,
            "holes": 0,
            "balance_db": 0.0,
        }

    def db(x: float) -> float:
        return round(20 * math.log10(x), 2) if x > 1e-6 else -120.0

    mono = frames.mean(axis=1)
    peak = float(np.abs(frames).max())
    rms = float(np.sqrt((mono**2).mean()))
    left, right = (float(np.sqrt((frames[:, c] ** 2).mean())) for c in (0, 1))
    hz, pure = 0.0, 0.0
    if rms > 1e-5 and n >= 256:
        spec = np.abs(np.fft.rfft(mono * np.hanning(n))) ** 2
        spec[0] = 0.0
        k = int(spec.argmax())
        if 0 < k < len(spec) - 1:  # the peak between bins, by a parabola through the three around it
            a, b, c = (math.log(max(spec[j], 1e-30)) for j in (k - 1, k, k + 1))
            bend = a - 2 * b + c
            hz = (k + (0.5 * (a - c) / bend if bend else 0.0)) * rate / n
        else:
            hz = k * rate / n
        total = float(spec.sum())
        pure = float(spec[max(1, k - 3) : k + 4].sum()) / total if total else 0.0
    win = max(1, round(HOLE_S * rate))
    whole = n - n % win
    holes = 0
    if whole and rms > 1e-4:
        levels = np.sqrt((mono[:whole].reshape(-1, win) ** 2).mean(axis=1))
        holes = int((levels < rms * 0.05).sum())
    return {
        "seconds": round(n / rate, 3),
        "peak_db": db(peak),
        "rms_db": db(rms),
        "hz": round(hz, 2),
        "pure": round(pure, 4),
        "holes": holes,
        "balance_db": round(db(left) - db(right), 2) if left > 1e-6 and right > 1e-6 else 0.0,
    }


def tone_faults(found: dict[str, Any], level: bool = True, hz: float = TONE_HZ, dbfs: float = TONE_DBFS) -> list[str]:
    """What is wrong with `found` (a `measure`) as the test tone, in plain words; [] when it is the tone. With
    `level` False only the frequency, the purity and the holes are checked: after Live's own Main chain the tone's
    level is whatever the chain makes it."""
    out = []
    if found["rms_db"] <= -90:
        return ["silence"]
    if abs(found["hz"] - hz) > HZ_WITHIN:
        out.append(f"{found['hz']:g} Hz, not {hz:g}")
    if level and abs(found["peak_db"] - dbfs) > DB_WITHIN:
        out.append(f"a peak of {found['peak_db']:g} dBFS, not {dbfs:g}")
    if level and abs(found["rms_db"] - (dbfs - 3.01)) > DB_WITHIN:
        out.append(f"an RMS of {found['rms_db']:g} dBFS, not {dbfs - 3.01:g}")
    if found["pure"] < PURE:
        out.append(f"only {found['pure']:.0%} of the energy is at the tone (something else sounds, or it is distorted)")
    if found["holes"]:
        out.append(f"{found['holes']} hole{'s' if found['holes'] != 1 else ''} of 5 ms (dropouts)")
    if level and abs(found["balance_db"]) > DB_WITHIN:
        out.append(f"left and right differ by {found['balance_db']:g} dB")
    return out
