"""A VST2 host in ctypes: load a .vst bundle, give it the state a Live set holds, and run audio and MIDI through it.

    fx = vst2.Vst2("/Library/Audio/Plug-Ins/VST/Dist COLDFIRE.vst", rate=48000, block=512)
    fx.set_chunk(buffer_from_the_als)
    out = fx.process(audio, tempo=160.0, start_beat=64.0)        # audio: float32 (channels, frames)

No SDK is used: the structures below are the binary interface every VST2 plug-in exports, written out from its
public description. The host answers the plug-in's questions about time (tempo, the beat position of each block,
4/4, playing), so tempo-synced plug-ins run on the song's grid. One instance is used by one thread.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
import time
from bisect import bisect_left
from collections.abc import Sequence
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    c_char,
    c_char_p,
    c_double,
    c_float,
    c_int32,
    c_ssize_t,
    c_ubyte,
    c_void_p,
)
from itertools import pairwise
from pathlib import Path

import numpy as np

from zpkt.daw import fpu

MAGIC = 0x56737450  # 'VstP'

# plug-in opcodes
OPEN, CLOSE, SET_PROGRAM, GET_PROGRAM = 0, 1, 2, 3
GET_PARAM_LABEL, GET_PARAM_DISPLAY, GET_PARAM_NAME = 6, 7, 8
SET_RATE, SET_BLOCK, MAINS = 10, 11, 12
GET_CHUNK, SET_CHUNK, PROCESS_EVENTS = 23, 24, 25
GET_EFFECT_NAME, GET_VENDOR, GET_PRODUCT = 45, 47, 48
GET_TAIL = 52
GET_VST_VERSION = 58
START_PROCESS, STOP_PROCESS = 71, 72
SET_TOTAL_SAMPLES_OFFLINE = 73
SET_PRECISION = 77

# host opcodes
HM_AUTOMATE, HM_VERSION, HM_CURRENT_ID, HM_IDLE = 0, 1, 2, 3
HM_GET_TIME, HM_PROCESS_EVENTS, HM_IO_CHANGED = 7, 8, 13
HM_GET_RATE, HM_GET_BLOCK, HM_INPUT_LATENCY, HM_OUTPUT_LATENCY = 16, 17, 18, 19
HM_PROCESS_LEVEL, HM_AUTOMATION_STATE = 23, 24
HM_VENDOR, HM_PRODUCT, HM_VENDOR_VERSION, HM_CAN_DO, HM_LANGUAGE = 32, 33, 34, 37, 38
HM_UPDATE_DISPLAY, HM_BEGIN_EDIT, HM_END_EDIT = 42, 43, 44

FLAG_CHUNKS, FLAG_SYNTH, FLAG_REPLACING = 1 << 5, 1 << 8, 1 << 4
TIME_PLAYING, TIME_PPQ, TIME_TEMPO, TIME_BARS, TIME_SIG = 1 << 1, 1 << 9, 1 << 10, 1 << 11, 1 << 13
LEVEL_REALTIME, LEVEL_OFFLINE = 2, 4
HOST_CAN = {
    b"sendVstEvents", b"sendVstMidiEvent", b"sendVstTimeInfo", b"receiveVstEvents", b"receiveVstMidiEvent",
    b"supplyIdle", b"startStopProcess",
}  # fmt: skip


class AEffect(Structure):
    pass


DISPATCH = CFUNCTYPE(c_ssize_t, POINTER(AEffect), c_int32, c_int32, c_ssize_t, c_void_p, c_float)
PROCESS = CFUNCTYPE(None, POINTER(AEffect), POINTER(POINTER(c_float)), POINTER(POINTER(c_float)), c_int32)
SET_PARAM = CFUNCTYPE(None, POINTER(AEffect), c_int32, c_float)
GET_PARAM = CFUNCTYPE(c_float, POINTER(AEffect), c_int32)
HOST = CFUNCTYPE(c_ssize_t, c_void_p, c_int32, c_int32, c_ssize_t, c_void_p, c_float)

AEffect._fields_ = [
    ("magic", c_int32),
    ("dispatcher", DISPATCH),
    ("process", c_void_p),
    ("setParameter", SET_PARAM),
    ("getParameter", GET_PARAM),
    ("numPrograms", c_int32),
    ("numParams", c_int32),
    ("numInputs", c_int32),
    ("numOutputs", c_int32),
    ("flags", c_int32),
    ("resvd1", c_ssize_t),
    ("resvd2", c_ssize_t),
    ("initialDelay", c_int32),
    ("realQualities", c_int32),
    ("offQualities", c_int32),
    ("ioRatio", c_float),
    ("object", c_void_p),
    ("user", c_void_p),
    ("uniqueID", c_int32),
    ("version", c_int32),
    ("processReplacing", PROCESS),
    ("processDoubleReplacing", c_void_p),
    ("future", c_char * 56),
]


class TimeInfo(Structure):
    _fields_ = [
        ("samplePos", c_double),
        ("sampleRate", c_double),
        ("nanoSeconds", c_double),
        ("ppqPos", c_double),
        ("tempo", c_double),
        ("barStartPos", c_double),
        ("cycleStartPos", c_double),
        ("cycleEndPos", c_double),
        ("timeSigNumerator", c_int32),
        ("timeSigDenominator", c_int32),
        ("smpteOffset", c_int32),
        ("smpteFrameRate", c_int32),
        ("samplesToNextClock", c_int32),
        ("flags", c_int32),
    ]


class MidiEvent(Structure):
    _fields_ = [
        ("type", c_int32),
        ("byteSize", c_int32),
        ("deltaFrames", c_int32),
        ("flags", c_int32),
        ("noteLength", c_int32),
        ("noteOffset", c_int32),
        ("midiData", c_ubyte * 4),  # not c_char: that ends at a byte of 0, and the lowest note is one
        ("detune", c_char),
        ("noteOffVelocity", c_char),
        ("reserved1", c_char),
        ("reserved2", c_char),
    ]


class Vst2Error(RuntimeError):
    """The bundle could not be loaded, or it is not a VST2 plug-in."""


_cf: ctypes.CDLL | None = None


def _corefoundation() -> ctypes.CDLL:
    global _cf
    if _cf is None:
        cf = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        cf.CFURLCreateFromFileSystemRepresentation.restype = c_void_p
        cf.CFURLCreateFromFileSystemRepresentation.argtypes = [c_void_p, c_char_p, ctypes.c_long, ctypes.c_bool]
        cf.CFBundleCreate.restype = c_void_p
        cf.CFBundleCreate.argtypes = [c_void_p, c_void_p]
        cf.CFBundleLoadExecutable.restype = ctypes.c_bool
        cf.CFBundleLoadExecutable.argtypes = [c_void_p]
        cf.CFStringCreateWithCString.restype = c_void_p
        cf.CFStringCreateWithCString.argtypes = [c_void_p, c_char_p, ctypes.c_uint32]
        cf.CFBundleGetFunctionPointerForName.restype = c_void_p
        cf.CFBundleGetFunctionPointerForName.argtypes = [c_void_p, c_void_p]
        _cf = cf
    return _cf


def _library(file: Path) -> ctypes.CDLL:
    """A plug-in's shared library, on a machine without CoreFoundation (Linux: tests and timings run there)."""
    try:
        return ctypes.CDLL(str(file))
    except OSError as exc:
        raise Vst2Error(f"{file} did not load ({exc})") from exc


