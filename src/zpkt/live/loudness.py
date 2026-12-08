"""Reading the loudness meters: a Max for Live device last on every track, return and Main sends, ten times a
second, how loud its track is (BS.1770 K-weighted RMS of each channel over 100 ms) as OSC over UDP.

The device is built and installed by contrib/mixdesk/loudness.py. This module only says what it sends and parses
it; the app owns the socket (zpkt.app.loudrec). A message is "/loud" with six numbers: the device's slot (which
track: 0 is Main, the installer numbers the rest), the song time in beats, 1 while Live plays, the K-weighted RMS
of the left and the right channel, and the sample peak of both since the last message.
"""

from __future__ import annotations

import struct
from typing import NamedTuple

LOUD_PORT = 8991  # where the devices send, and where the app listens
NAME = "zpkt loudness"  # the device's name in Live
SLOT = "slot"  # its one parameter: which track it is on
_ADDRESS = b"/loud\x00\x00\x00"


class Reading(NamedTuple):
    slot: int
    beat: float  # the song time, in beats
    playing: bool
    rms_left: float  # K-weighted, over 100 ms
    rms_right: float
    peak: float  # the sample peak since the last reading, both channels

    @property
    def power(self) -> float:
        """BS.1770's mean square of the block, the channels summed (weights 1)."""
        return self.rms_left**2 + self.rms_right**2


def parse(data: bytes) -> Reading | None:
    """A "/loud" message as a Reading; None for anything else, however it is broken."""
    if not data.startswith(_ADDRESS):
        return None
    try:
        start = len(_ADDRESS)
        end = data.index(b"\x00", start)
        tags = data[start + 1 : end].decode()
        i = (end + 4) & ~3
        values: list[float] = []
        for tag in tags:
            if tag == "f":
                values.append(struct.unpack(">f", data[i : i + 4])[0])
            elif tag == "i":
                values.append(float(struct.unpack(">i", data[i : i + 4])[0]))
            else:
                return None
            i += 4
    except (ValueError, struct.error, UnicodeDecodeError):
        return None
    if len(values) != 6:
        return None
    slot, beat, playing, left, right, peak = values
    return Reading(int(slot), beat, bool(playing), left, right, peak)


def message(reading: Reading) -> bytes:
    """The datagram a device sends for `reading` (for tests and the fake)."""
    return (
        _ADDRESS
        + b",ififff\x00"
        + struct.pack(
            ">ififff",
            reading.slot,
            reading.beat,
            int(reading.playing),
            reading.rms_left,
            reading.rms_right,
            reading.peak,
        )
    )


__all__ = ["LOUD_PORT", "NAME", "SLOT", "Reading", "message", "parse"]
