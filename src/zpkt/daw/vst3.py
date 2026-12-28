"""A VST3 host in ctypes: load a .vst3 bundle, give its processor the state a Live set holds, run audio and notes.

    fx = vst3.Vst3("/Library/Audio/Plug-Ins/VST3/Serum2.vst3", rate=44100, block=512)
    fx.set_state(processor_state_from_the_als)
    out = fx.process(None, frames=88200, notes=[(0, 45, 100.0, True), (22050, 45, 0.0, False)], tempo=153.0)

Only the processor half of a plug-in is used (its sound); the controller half (its window and parameter names) is
never made. Every block carries a ProcessContext: tempo, the beat position, 4/4, playing, so tempo-synced settings
run on the song's grid, which pedalboard's VST3 hosting cannot do. No SDK is used: the interfaces below are the
binary layout every VST3 plug-in exports (vtables of C functions), written from its public description.
One instance is used by one thread, the process's main thread.
"""

from __future__ import annotations

import ctypes
import platform
import sys
import time
from bisect import bisect_left
from collections.abc import Sequence
from ctypes import (
    CFUNCTYPE,
    POINTER,
    Structure,
    Union,
    c_char,
    c_char_p,
    c_double,
    c_float,
    c_int16,
    c_int32,
    c_int64,
    c_uint8,
    c_uint16,
    c_uint32,
    c_uint64,
    c_void_p,
)
from pathlib import Path

import numpy as np

from zpkt.daw import fpu
from zpkt.daw.vst2 import _corefoundation, _library, blocks

OK, NO_INTERFACE = 0, -1
AUDIO, EVENT, INPUT, OUTPUT = 0, 1, 0, 1
STEREO = 3
REALTIME, OFFLINE = 0, 2
SAMPLE32 = 0
PLAYING, TEMPO_VALID, MUSIC_VALID, BAR_VALID, SIG_VALID = 1 << 1, 1 << 10, 1 << 9, 1 << 11, 1 << 13
CONT_VALID = 1 << 17
NOTE_ON, NOTE_OFF = 0, 1


def _iid(text: str) -> bytes:
    return bytes.fromhex(text.replace("-", ""))


IID_UNKNOWN = _iid("00000000-0000-0000-C000-000000000046")
IID_COMPONENT = _iid("E831FF31-F2D5-4301-928E-BBEE25697802")
IID_PROCESSOR = _iid("42043F99-B7DA-453C-A569-E79D9AAEC33D")
IID_STREAM = _iid("C3BF6EA2-3099-4752-9B6B-F9901EE33E9B")
IID_EVENTS = _iid("3A2C4214-3463-49FE-B2C4-F397B9695A44")
IID_HOST = _iid("58E595CC-DB2D-4969-8B6A-AF8C36A664E5")
IID_CONTROLLER = _iid("DCD7BBE3-7742-448D-A874-AACC979C759E")
IID_CHANGES = _iid("A4779663-0BB6-4A56-B443-84A8466FEB9D")
IID_QUEUE = _iid("01263A18-ED07-4F6F-98C9-D3564686F9BA")
AUDIO_CLASS = b"Audio Module Class"


class ClassInfo(Structure):
    _fields_ = [("cid", c_char * 16), ("cardinality", c_int32), ("category", c_char * 32), ("name", c_char * 64)]


class BusInfo(Structure):
    _fields_ = [
        ("mediaType", c_int32),
        ("direction", c_int32),
        ("channelCount", c_int32),
        ("name", c_uint16 * 128),
        ("busType", c_int32),
        ("flags", c_uint32),
    ]


class ProcessSetup(Structure):
    _fields_ = [("processMode", c_int32), ("sampleSize", c_int32), ("maxBlock", c_int32), ("sampleRate", c_double)]


class BusBuffers(Structure):
    _fields_ = [("numChannels", c_int32), ("silenceFlags", c_uint64), ("channels", POINTER(POINTER(c_float)))]