def _entry(bundle: Path) -> int:
    """The address of the bundle's VST entry point, loaded as a CFBundle so the plug-in finds its own resources."""
    if sys.platform != "darwin":
        library = _library(bundle)
        for symbol in ("VSTPluginMain", "main"):
            if hasattr(library, symbol):
                return int(ctypes.cast(getattr(library, symbol), c_void_p).value or 0)
        raise Vst2Error(f"{bundle} has no VST2 entry point")
    cf = _corefoundation()
    raw = str(bundle).encode()
    url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), True)
    ref = cf.CFBundleCreate(None, url) if url else None
    if not ref or not cf.CFBundleLoadExecutable(ref):
        raise Vst2Error(f"{bundle} did not load (missing, or not built for this processor)")
    for name in (b"VSTPluginMain", b"main_macho", b"main"):
        address = cf.CFBundleGetFunctionPointerForName(ref, cf.CFStringCreateWithCString(None, name, 0x08000100))
        if address:
            return int(address)
    raise Vst2Error(f"{bundle} has no VST2 entry point")


def blocks(total: int, block: int, first: int = 0) -> list[tuple[int, int]]:
    """The blocks a run of `total` frames is cut into, as (start, length): `first` frames, then whole blocks."""
    edges = [0, *range(first if 0 < first < block else block, total, block), total]
    return [(a, b - a) for a, b in pairwise(edges) if b > a]


