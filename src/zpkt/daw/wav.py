"""The finished song as a file, written in no time after an edit.

A song of two minutes is 50 MB, and a USB disk takes half a second for that (`zpkt.daw.places`). After a cut most of it
is what the file before had. So the process that keeps the plug-ins open (`zpkt.daw.keep`) remembers what it wrote
last. The disk makes a clone of that file, which shares its blocks and takes no time. Only what the edit changed is
written into it. macOS has clones on every APFS disk, Linux on btrfs and XFS. Where there are none, the file is written
whole.
"""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import os
import struct
import sys
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np

FILES = 2  # so many are remembered, with their sound
MOST = 0.5  # a change that is longer than this share of the file is written with the rest

_lock = threading.Lock()
_last: OrderedDict[str, tuple[Path, tuple[int, int], np.ndarray, int]] = OrderedDict()


def write(file: Path, audio: np.ndarray, rate: int, what: str = "") -> bool:
    """`audio` as a WAV file of 32-bit floats. `what` it is stays the same from one edit to the next: the file of before
    is the one to clone. Who plays a file of this name already goes on playing it. Answers whether it was cloned."""
    import soundfile as sf

    tmp = file.with_suffix(f".{os.getpid()}.tmp.wav")
    try:
        cloned = bool(what) and _changed_only(tmp, audio, rate, what)
        if not cloned:
            sf.write(tmp, audio.T, rate, subtype="FLOAT")
        tmp.replace(file)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if what:
        held = file, _stamp(file), np.array(audio), rate  # it can be a view of something longer, or of a file
        with _lock:
            _last.pop(what, None)
            _last[what] = held
            while len(_last) > FILES:
                _last.popitem(last=False)
    return cloned


def _stamp(file: Path) -> tuple[int, int]:
    found = file.stat()
    return found.st_mtime_ns, found.st_size


def _changed_only(tmp: Path, audio: np.ndarray, rate: int, what: str) -> bool:
    with _lock:
        held = _last.get(what)
    if held is None:
        return False
    before, stamp, was, its_rate = held
    if was.shape != audio.shape or its_rate != rate:
        return False
    other = np.flatnonzero((was != audio).any(axis=0))
    first, last = (int(other[0]), int(other[-1]) + 1) if len(other) else (0, 0)
    if last - first > MOST * audio.shape[1]:
        return False
    try:
        if not clone(before, tmp):
            return False
        if _stamp(before) != stamp:  # it is another file by now
            raise ValueError(f"{before} was written again")
        with open(tmp, "r+b") as out:
            peak, data = _chunks(out.read(4096))
            if data is None or out.seek(0, os.SEEK_END) - data != audio.size * 4:
                raise ValueError(f"{before} is not laid out as it was written")
            out.seek(data + first * 4 * len(audio))
            out.write(np.ascontiguousarray(audio[:, first:last].T, dtype="<f4"))
            if peak is not None:  # the loudest sample of each channel, and where it is
                at = np.abs(audio).argmax(axis=1)
                out.seek(peak + 8)
                out.write(b"".join(struct.pack("<fI", abs(row[k]), k) for row, k in zip(audio, at, strict=True)))
        return True
    except (OSError, ValueError):
        tmp.unlink(missing_ok=True)
        return False


def _chunks(head: bytes) -> tuple[int | None, int | None]:
    """Where the contents of a WAV file's PEAK chunk and of its data begin."""
    at, peak = 12, None
    while head[:4] == b"RIFF" and at + 8 <= len(head):
        name, size = struct.unpack_from("<4sI", head, at)
        if name == b"data":
            return peak, at + 8
        if name == b"PEAK":
            peak = at + 8
        at += 8 + size + size % 2
    return None, None


def clone(file: Path, to: Path) -> bool:
    """A copy that shares the file's blocks until one of the two is changed. False where the disk has no such thing."""
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        return bool(libc.clonefile(os.fsencode(file), os.fsencode(to), 0) == 0)
    with contextlib.suppress(OSError), open(file, "rb") as given, open(to, "xb") as made:
        fcntl.ioctl(made, 0x40049409, given.fileno())  # FICLONE
        return True
    to.unlink(missing_ok=True)
    return False
