"""The processor's way with numbers too small to matter, while a plug-in renders.

    with fpu.flushing():
        fx.process(...)

A reverb's or a filter's tail falls towards zero and never gets there: its numbers become so small (below 1e-38,
-760 dB) that many processors work each one out in a slow way of their own. Audio threads therefore run with those
numbers rounded to zero, and a DAW sets that for its plug-ins. Python's thread does not have it, so a plug-in that
does not set it by itself rendered its tails up to eight times slower here than its music (measured with
open-source reverbs on an Intel processor, 28 December 2026).

The setting belongs to the thread and is a bit of the processor's floating-point control register. The C library
hands that register out (`fegetenv`) and takes it back (`fesetenv`). Where it lies in what is handed out is known
for the systems in `PLACES`; on any other nothing is changed.
"""

from __future__ import annotations

import contextlib
import ctypes
import platform
import sys
from collections.abc import Iterator

import numpy as np

FLUSH_X86 = 0x8040  # results (bit 15) and inputs (bit 6), in MXCSR
FLUSH_ARM = 1 << 24  # FZ, in FPCR
PLACES = {  # system, processor: (the register's offset in fenv_t, its bits)
    ("darwin", "arm64"): (8, FLUSH_ARM),
    ("darwin", "x86_64"): (4, FLUSH_X86),
    ("linux", "x86_64"): (28, FLUSH_X86),
    ("linux", "aarch64"): (0, FLUSH_ARM),
}
ENV_BYTES = 64  # more than any of these systems' fenv_t
wanted = True  # False leaves the register alone: how `zpkt daw speed` times a plug-in without it


def is_on() -> bool:
    """Does this thread round such numbers to zero now?"""
    tiny = np.full(4, 1e-38, dtype=np.float32)
    return not (tiny * np.float32(0.01)).any()


@contextlib.contextmanager
def flushing() -> Iterator[bool]:
    """Round them to zero in this thread, and put the register back afterwards. Answers whether it can be done."""
    place = PLACES.get((sys.platform, platform.machine()))
    if place is None or not wanted:
        yield False
        return
    libc = ctypes.CDLL(None)
    before = (ctypes.c_uint64 * (ENV_BYTES // 8))()
    if not hasattr(libc, "fegetenv"):
        libc = ctypes.CDLL("libm.so.6")
    libc.fegetenv(before)
    during = type(before)(*before)
    at, bits = place
    register = ctypes.c_uint32.from_buffer(during, at)
    register.value |= bits
    libc.fesetenv(during)
    try:
        yield True
    finally:
        libc.fesetenv(before)