class ProcessContext(Structure):
    _fields_ = [
        ("state", c_uint32),
        ("sampleRate", c_double),
        ("projectTimeSamples", c_int64),
        ("systemTime", c_int64),
        ("continousTimeSamples", c_int64),
        ("projectTimeMusic", c_double),
        ("barPositionMusic", c_double),
        ("cycleStartMusic", c_double),
        ("cycleEndMusic", c_double),
        ("tempo", c_double),
        ("timeSigNumerator", c_int32),
        ("timeSigDenominator", c_int32),
        ("chordKey", c_uint8),
        ("chordRoot", c_uint8),
        ("chordMask", c_int16),
        ("smpteOffsetSubframes", c_int32),
        ("framesPerSecond", c_uint32),
        ("frameFlags", c_uint32),
        ("samplesToNextClock", c_int32),
    ]


class ProcessData(Structure):
    _fields_ = [
        ("processMode", c_int32),
        ("sampleSize", c_int32),
        ("numSamples", c_int32),
        ("numInputs", c_int32),
        ("numOutputs", c_int32),
        ("inputs", POINTER(BusBuffers)),
        ("outputs", POINTER(BusBuffers)),
        ("inputParameterChanges", c_void_p),
        ("outputParameterChanges", c_void_p),
        ("inputEvents", c_void_p),
        ("outputEvents", c_void_p),
        ("context", POINTER(ProcessContext)),
    ]


class NoteOn(Structure):
    _fields_ = [
        ("channel", c_int16),
        ("pitch", c_int16),
        ("tuning", c_float),
        ("velocity", c_float),
        ("length", c_int32),
        ("noteId", c_int32),
    ]


class NoteOff(Structure):
    _fields_ = [
        ("channel", c_int16),
        ("pitch", c_int16),
        ("velocity", c_float),
        ("noteId", c_int32),
        ("tuning", c_float),
    ]


class EventBody(Union):
    _fields_ = [("on", NoteOn), ("off", NoteOff), ("pad", c_void_p * 3)]


class Event(Structure):
    _fields_ = [
        ("busIndex", c_int32),
        ("sampleOffset", c_int32),
        ("ppqPosition", c_double),
        ("flags", c_uint16),
        ("type", c_uint16),
        ("body", EventBody),
    ]


class Vst3Error(RuntimeError):
    """The bundle could not be loaded, or it did what a host cannot go on from."""


def _method(obj: int, index: int, restype: object, *argtypes: object):  # type: ignore[no-untyped-def]
    """The plug-in object's method at `index` of its vtable, ready to call with the object first."""
    vtable = ctypes.cast(obj, POINTER(c_void_p))[0]
    address = ctypes.cast(vtable, POINTER(c_void_p))[index]
    fn = CFUNCTYPE(restype, c_void_p, *argtypes)(address)  # type: ignore[arg-type]
    return lambda *args: fn(obj, *args)


class HostObject:
    """A COM-style object the host hands to the plug-in: a vtable of our functions that answers for `iids`."""

    def __init__(self, iids: Sequence[bytes], methods: Sequence[object]) -> None:
        self.iids = (IID_UNKNOWN, *iids)
        query = CFUNCTYPE(c_int32, c_void_p, c_void_p, POINTER(c_void_p))(self._query)
        count = CFUNCTYPE(c_uint32, c_void_p)(lambda _this: 1)
        self._keep = [query, count, *methods]
        table = (c_void_p * (3 + len(methods)))(
            ctypes.cast(query, c_void_p), ctypes.cast(count, c_void_p), ctypes.cast(count, c_void_p),
            *[ctypes.cast(m, c_void_p) for m in methods],  # type: ignore[arg-type]
        )  # fmt: skip
        self._table = table
        self._object = (c_void_p * 1)(ctypes.addressof(table))
        self.ptr = ctypes.addressof(self._object)

    def _query(self, this: int, iid: int, out: object) -> int:
        if iid and ctypes.string_at(iid, 16) in self.iids:
            out[0] = this  # type: ignore[index]
            return OK
        if out:
            out[0] = None  # type: ignore[index]
        return NO_INTERFACE


