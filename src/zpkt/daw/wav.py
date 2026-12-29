"""The finished song as a file, written in no time after an edit.

A song of two minutes is 50 MB, and a USB disk takes half a second for that (`zpkt.daw.places`). After a cut most of it
is what the file before had. So the process that keeps the plug-ins open (`zpkt.daw.keep`) remembers what it wrote
last. The disk makes a clone of that file, which shares its blocks and takes no time. Only what the edit changed is
written into it. macOS has clones on every APFS disk, Linux on btrfs and XFS. Where there are none, the file is written
whole.

A disk like that is often the slow one. If the rig names a folder on a fast disk (`zpkt.daw.places`), that process
writes the file there. The project's folder gets a link to it at once, so its path is good from then on. The file itself
takes the link's place soon after, while nobody waits (`follow`).
"""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import os
import struct
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

import numpy as np

FILES = 2  # so many are remembered, with their sound
MOST = 0.5  # a change that is longer than this share of the file is written with the rest

LEFT_S = 10.0  # so long after the link has gone its file stays: somebody may have looked up where it led, to open that
CALM_S = 3.0  # nobody has asked for a render for so long: then the slow disk is given its files
PIECE_B = 4 << 20  # so much is copied before it looks whether a render has begun

later: Callable[[Callable[[], object]], None] | None = None  # in a process that stays: do this when nobody waits
quiet = threading.Event()  # and nobody waits now
quiet.set()
ending = threading.Event()  # the process ends: no more waiting
_lock = threading.RLock()
_last: OrderedDict[str, tuple[Path, tuple[int, int], np.ndarray, int]] = OrderedDict()
_near: set[tuple[Path, Path]] = set()  # the fast folders that were written into, each with the project's own


def write(file: Path, audio: np.ndarray, rate: int, what: str = "", near: Path | None = None) -> bool:
    """`audio` as a WAV file of 32-bit floats. `what` it is stays the same from one edit to the next: the file of before
    is the one to clone. Who plays a file of this name already goes on playing it. `near` is a folder on a fast disk to
    write it in first, if there is one. Answers whether it was cloned."""
    if near is not None and nearer(near, file.parent):
        try:
            return _write(near / file.name, audio, rate, what, link=file)
        except (OSError, RuntimeError):  # that disk is full, or this one has no links
            (near / file.name).unlink(missing_ok=True)
    return _write(file, audio, rate, what)


def put_off(work: Callable[[], object]) -> None:
    """Do this when nobody waits."""
    if later is not None:
        later(work)


def nearer(near: Path, folder: Path) -> bool:
    """Is a file written sooner there, and does this process stay to put it into its folder?"""
    return later is not None and _apart(near, folder)


def _apart(near: Path, folder: Path) -> bool:
    """Are the two on different disks? Else there is nothing to win."""
    try:
        near.mkdir(parents=True, exist_ok=True)
        return near.stat().st_dev != folder.stat().st_dev
    except OSError:
        return False


def _write(file: Path, audio: np.ndarray, rate: int, what: str, link: Path | None = None) -> bool:
    import soundfile as sf

    tmp = file.with_suffix(f".{os.getpid()}.tmp.wav")
    try:
        cloned = bool(what) and _changed_only(tmp, audio, rate, what)
        if not cloned:
            sf.write(tmp, audio.T, rate, subtype="FLOAT")
        with _lock:  # `follow` sees both or none
            tmp.replace(file)
            if link is not None and not _linked(link, file):
                _link(link, file)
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
    if link is not None and later is not None:
        both = file.parent, link.parent
        _near.add(both)
        later(lambda: follow(*both))
    return cloned


def _link(link: Path, file: Path) -> None:
    tmp = link.with_suffix(f".{os.getpid()}.tmp.wav")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(file)
    tmp.replace(link)


def follow(near: Path, folder: Path) -> None:
    """Put the files that are still links in `folder` there themselves. Those that have been there for `LEFT_S` are
    deleted from `near`, but for the one that the next is cloned from. It waits until edits no longer come one after
    another: a disk that is busy with the last one holds up the next."""
    for made in near.glob("*.wav"):
        if ".tmp" in made.suffixes:
            continue
        file = folder / made.name
        with contextlib.suppress(OSError):
            if _linked(file, made):
                _calm()
                stamp, tmp = _stamp(made), file.with_suffix(f".{os.getpid()}.copy.tmp.wav")
                try:
                    _copy(made, tmp)
                    with _lock:
                        if _stamp(made) != stamp or not _linked(file, made):
                            continue  # it was written again meanwhile, and that asked for another `follow`
                        tmp.replace(file)
                finally:
                    tmp.unlink(missing_ok=True)
            with _lock:
                if _left(file, made) and made not in [held[0] for held in _last.values()]:
                    made.unlink(missing_ok=True)


def _calm() -> None:
    since = time.monotonic()
    while time.monotonic() - since < CALM_S and not ending.wait(0.05):
        if not quiet.is_set():
            quiet.wait()
            since = time.monotonic()


def finish() -> None:
    """The process ends: leave every file in its project's folder. What is still in the fast one goes next time."""
    _last.clear()
    quiet.set()
    ending.set()
    for near, folder in _near:
        follow(near, folder)
    _near.clear()
    ending.clear()


def _left(file: Path, made: Path) -> bool:
    """Has the link been gone for a while?"""
    if not file.exists(follow_symlinks=False):
        return True
    return not _linked(file, made) and time.time() - file.lstat().st_mtime >= LEFT_S


def _linked(file: Path, made: Path) -> bool:
    return file.is_symlink() and file.readlink() == made


def _copy(file: Path, to: Path) -> None:
    with open(file, "rb") as given, open(to, "wb") as out:
        while piece := given.read(PIECE_B):
            quiet.wait()
            out.write(piece)
            out.flush()
            os.fsync(out.fileno())  # else the slow disk is behind by all of it when the next render begins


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