class Vst2:
    """One loaded VST2 plug-in, opened at a sample rate and block size and switched on."""

    def __init__(self, bundle: str | Path, rate: int = 48000, block: int = 512, offline: bool = True) -> None:
        self.path = Path(bundle)
        self.rate, self.block, self.offline = int(rate), int(block), offline
        self.time = TimeInfo(sampleRate=float(rate), tempo=120.0, timeSigNumerator=4, timeSigDenominator=4)
        self.time.flags = TIME_PPQ | TIME_TEMPO | TIME_BARS | TIME_SIG
        self._host = HOST(self._answer)  # kept: the plug-in calls it for as long as it lives
        self._strings: list[ctypes.Array[c_char]] = []
        main = CFUNCTYPE(POINTER(AEffect), HOST)(_entry(self.path))
        effect = main(self._host)
        if not effect or effect.contents.magic != MAGIC:
            raise Vst2Error(f"{self.path} is not a VST2 plug-in")
        self.fx = effect
        e = effect.contents
        self.inputs, self.outputs, self.params = int(e.numInputs), int(e.numOutputs), int(e.numParams)
        self.is_synth = bool(e.flags & FLAG_SYNTH)
        self.has_chunks = bool(e.flags & FLAG_CHUNKS)
        self.unique_id = int(e.uniqueID)
        self._call(OPEN)
        self._call(SET_RATE, opt=float(rate))
        self._call(SET_BLOCK, value=self.block)
        self._call(SET_PRECISION, value=0)
        self._in = np.zeros((max(self.inputs, 1), self.block), dtype=np.float32)
        self._out = np.zeros((max(self.outputs, 1), self.block), dtype=np.float32)
        floats = POINTER(c_float)
        self._in_ptrs = (floats * max(self.inputs, 1))(*[row.ctypes.data_as(floats) for row in self._in])
        self._out_ptrs = (floats * max(self.outputs, 1))(*[row.ctypes.data_as(floats) for row in self._out])
        self._on = False
        self.resume()

    # ---- the plug-in's questions -------------------------------------------------------------------------------------

    def _answer(self, _fx: int | None, op: int, _index: int, _value: int, ptr: int | None, _opt: float) -> int:
        if op == HM_VERSION:
            return 2400
        if op == HM_GET_TIME:
            return ctypes.addressof(self.time)
        if op == HM_GET_RATE:
            return self.rate
        if op == HM_GET_BLOCK:
            return self.block
        if op == HM_PROCESS_LEVEL:
            return LEVEL_OFFLINE if self.offline else LEVEL_REALTIME
        if op == HM_CAN_DO and ptr:
            return 1 if ctypes.string_at(ptr) in HOST_CAN else 0
        if op in (HM_VENDOR, HM_PRODUCT) and ptr:
            ctypes.memmove(ptr, b"zpkt\x00", 5)
            return 1
        if op == HM_VENDOR_VERSION:
            return 1000
        if op == HM_LANGUAGE:
            return 1
        if op in (HM_BEGIN_EDIT, HM_END_EDIT, HM_UPDATE_DISPLAY, HM_IO_CHANGED):
            return 1
        return 0

    def _call(self, op: int, index: int = 0, value: int = 0, ptr: object = None, opt: float = 0.0) -> int:
        return int(self.fx.contents.dispatcher(self.fx, op, index, value, ptr, opt))

    def _text(self, op: int, index: int = 0) -> str:
        buf = ctypes.create_string_buffer(256)
        self._call(op, index=index, ptr=buf)
        return buf.value.decode("utf-8", "replace").strip()

    # ---- what it is --------------------------------------------------------------------------------------------------

    @property
    def name(self) -> str:
        return self._text(GET_EFFECT_NAME) or self._text(GET_PRODUCT) or self.path.stem

    @property
    def latency(self) -> int:
        """The delay in samples the plug-in says it adds, at its present settings."""
        return int(self.fx.contents.initialDelay)

    def param_name(self, index: int) -> str:
        return self._text(GET_PARAM_NAME, index)

    def get(self, index: int) -> float:
        return float(self.fx.contents.getParameter(self.fx, index))

    def set(self, index: int, value: float) -> None:
        self.fx.contents.setParameter(self.fx, index, float(value))

    # ---- state -------------------------------------------------------------------------------------------------------

    def chunk(self, program: bool = False) -> bytes:
        """The plug-in's whole state (a bank chunk, or the present program's), as a set stores it."""
        if not self.has_chunks:
            raise Vst2Error(f"{self.name} keeps its state in its parameters, not a chunk")
        data = c_void_p()
        size = self._call(GET_CHUNK, index=int(program), ptr=ctypes.byref(data))
        return ctypes.string_at(data, size) if size > 0 and data.value else b""

    def set_chunk(self, state: bytes, program: bool = False) -> None:
        if not self.has_chunks:
            raise Vst2Error(f"{self.name} keeps its state in its parameters, not a chunk")
        held = ctypes.create_string_buffer(state, len(state))
        self._call(SET_CHUNK, index=int(program), value=len(state), ptr=held)

    def idle(self, seconds: float = 0.5) -> None:
        """Let the plug-in's own main-thread work run. Some plug-ins take a new state in only on the main run loop
        (Decapitator passes audio through untouched until it has), so call this after `set_chunk` or `set` and
        before `process`, on the process's main thread."""
        if sys.platform != "darwin":
            time.sleep(seconds)  # no main run loop there
            return
        cf = _corefoundation()
        cf.CFRunLoopRunInMode.restype = c_int32
        cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, ctypes.c_bool]
        mode = c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")
        steps = max(1, round(seconds / 0.05))
        for _ in range(steps):
            cf.CFRunLoopRunInMode(mode, 0.05, False)

    def latency_at(self, rate: int) -> int:
        """The delay the plug-in reports when it runs at `rate`; it is left at its own rate afterwards."""
        if rate == self.rate:
            return self.latency
        self.suspend()
        self._call(SET_RATE, opt=float(rate))
        self.resume()
        found = self.latency
        self.suspend()
        self._call(SET_RATE, opt=float(self.rate))
        self.resume()
        return found

    # ---- sound -------------------------------------------------------------------------------------------------------

    def resume(self) -> None:
        if not self._on:
            self._call(MAINS, value=1)
            self._call(START_PROCESS)
            self._on = True

    def suspend(self) -> None:
        if self._on:
            self._call(STOP_PROCESS)
            self._call(MAINS, value=0)
            self._on = False

    def reset(self) -> None:
        """Clear tails and envelopes, as when a transport stops and starts."""
        self.suspend()
        self.resume()

    def _send(self, events: Sequence[tuple[int, bytes]]) -> None:
        """Hand the block's MIDI to the plug-in: (frame within the block, the message's bytes)."""
        count = len(events)

        class Events(Structure):
            _fields_ = [("numEvents", c_int32), ("reserved", c_ssize_t), ("events", POINTER(MidiEvent) * count)]

        held = [
            MidiEvent(type=1, byteSize=ctypes.sizeof(MidiEvent), deltaFrames=frame, midiData=(c_ubyte * 4)(*data[:3]))
            for frame, data in events
        ]
        box = Events(numEvents=count)
        for i, ev in enumerate(held):
            box.events[i] = ctypes.pointer(ev)
        self._call(PROCESS_EVENTS, ptr=ctypes.byref(box))

    @fpu.flushing()
    def process(
        self,
        audio: np.ndarray | None = None,
        *,
        frames: int | None = None,
        midi: Sequence[tuple[int, bytes]] = (),
        tempo: float = 120.0,
        start_beat: float = 0.0,
        sidechain: np.ndarray | None = None,
        playing: bool = True,
        changes: Sequence[tuple[int, int, float]] = (),
        first: int = 0,
        first_frame: int = 0,
        span: tuple[int, int] | None = None,
        out: np.ndarray | None = None,
    ) -> np.ndarray:
        """Run `audio` (channels, frames) through the plug-in, or `frames` of silence into an instrument.

        `midi` is (frame from the start, bytes), in order. `start_beat` is the song position of the first frame,
        in quarter notes: every block is told its own position and the tempo. `changes` is (frame from the start, the
        parameter's number, its new value from 0 to 1), in order: each is set before the block that holds its frame
        (a VST2 parameter has no place inside a block). `first` makes the first block that short, so the blocks
        after it begin where another host's would. `sidechain` feeds inputs 3 and 4 of
        a plug-in that has them. The answer has the plug-in's own number of outputs.
        `first_frame` is the song's sample position of the first frame (a piece of a song that does not start
        at the song's start).
        `span` runs only those frames, into
        the same frames of `out` (stereo): spans that follow each other, each a whole number of blocks but the last,
        are one run, in which every block is told the same as in a run of the whole.
        """
        if audio is None:
            if frames is None:
                raise ValueError("give audio, or frames for an instrument")
            audio = np.zeros((1, frames), dtype=np.float32)
        audio = np.atleast_2d(np.asarray(audio, dtype=np.float32))
        total = audio.shape[1]
        begin, end = span or (0, total)
        out = np.zeros((self.outputs, total), dtype=np.float32) if out is None else out
        t = self.time
        t.tempo = float(tempo)
        t.flags = TIME_PPQ | TIME_TEMPO | TIME_BARS | TIME_SIG | (TIME_PLAYING if playing else 0)
        per_frame = tempo / 60.0 / self.rate
        queue = sorted(midi, key=lambda m: m[0])
        at = bisect_left(queue, begin, key=lambda m: m[0])
        moved = sorted(changes, key=lambda c: c[0])
        move_at = bisect_left(moved, begin, key=lambda c: c[0])
        fx = self.fx.contents
        for ahead, n in blocks(end - begin, self.block, first):
            start = begin + ahead
            self._in[:, :] = 0.0
            for ch in range(min(self.inputs, 2)):
                self._in[ch, :n] = audio[min(ch, audio.shape[0] - 1), start : start + n]
            if sidechain is not None and self.inputs >= 4:
                for ch in range(2):
                    self._in[2 + ch, :n] = sidechain[min(ch, sidechain.shape[0] - 1), start : start + n]
            t.samplePos = float(first_frame + start)
            t.ppqPos = start_beat + start * per_frame
            t.barStartPos = 4.0 * (t.ppqPos // 4.0)
            block_events = []
            while at < len(queue) and queue[at][0] < start + n:
                block_events.append((max(0, queue[at][0] - start), queue[at][1]))
                at += 1
            if block_events:
                self._send(block_events)
            while move_at < len(moved) and moved[move_at][0] < start + n:
                fx.setParameter(self.fx, int(moved[move_at][1]), float(moved[move_at][2]))
                move_at += 1
            fx.processReplacing(self.fx, self._in_ptrs, self._out_ptrs, n)
            for ch in range(out.shape[0]):
                out[ch, start : start + n] = self._out[min(ch, self.outputs - 1), :n]
        return out

    def close(self) -> None:
        if getattr(self, "fx", None):
            self.suspend()
            self._call(CLOSE)
            self.fx = None

    def __enter__(self) -> Vst2:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