class Stream(HostObject):
    """A stream over bytes in memory: how a plug-in reads the state it is given and writes the state it has."""

    def __init__(self, data: bytes = b"") -> None:
        self.data = bytearray(data)
        self.at = 0
        super().__init__(
            [IID_STREAM],
            [
                CFUNCTYPE(c_int32, c_void_p, c_void_p, c_int32, POINTER(c_int32))(self._read),
                CFUNCTYPE(c_int32, c_void_p, c_void_p, c_int32, POINTER(c_int32))(self._write),
                CFUNCTYPE(c_int32, c_void_p, c_int64, c_int32, POINTER(c_int64))(self._seek),
                CFUNCTYPE(c_int32, c_void_p, POINTER(c_int64))(self._tell),
            ],
        )

    def _read(self, _this: int, buffer: int, count: int, done: object) -> int:
        chunk = bytes(self.data[self.at : self.at + max(0, count)])
        if chunk:
            ctypes.memmove(buffer, chunk, len(chunk))
        self.at += len(chunk)
        if done:
            done[0] = len(chunk)  # type: ignore[index]
        return OK

    def _write(self, _this: int, buffer: int, count: int, done: object) -> int:
        chunk = ctypes.string_at(buffer, count) if count > 0 else b""
        self.data[self.at : self.at + len(chunk)] = chunk
        self.at += len(chunk)
        if done:
            done[0] = len(chunk)  # type: ignore[index]
        return OK

    def _seek(self, _this: int, pos: int, mode: int, result: object) -> int:
        self.at = max(
            0, min(len(self.data), pos if mode == 0 else self.at + pos if mode == 1 else len(self.data) + pos)
        )
        if result:
            result[0] = self.at  # type: ignore[index]
        return OK

    def _tell(self, _this: int, pos: object) -> int:
        if pos:
            pos[0] = self.at  # type: ignore[index]
        return OK


class Events(HostObject):
    """The notes of one block."""

    def __init__(self) -> None:
        self.events: list[Event] = []
        super().__init__(
            [IID_EVENTS],
            [
                CFUNCTYPE(c_int32, c_void_p)(lambda _this: len(self.events)),
                CFUNCTYPE(c_int32, c_void_p, c_int32, POINTER(Event))(self._get),
                CFUNCTYPE(c_int32, c_void_p, POINTER(Event))(lambda _this, _event: OK),
            ],
        )

    def _get(self, _this: int, index: int, out: object) -> int:
        if 0 <= index < len(self.events):
            ctypes.memmove(out, ctypes.byref(self.events[index]), ctypes.sizeof(Event))  # type: ignore[arg-type]
            return OK
        return 1


class Queue(HostObject):
    """One parameter's new values in a block: (frame within the block, value from 0 to 1)."""

    def __init__(self) -> None:
        self.param = 0
        self.points: list[tuple[int, float]] = []
        super().__init__(
            [IID_QUEUE],
            [
                CFUNCTYPE(c_uint32, c_void_p)(lambda _this: self.param),
                CFUNCTYPE(c_int32, c_void_p)(lambda _this: len(self.points)),
                CFUNCTYPE(c_int32, c_void_p, c_int32, POINTER(c_int32), POINTER(c_double))(self._point),
                CFUNCTYPE(c_int32, c_void_p, c_int32, c_double, POINTER(c_int32))(lambda _this, _at, _value, _index: 1),
            ],
        )

    def _point(self, _this: int, index: int, offset: object, value: object) -> int:
        if not 0 <= index < len(self.points):
            return 1
        offset[0], value[0] = self.points[index]  # type: ignore[index]
        return OK


class Changes(HostObject):
    """The parameters that change in one block, a queue each. The queues are kept and filled again block by block."""

    def __init__(self) -> None:
        self.queues: list[Queue] = []
        self.used = 0
        super().__init__(
            [IID_CHANGES],
            [
                CFUNCTYPE(c_int32, c_void_p)(lambda _this: self.used),
                CFUNCTYPE(c_void_p, c_void_p, c_int32)(self._queue),
                CFUNCTYPE(c_void_p, c_void_p, POINTER(c_uint32), POINTER(c_int32))(lambda _this, _id, _index: None),
            ],
        )

    def _queue(self, _this: int, index: int) -> int | None:
        return self.queues[index].ptr if 0 <= index < self.used else None

    def load(self, points: dict[int, list[tuple[int, float]]]) -> None:
        while len(self.queues) < len(points):
            self.queues.append(Queue())
        self.used = len(points)
        for queue, (param, values) in zip(self.queues, points.items(), strict=False):
            queue.param, queue.points = param, values


class Host(HostObject):
    """What the plug-in is told about its host: a name, and that it makes no objects for it."""

    def __init__(self) -> None:
        super().__init__(
            [IID_HOST],
            [
                CFUNCTYPE(c_int32, c_void_p, POINTER(c_uint16))(self._name),
                CFUNCTYPE(c_int32, c_void_p, c_void_p, c_void_p, POINTER(c_void_p))(self._create),
            ],
        )

    def _name(self, _this: int, out: object) -> int:
        for i, ch in enumerate("zpkt\0"):
            out[i] = ord(ch)  # type: ignore[index]
        return OK

    def _create(self, _this: int, _cid: int, _iid: int, out: object) -> int:
        if out:
            out[0] = None  # type: ignore[index]
        return NO_INTERFACE


def _linux_factory(bundle: Path) -> int:
    """The factory of a bundle's shared library (Contents/<machine>-linux/<name>.so), on Linux."""
    library = _library(bundle / "Contents" / f"{platform.machine()}-linux" / f"{bundle.stem}.so")
    if hasattr(library, "ModuleEntry"):
        library.ModuleEntry.argtypes, library.ModuleEntry.restype = [c_void_p], ctypes.c_bool
        if not library.ModuleEntry(library._handle):
            raise Vst3Error(f"{bundle} refused to start (ModuleEntry)")
    if not hasattr(library, "GetPluginFactory"):
        raise Vst3Error(f"{bundle} has no VST3 factory")
    library.GetPluginFactory.restype = c_void_p
    factory = library.GetPluginFactory()
    if not factory:
        raise Vst3Error(f"{bundle} gave no VST3 factory")
    return int(factory)


def _factory(bundle: Path) -> int:
    if sys.platform != "darwin":
        return _linux_factory(bundle)
    cf = _corefoundation()
    raw = str(bundle).encode()
    url = cf.CFURLCreateFromFileSystemRepresentation(None, raw, len(raw), True)
    ref = cf.CFBundleCreate(None, url) if url else None
    if not ref or not cf.CFBundleLoadExecutable(ref):
        raise Vst3Error(f"{bundle} did not load (missing, or not built for this processor)")

    def symbol(name: bytes) -> int:
        return int(cf.CFBundleGetFunctionPointerForName(ref, cf.CFStringCreateWithCString(None, name, 0x08000100)) or 0)

    entry = symbol(b"bundleEntry")
    if entry and not CFUNCTYPE(ctypes.c_bool, c_void_p)(entry)(ref):
        raise Vst3Error(f"{bundle} refused to start (bundleEntry)")
    get = symbol(b"GetPluginFactory")
    if not get:
        raise Vst3Error(f"{bundle} has no VST3 factory")
    factory = CFUNCTYPE(c_void_p)(get)()
    if not factory:
        raise Vst3Error(f"{bundle} gave no VST3 factory")
    return int(factory)


def classes(bundle: str | Path) -> list[tuple[str, bytes]]:
    """The audio plug-ins in a bundle: (name, class id)."""
    factory = _factory(Path(bundle))
    count = _method(factory, 4, c_int32)()
    out = []
    for i in range(count):
        info = ClassInfo()
        got = _method(factory, 5, c_int32, c_int32, POINTER(ClassInfo))(i, ctypes.byref(info))
        if got == OK and info.category == AUDIO_CLASS:
            out.append((info.name.decode("utf-8", "replace"), ctypes.string_at(ctypes.addressof(info), 16)))
    return out


class Vst3:
    """One VST3 plug-in's processor, set up for stereo at a rate and block size and switched on."""

    def __init__(
        self,
        bundle: str | Path,
        rate: int = 44100,
        block: int = 512,
        *,
        name: str | None = None,
        cid: bytes | None = None,
        offline: bool = True,
    ) -> None:
        self.path = Path(bundle)
        self.rate, self.block = int(rate), int(block)
        self.mode = OFFLINE if offline else REALTIME
        factory = _factory(self.path)
        found = classes(self.path)
        if not found:
            raise Vst3Error(f"{self.path} holds no audio plug-in")
        pick = next((c for c in found if cid and c[1] == cid), None) or next(
            (c for c in found if name and c[0] == name), found[0]
        )
        self.name, self.cid = pick
        self._factory = factory
        self.controller = 0  # the plug-in's other half, made only when a value has to be put on its scale
        self._own_controller = False
        self.host = Host()
        made = c_void_p()
        create = _method(factory, 6, c_int32, c_char_p, c_char_p, POINTER(c_void_p))
        if create(self.cid, IID_COMPONENT, ctypes.byref(made)) != OK or not made.value:
            raise Vst3Error(f"{self.name}: the plug-in made no component")
        self.component = int(made.value)
        if _method(self.component, 3, c_int32, c_void_p)(self.host.ptr) != OK:
            raise Vst3Error(f"{self.name}: initialize failed")
        asked = c_void_p()
        query = _method(self.component, 0, c_int32, c_char_p, POINTER(c_void_p))
        if query(IID_PROCESSOR, ctypes.byref(asked)) != OK or not asked.value:
            raise Vst3Error(f"{self.name}: the component is not an audio processor")
        self.processor = int(asked.value)
        self._bus_count = _method(self.component, 7, c_int32, c_int32, c_int32)
        self._bus_info = _method(self.component, 8, c_int32, c_int32, c_int32, c_int32, POINTER(BusInfo))
        self._activate = _method(self.component, 10, c_int32, c_int32, c_int32, c_int32, c_uint8)
        self._set_active = _method(self.component, 11, c_int32, c_uint8)
        self._set_processing = _method(self.processor, 8, c_int32, c_uint8)
        self._process = _method(self.processor, 9, c_int32, POINTER(ProcessData))
        self.in_buses = self._channels(INPUT)
        self.out_buses = self._channels(OUTPUT)
        self.is_instrument = not self.in_buses and self._bus_count(EVENT, INPUT) > 0
        ins = (c_uint64 * max(1, len(self.in_buses)))(*[STEREO if n >= 2 else 1 for n in self.in_buses])
        outs = (c_uint64 * max(1, len(self.out_buses)))(*[STEREO if n >= 2 else 1 for n in self.out_buses])
        _method(self.processor, 3, c_int32, POINTER(c_uint64), c_int32, POINTER(c_uint64), c_int32)(
            ins, len(self.in_buses), outs, len(self.out_buses)
        )
        self.in_buses, self.out_buses = self._channels(INPUT), self._channels(OUTPUT)
        setup = ProcessSetup(self.mode, SAMPLE32, self.block, float(rate))
        if _method(self.processor, 7, c_int32, POINTER(ProcessSetup))(ctypes.byref(setup)) != OK:
            raise Vst3Error(f"{self.name}: refused {rate} Hz in blocks of {self.block}")
        for direction, buses in ((INPUT, self.in_buses), (OUTPUT, self.out_buses)):
            for i in range(len(buses)):
                self._activate(AUDIO, direction, i, 1 if i == 0 else 0)
        for i in range(self._bus_count(EVENT, INPUT)):
            self._activate(EVENT, INPUT, i, 1)
        self._buffers()
        self.events = Events()
        self.changes = Changes()
        self.context = ProcessContext(sampleRate=float(rate), tempo=120.0, timeSigNumerator=4, timeSigDenominator=4)
        self._on = False
        self.resume()

    def _channels(self, direction: int) -> list[int]:
        out = []
        for i in range(self._bus_count(AUDIO, direction)):
            info = BusInfo()
            self._bus_info(AUDIO, direction, i, ctypes.byref(info))
            out.append(int(info.channelCount))
        return out

    def _buffers(self) -> None:
        floats = POINTER(c_float)

        def make(buses: list[int]):  # type: ignore[no-untyped-def]
            arrays = [np.zeros((max(n, 1), self.block), dtype=np.float32) for n in buses]
            pointers = [
                (floats * max(n, 1))(*[row.ctypes.data_as(floats) for row in a])
                for n, a in zip(buses, arrays, strict=True)
            ]
            structs = (BusBuffers * max(1, len(buses)))()
            for i, (n, p) in enumerate(zip(buses, pointers, strict=True)):
                structs[i].numChannels = n
                structs[i].channels = ctypes.cast(p, POINTER(POINTER(c_float)))
            return arrays, pointers, structs

        self._in, self._in_ptrs, self._in_structs = make(self.in_buses)
        self._out, self._out_ptrs, self._out_structs = make(self.out_buses)

    # ---- state -------------------------------------------------------------------------------------------------------

    def set_state(self, state: bytes) -> None:
        """Give the processor the state a set saved for it (Live's ProcessorState)."""
        was = self._on
        self.suspend()
        stream = Stream(state)
        if _method(self.component, 12, c_int32, c_void_p)(stream.ptr) != OK:
            raise Vst3Error(f"{self.name}: refused its saved state")
        if was:
            self.resume()

    def state(self) -> bytes:
        stream = Stream()
        _method(self.component, 13, c_int32, c_void_p)(stream.ptr)
        return bytes(stream.data)

    @property
    def latency(self) -> int:
        return int(_method(self.processor, 6, c_uint32)())

    def normalized(self, param: int, plain: float) -> float:
        """A parameter's value on the plug-in's own scale (what a set keeps: seconds, a ratio, -1 to 1) as the
        0 to 1 a processor is told. Only the plug-in's controller knows the scale (a logarithm, often), so this
        makes the controller, once: the component itself where it is both halves, else the class it names."""
        if not self.controller:
            asked = c_void_p()
            query = _method(self.component, 0, c_int32, c_char_p, POINTER(c_void_p))
            if query(IID_CONTROLLER, ctypes.byref(asked)) == OK and asked.value:
                self.controller = int(asked.value)
            else:
                cid = ctypes.create_string_buffer(16)
                made = c_void_p()
                create = _method(self._factory, 6, c_int32, c_char_p, c_char_p, POINTER(c_void_p))
                if (
                    _method(self.component, 5, c_int32, c_char_p)(cid) != OK
                    or create(cid.raw, IID_CONTROLLER, ctypes.byref(made)) != OK
                    or not made.value
                ):
                    raise Vst3Error(f"{self.name}: no controller to put a parameter's value on its scale")
                self.controller = int(made.value)
                self._own_controller = True
                _method(self.controller, 3, c_int32, c_void_p)(self.host.ptr)
        to_normalized = _method(self.controller, 13, c_double, c_uint32, c_double)
        return float(to_normalized(param, float(plain)))

    def idle(self, seconds: float = 0.5) -> None:
        """Let the plug-in's main-thread work run (see zpkt.daw.vst2.Vst2.idle)."""
        if sys.platform != "darwin":
            time.sleep(seconds)
            return
        cf = _corefoundation()
        cf.CFRunLoopRunInMode.restype = c_int32
        cf.CFRunLoopRunInMode.argtypes = [c_void_p, c_double, ctypes.c_bool]
        mode = c_void_p.in_dll(cf, "kCFRunLoopDefaultMode")
        for _ in range(max(1, round(seconds / 0.05))):
            cf.CFRunLoopRunInMode(mode, 0.05, False)

    # ---- sound -------------------------------------------------------------------------------------------------------

    def resume(self) -> None:
        if not self._on:
            self._set_active(1)
            self._set_processing(1)
            self._on = True

    def suspend(self) -> None:
        if self._on:
            self._set_processing(0)
            self._set_active(0)
            self._on = False

    def reset(self) -> None:
        self.suspend()
        self.resume()

    @fpu.flushing()
    def process(
        self,
        audio: np.ndarray | None = None,
        *,
        frames: int | None = None,
        notes: Sequence[tuple[int, int, float, bool]] = (),
        tempo: float = 120.0,
        start_beat: float = 0.0,
        playing: bool = True,
        changes: Sequence[tuple[int, int, float]] = (),
        first: int = 0,
        first_frame: int = 0,
        span: tuple[int, int] | None = None,
        out: np.ndarray | None = None,
    ) -> np.ndarray:
        """Run `audio` (channels, frames) through the plug-in, or `frames` of silence into an instrument.

        `notes` is (frame from the start, pitch, velocity 0 to 127, on or off), in order. `start_beat` is the song
        position of the first frame in quarter notes. `changes` is (frame from the start, the parameter's id, its
        new value from 0 to 1), in order: the plug-in is told each in the block that holds its frame. `first` makes
        the first block that short, and `span` runs only those frames into `out` (see zpkt.daw.vst2). The answer is the first output bus, stereo.
        """
        if audio is None:
            if frames is None:
                raise ValueError("give audio, or frames for an instrument")
            audio = np.zeros((2, frames), dtype=np.float32)
        audio = np.atleast_2d(np.asarray(audio, dtype=np.float32))
        total = audio.shape[1]
        begin, end = span or (0, total)
        out = np.zeros((2, total), dtype=np.float32) if out is None else out
        ctx = self.context
        ctx.tempo = float(tempo)
        ctx.state = TEMPO_VALID | MUSIC_VALID | BAR_VALID | SIG_VALID | CONT_VALID | (PLAYING if playing else 0)
        per_frame = tempo / 60.0 / self.rate
        queue = sorted(notes, key=lambda n: (n[0], n[3]))
        at = bisect_left(queue, begin, key=lambda n: n[0])
        moved = sorted(changes, key=lambda c: c[0])
        move_at = bisect_left(moved, begin, key=lambda c: c[0])
        data = ProcessData(
            processMode=self.mode,
            sampleSize=SAMPLE32,
            numInputs=len(self.in_buses),
            numOutputs=len(self.out_buses),
            inputs=self._in_structs if self.in_buses else None,
            outputs=self._out_structs if self.out_buses else None,
            inputEvents=self.events.ptr,
            context=ctypes.pointer(ctx),
        )
        main_in = self._in[0] if self.in_buses else None
        main_out = self._out[0]
        for ahead, n in blocks(end - begin, self.block, first):
            start = begin + ahead
            if main_in is not None:
                main_in[:, :] = 0.0
                for ch in range(min(main_in.shape[0], 2)):
                    main_in[ch, :n] = audio[min(ch, audio.shape[0] - 1), start : start + n]
            ctx.projectTimeSamples = first_frame + start
            ctx.continousTimeSamples = first_frame + start
            ctx.projectTimeMusic = start_beat + start * per_frame
            ctx.barPositionMusic = 4.0 * (ctx.projectTimeMusic // 4.0)
            self.events.events = []
            while at < len(queue) and queue[at][0] < start + n:
                frame, pitch, velocity, on = queue[at]
                event = Event(
                    busIndex=0, sampleOffset=max(0, frame - start), ppqPosition=start_beat + frame * per_frame
                )
                if on:
                    event.type = NOTE_ON
                    event.body.on = NoteOn(
                        channel=0, pitch=pitch, tuning=0.0, velocity=velocity / 127.0, length=0, noteId=-1
                    )
                else:
                    event.type = NOTE_OFF
                    event.body.off = NoteOff(channel=0, pitch=pitch, velocity=velocity / 127.0, noteId=-1, tuning=0.0)
                self.events.events.append(event)
                at += 1
            points: dict[int, list[tuple[int, float]]] = {}
            while move_at < len(moved) and moved[move_at][0] < start + n:
                frame, param, value = moved[move_at]
                points.setdefault(param, []).append((max(0, frame - start), float(value)))
                move_at += 1
            self.changes.load(points)
            data.inputParameterChanges = self.changes.ptr if points else None
            data.numSamples = n
            if self._process(ctypes.byref(data)) != OK:
                raise Vst3Error(f"{self.name}: process failed at frame {start}")
            for ch in range(2):
                out[ch, start : start + n] = main_out[min(ch, main_out.shape[0] - 1), :n]
        return out

    def close(self) -> None:
        if getattr(self, "component", 0):
            self.suspend()
            if self.controller:
                if self._own_controller:
                    _method(self.controller, 4, c_int32)()  # terminate
                _method(self.controller, 2, c_uint32)()
                self.controller = 0
            _method(self.component, 4, c_int32)()  # terminate
            _method(self.processor, 2, c_uint32)()
            _method(self.component, 2, c_uint32)()
            self.component = 0

    def __enter__(self) -> Vst3:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
