"""Hosted plug-ins: one way to open a project's VST2, VST3 or Audio Unit device with its saved state and run it.

    with host.open_device(device, blobs, rate=44100) as fx:
        out = fx.run(audio, tempo=153.0, start_beat=64.0)

VST2 and VST3 plug-ins run in our own hosts (zpkt.daw.vst2, zpkt.daw.vst3): they are told the tempo and the song
position of every block. Audio Units run in pedalboard, which tells a plug-in nothing about the transport: a
tempo-synced AU setting runs at the plug-in's own default tempo there (`transport` says which a device got). Every `run`
answers audio as long as it was given, with the plug-in's own reported delay taken out, as Live's delay
compensation does. `run_chain` is what a worker process runs: a stage's devices in order, from a file to a file.

Opening is its own step (`open_chain`), so it can be done before the sound to run on is there: a plug-in costs
half a second and more to open and nothing of that depends on its input. A chain's plug-ins are all loaded first,
the main run loop turns once for all of them, and then each is run warm. Chains side by side (a rack's pads, a
substitute's `parallel`) run in a thread each: a plug-in's own work holds no lock of Python's.
"""

from __future__ import annotations

import math
import os
import struct
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import vst2, vst3
from zpkt.daw.model import Device, Move

BLOCK = 512
LIVE_DEVICE_RATE = 48000  # Live compensates a plug-in's delay as reported at its audio device's rate, not the export's
SETTLE_S = 0.5  # main run loop time a plug-in gets to take its state in
# Silence a plug-in is run on, transport stopped, before the render: in Live the audio engine is always running, so a
# plug-in's smoothed settings have arrived by the time an export starts (measured on Dist COLDFIRE). How long is
# not a thing to get right: a plug-in with a motion that runs from when it was loaded (Supermassive) stands
# somewhere else in it at each load of Live's. One fresh take of the VST2 was closest to ours with 2.06 to 2.09 s;
# two fresh takes of the VST3, whose motion there takes 2 s, lay 0.65 s apart in it (ours matches the one to
# -25 dB with 0.25 s or 2.25 s, the other to -14 dB with 0.9 s or 2.9 s). About two seconds it is.
WARM_S = 2.07
LEAD_FRAMES = 4608  # silence Live runs a plug-in on between its reset and an export's first sample (`lead_in`)
VERSION = 3  # raise it when a hosted plug-in's sound changes: what the host rendered before is then left behind
SILENCE_BLOCK = 512  # Live's silence behind a plug-in is decided a block of this many samples at a time
SILENCE_PEAK = 1e-5  # -100 dB: a block that stays under it is quiet (`live_silence`)
PARAM_BLOCK = 512  # Live gives a plug-in a parameter's new value once a block, counted from the render's start
PARAM_STEP = 200  # a parameter that glides is a staircase: a step this many samples after the point, and so on
PARAM_AHEAD = 1536  # the value an envelope starts with reaches the plug-in this long before the first sample
NAME_BYTES = 28  # a program's name in the parameter-style state a set keeps for a VST2 without chunks
_B64 = ".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+"

Event = tuple[int, bytes]  # a MIDI message and its frame, counted from the stage's first
Change = tuple[int, int, float]  # a parameter's new value: the frame, the parameter, the value from 0 to 1
Note = Sequence[float]  # pitch, start beat, length in beats, velocity; beats count from the stage's first frame


class HostError(RuntimeError):
    """A plug-in could not be opened or given its state."""


def _juce_b64(b: bytes) -> str:
    nbits, chars = len(b) * 8, []
    for i in range(0, nbits, 6):
        v = sum(1 << j for j in range(6) if i + j < nbits and b[(i + j) >> 3] & (1 << ((i + j) & 7)))
        chars.append(_B64[v])
    return f"{len(b)}.{''.join(chars)}"


def _stereo(audio: np.ndarray, frames: int) -> np.ndarray:
    audio = np.atleast_2d(np.asarray(audio, dtype=np.float32))
    if audio.shape[0] == 1:
        audio = np.repeat(audio, 2, axis=0)
    audio = audio[:2]
    if audio.shape[1] < frames:
        audio = np.pad(audio, ((0, 0), (0, frames - audio.shape[1])))
    return np.ascontiguousarray(audio[:, :frames])


def seen(audio: np.ndarray, begin: int, end: int) -> np.ndarray:
    """These frames of a sound in stereo, with silence after its end: not a copy where that can be."""
    piece = audio[:, begin:end] if audio.ndim == 2 else audio[None, begin:end]
    if piece.shape == (2, end - begin) and piece.dtype == np.float32:
        return piece
    return _stereo(piece, end - begin)


class Grown:
    """A sound that gets longer. Who was given less of it keeps what it has."""

    def __init__(self) -> None:
        self.sound = np.zeros((2, 0), dtype=np.float32)

    def room(self, frames: int) -> np.ndarray:
        """All of it, with silence up to there at least."""
        held = self.sound.shape[1]
        if held < frames:
            more = np.zeros((2, max(frames, 2 * held)), dtype=np.float32)
            more[:, :held] = self.sound
            self.sound = more
        return self.sound


def _events(notes: Sequence[Note], tempo: float, rate: int) -> list[tuple[int, bytes]]:
    per_beat = 60.0 / tempo * rate
    out = []
    for pitch, start, length, velocity in notes:
        on = int(np.ceil(start * per_beat - 1e-6))  # as a clip's edge: the first whole sample at or after the beat
        off = max(on + 1, int(np.ceil((start + length) * per_beat - 1e-6)))
        out.append((on, 1, bytes([0x90, int(pitch), max(1, min(127, round(velocity)))])))
        out.append((off, 0, bytes([0x80, int(pitch), 64])))
    return [(frame, data) for frame, _order, data in sorted(out)]  # at one frame a note ends before the next starts


def live_silence(out: np.ndarray) -> np.ndarray:
    """A plug-in's output as Live passes it on: where it stays under -100 dB, Live plays nothing.

    Measured (27 December 2026, a lab of block patterns around -100 dB through a VST3 and a VST2 plug-in, Live's own
    devices and no device): Live looks at a plug-in's own output in blocks of 512 samples counted from where the
    render starts, in the plug-in's own time (before its delay is taken out). A block whose peak on either side is
    under 0.00001 is quiet. A quiet block with two quiet blocks before it is replaced by silence; what came before
    the start counts as quiet, so a render that starts quiet starts silent. One loud block and the plug-in is heard
    again at once. Live's own devices and a track without devices do none of this."""
    frames = out.shape[1]
    count = -(-frames // SILENCE_BLOCK)
    padded = np.zeros((out.shape[0], count * SILENCE_BLOCK), dtype=out.dtype)
    padded[:, :frames] = out
    quiet = np.abs(padded).reshape(out.shape[0], count, SILENCE_BLOCK).max(axis=(0, 2)) < SILENCE_PEAK
    before = np.concatenate([[True, True], quiet])
    silent = quiet & before[1:-1] & before[:-2]
    if not silent.any():
        return out
    keep = np.repeat(~silent, SILENCE_BLOCK)[:frames]
    return np.where(keep, out, np.zeros((), dtype=out.dtype))


def lead_in(tempo: float, start_beat: float, rate: int) -> tuple[int, float]:
    """The silence a plug-in runs on before the first sample of a render, as (frames, the beat it starts at).

    Measured (27 December 2026, SSL FlexVerb as a VST2, a reverb whose motion starts when the plug-in is reset):
    four separate loads of Live's export the same samples, and our host makes those samples when the plug-in has
    run on 4608 samples of silence (nine blocks of 512) after its reset: -19.6 dB without them, -32.6 dB with 4096,
    -38.4 dB with 4352 or 4864, exact with 4608, on two tracks. Whether the transport is called playing during
    them makes no difference to it. A plug-in that keeps no motion of its own sounds the same either way."""
    return LEAD_FRAMES, start_beat - LEAD_FRAMES * tempo / 60.0 / rate


# The plug-ins whose parameter envelopes the renderer plays, each with the parameters (a VST2's numbers, a VST3's
# ids) that were found to take a new value at once, on the thread that makes the sound; one of them at least was
# then compared with Live's export (README, "Automation"). Left out: a parameter that only arrives when the
# plug-in's main run loop turns (FlexVerb's Dry:Wet and Output Gain: two exports of Live's differ there too, by
# -2 dB), one that changed nothing in the test, and Decapitator's other knobs (their first 300 ms are not
# understood). A plug-in that is not here keeps its parameter envelopes Live's.
PARAMS: dict[str, tuple[int, ...]] = {
    "ValhallaSupermassive (vst2)": (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13),
    "ValhallaSupermassive (vst3)": (48, 49, 51, 52, 54, 55, 56, 57, 1567, 1568, 1569, 1570),
    "kHs Transient Shaper (vst3)": (0, 1, 2, 3),
    "SSL Native FlexVerb (vst2)": (0, 1, 4, 5, 7, 8, 9, 10, 12, 13, 14, 15, 26, 29, 33, 37, 42),
    "Decapitator (vst2)": (2,),
}


def follows(device: Device, moves: Sequence[Move]) -> bool:
    """Does the renderer play these envelopes on a hosted plug-in's parameters as Live does (`param_steps`)? Each
    has to be a parameter of a plug-in in `PARAMS`; a VST2's values are 0 to 1, a VST3's are put on the plug-in's
    scale by its controller."""
    known = PARAMS.get(f"{device.get('name')} ({device.get('kind')})", ())
    plain = device.get("kind") == "vst3"
    return bool(moves) and all(
        m.get("param") in known and (plain or list(m.get("range") or [0.0, 1.0]) == [0.0, 1.0]) for m in moves
    )


def param_steps(
    events: Sequence[Sequence[float]], frames: int, rate: float, tempo: float, start_beat: float, lag: int = 0
) -> list[tuple[int, float]]:
    """A plug-in parameter's envelope as Live plays it: (frame, value) wherever the plug-in is told a new value,
    the first at frame 0 (what the parameter is when the render starts). `events` are the envelope's points,
    [beat, value from 0 to 1], in order; `lag` is how late the sound reaches the plug-in (the delay of the
    plug-ins before it in its chain).

    Measured (28 December 2026, Live 12.4, ValhallaSupermassive as a VST2 and as a VST3, whose dry level follows
    its Mix parameter at once, at 44.1 and 48 kHz): Live tells a plug-in a parameter's value once in a block of 512
    samples, and the value is the envelope's last one inside that block. The blocks are counted from where the
    render starts, in the plug-in's own time: behind a plug-in that delays the sound by 62 samples they begin 62
    samples earlier in the song, and the envelope is played where the sound is. Between two points the envelope is
    no line but a staircase: its value changes 200 samples after the first point, 400 after and so on, to what the
    line is there, and at the second point to that point's value; a step, like a note, is on the first whole
    sample at or after its time. A jump is therefore heard from the start of the block it lies in (up to 511
    samples early), and a glide in steps of 512 samples. What the envelope holds at the render's start reaches the
    plug-in three blocks before the first sample, inside the silence Live runs it on (`lead_in`): until then the
    plug-in has what its saved state says (Decapitator, whose Drive takes 300 ms to arrive, shows it: -55 dB from
    Live in the first 50 ms with 1536 samples, -24 dB with 1024 and -29 dB with 2048)."""
    per_beat = 60.0 / tempo * rate
    times = [(float(beat) - start_beat) * per_beat for beat, _value in events]
    values = [float(value) for _beat, value in events]
    out: list[tuple[int, float]] = []
    at = 0  # how many points lie before the end of the block
    for start in range(-(lag % PARAM_BLOCK), max(frames, 1), PARAM_BLOCK):
        last = start + PARAM_BLOCK - 1 + 1e-6  # the block's last sample: a step at or before it is in the block
        while at < len(times) and times[at] <= last:
            at += 1
        if at == 0 or at == len(times):
            value = values[max(at - 1, 0)] if values else 0.0
        else:
            t0, t1, v0, v1 = times[at - 1], times[at], values[at - 1], values[at]
            steps = math.floor((last - t0) / PARAM_STEP)
            value = v0 + (v1 - v0) * steps * PARAM_STEP / (t1 - t0) if t1 > t0 and v1 != v0 else v0
        if not out or out[-1][1] != value:
            out.append((max(start, 0), value))
    return out


def param_changes(
    moves: Sequence[Move], frames: int, rate: float, tempo: float, start_beat: float, lag: int = 0
) -> list[Change]:
    """Every parameter envelope of a plug-in (`moves`: {"param": its number or id, "events": points}) as what the
    host tells the plug-in: (frame, parameter, value), in order (`param_steps`)."""
    out = []
    for move in moves:
        for frame, value in param_steps(move["events"], frames, rate, tempo, start_beat, lag):
            out.append((frame, int(move["param"]), value))
    return sorted(out, key=lambda change: change[0])


class Hosted:
    """A device open in a host. `transport` is true when the plug-in is told the tempo and position."""

    name = ""
    transport = False
    is_instrument = False
    delay = 0  # what the device holds the sound back by, in samples (taken out of what `run` answers)
    lag = 0  # how late the sound reaches it: the delay of the plug-ins before it in its chain (`param_steps`)
    moves: Sequence[Move] = ()  # a plug-in's parameter envelopes: {"param", "events"} (`param_changes`)
    song_frame = 0  # the song's sample position of the first frame of the next `run` (zpkt.daw.ranges sets it)

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def did(self) -> dict[str, Any]:
        """More about the last `run`, for the render's record."""
        inside = [{"name": fx.name, **did} for fx in self.inner() if (did := fx.did())]
        return {"inside": inside} if inside else {}

    def inner(self) -> list[Hosted]:
        """The devices inside this one (a rack's, a row of chains')."""
        return []

    def plugins(self) -> list[Hosted]:
        """The plug-ins this holds that are loaded and not yet run warm (`settle`)."""
        return []

    def span(
        self, fed: np.ndarray | None, out: np.ndarray, begin: int, end: int, events: Sequence[Event], tempo: float,
        start_beat: float, changes: Sequence[Change] = (), first: int = 0,
    ) -> None:  # fmt: skip
        """A plug-in over frames `begin` to `end` of `fed`, raw, into the same frames of `out` (zpkt.daw.kept). Of
        `events` and `changes` it is given those in there. The first block is `first` frames long, if that is not 0."""
        raise NotImplementedError

    def played(self, moves: Sequence[Move]) -> list[Move]:
        """A plug-in's parameter envelopes as this one takes them: those of parameters it has, from 0 to 1."""
        return list(moves)

    def saved(self, _param: int) -> float | None:
        """What a parameter is by the saved state, from 0 to 1, where the plug-in can say it."""
        return None

    def ready(self) -> None:
        """What a plug-in still does after the main run loop has turned, before it can be run."""

    def latency(self) -> int:
        """How many frames late its plug-ins answer, all in all (taken out of what `run` gives)."""
        return sum(int(plug.delay) for plug in self.plugins())

    def __enter__(self) -> Hosted:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class HostedVst2(Hosted):
    transport = True

    def __init__(self, device: Device, state: bytes, rate: int, fx: vst2.Vst2 | None = None) -> None:
        self.rate = rate
        self.fx = fx or vst2.Vst2(device["path"], rate=rate, block=BLOCK)
        self.name = device["name"]
        self.is_instrument = self.fx.is_synth
        kind = device.get("state_kind", "FBCh")
        if state and self.fx.has_chunks and kind in ("FBCh", "FPCh"):
            # Twice. Supermassive (VST2) starts out from memory it never wrote: the first one a process loads and
            # a later one, which finds what the one before it left there, differed for their first three seconds
            # (-5.7 dB in the first), and so did the same render from one run to the next. Given its state a
            # second time it starts the same way every time (27 December 2026: 72 renders of three of them, 8 and
            # 10 at once, in new and in used processes, all the same; before, the same render came out in two ways).
            for _ in range(2):
                self.fx.set_chunk(state, program=kind == "FPCh")
        elif state and self.fx.params:
            size = NAME_BYTES + 4 * self.fx.params
            at = int(device.get("program", 0)) * size + NAME_BYTES
            if at + 4 * self.fx.params > len(state):
                raise HostError(f"{self.name}: its saved parameters are not laid out as expected")
            for i, value in enumerate(struct.unpack(f"<{self.fx.params}f", state[at : at + 4 * self.fx.params])):
                self.fx.set(i, value)
        self.pdc_rate = int(device.get("pdc_rate") or LIVE_DEVICE_RATE)
        self.delay = 0
        self.moves = self.played(device.get("moves") or [])

    def played(self, moves: Sequence[Move]) -> list[Move]:
        return [m for m in moves if 0 <= int(m.get("param", -1)) < self.fx.params]

    def saved(self, param: int) -> float | None:
        return self.fx.get(param)

    def plugins(self) -> list[Hosted]:
        return [self]

    def ready(self) -> None:
        self.delay = self.fx.latency_at(self.pdc_rate)
        self.fx.process(frames=int(WARM_S * self.rate), playing=False)
        self.fx.reset()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        delay = self.delay
        total = frames + delay
        fed = _stereo(audio, total) if audio is not None else None
        changes = param_changes(self.moves, total, self.rate, tempo, start_beat, self.lag)
        lead, lead_beat = lead_in(tempo, start_beat, self.rate)
        if lead:
            first = [(lead - PARAM_AHEAD, param, value) for frame, param, value in changes if frame == 0]
            self.fx.process(frames=lead, tempo=tempo, start_beat=lead_beat, changes=first)
        out = self.fx.process(
            fed,
            frames=total,
            midi=_events(notes, tempo, self.rate),
            tempo=tempo,
            start_beat=start_beat,
            changes=[c for c in changes if c[0] > 0],
            first=-self.lag % PARAM_BLOCK if changes else 0,
            first_frame=self.song_frame,
        )
        if fed is not None:
            out = live_silence(out)
        return _stereo(out[:, delay:], frames)

    def span(
        self, fed: np.ndarray | None, out: np.ndarray, begin: int, end: int, events: Sequence[Event], tempo: float,
        start_beat: float, changes: Sequence[Change] = (), first: int = 0,
    ) -> None:  # fmt: skip
        self.fx.process(
            fed, frames=out.shape[1], midi=events, tempo=tempo, start_beat=start_beat, changes=changes, first=first,
            span=(begin, end), out=out,
        )  # fmt: skip

    def close(self) -> None:
        self.fx.close()


class HostedVst3(Hosted):
    transport = True

    def __init__(self, device: Device, state: bytes, rate: int, fx: vst3.Vst3 | None = None) -> None:
        self.rate = rate
        self.fx = fx or vst3.Vst3(device["path"], rate=rate, block=BLOCK, name=device["name"])
        self.name = device["name"]
        self.is_instrument = self.fx.is_instrument
        if state:
            self.fx.set_state(state)
        self.moves = self.played(device.get("moves") or [])

    def played(self, moves: Sequence[Move]) -> list[Move]:
        found = [m for m in moves if int(m.get("param", -1)) >= 0]
        for i, move in enumerate(found):
            # An envelope's values are on the plug-in's own scale (-1 to 1, 0.2 to 5: only the plug-in can say what
            # that is from 0 to 1), and Live draws its line between two points from 0 to 1, not on that scale
            # (kHs Transient Shaper's Speed, a logarithm: exact so, -25 dB from Live the other way).
            if list(move.get("range") or [0.0, 1.0]) != [0.0, 1.0]:
                points = [[beat, self.fx.normalized(int(move["param"]), value)] for beat, value in move["events"]]
                found[i] = {**move, "events": points}
        return found

    def plugins(self) -> list[Hosted]:
        return [self]

    def ready(self) -> None:
        self.delay = self.fx.latency
        self.fx.process(frames=int(WARM_S * self.rate), playing=False)
        self.fx.reset()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        delay = self.fx.latency
        total = frames + delay
        fed = _stereo(audio, total) if audio is not None else None
        events = [(frame, data[1], float(data[2]), data[0] == 0x90) for frame, data in _events(notes, tempo, self.rate)]
        changes = param_changes(self.moves, total, self.rate, tempo, start_beat, self.lag)
        lead, lead_beat = lead_in(tempo, start_beat, self.rate)
        if lead:
            first = [(lead - PARAM_AHEAD, param, value) for frame, param, value in changes if frame == 0]
            self.fx.process(frames=lead, tempo=tempo, start_beat=lead_beat, changes=first)
        out = self.fx.process(
            fed,
            frames=total,
            notes=events,
            tempo=tempo,
            start_beat=start_beat,
            changes=[c for c in changes if c[0] > 0],
            first=-self.lag % PARAM_BLOCK if changes else 0,
            first_frame=self.song_frame,
        )
        if fed is not None:
            out = live_silence(out)
        return _stereo(out[:, delay:], frames)

    def span(
        self, fed: np.ndarray | None, out: np.ndarray, begin: int, end: int, events: Sequence[Event], tempo: float,
        start_beat: float, changes: Sequence[Change] = (), first: int = 0,
    ) -> None:  # fmt: skip
        notes = [(frame, data[1], float(data[2]), data[0] == 0x90) for frame, data in events]
        self.fx.process(
            fed, frames=out.shape[1], notes=notes, tempo=tempo, start_beat=start_beat, changes=changes, first=first,
            span=(begin, end), out=out,
        )  # fmt: skip

    def close(self) -> None:
        self.fx.close()


class HostedPedalboard(Hosted):
    def __init__(self, device: Device, state: bytes, controller: bytes, rate: int) -> None:
        import pedalboard

        self.rate = rate
        self.name = device["name"]
        names = pedalboard.VST3Plugin.get_plugin_names_for_file(device["path"]) if device["kind"] == "vst3" else []
        pick = next((n for n in names if n == device["name"]), names[0] if len(names) > 1 else None)
        self.p: Any = (
            pedalboard.load_plugin(device["path"], plugin_name=pick) if pick else pedalboard.load_plugin(device["path"])
        )
        self.is_instrument = bool(self.p.is_instrument)
        if state and device["kind"] == "vst3":
            xml = (
                f'<?xml version="1.0" encoding="UTF-8"?> <VST3PluginState><IComponent>{_juce_b64(state)}</IComponent>'
                + (f"<IEditController>{_juce_b64(controller)}</IEditController>" if controller else "")
                + "</VST3PluginState>"
            ).encode() + b"\x00"
            self.p.raw_state = b"VC2!" + struct.pack("<I", len(xml)) + xml  # type: ignore[attr-defined]
        elif state:
            self.p.raw_state = state  # type: ignore[attr-defined]

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        if self.is_instrument:
            from mido import Message

            per_beat = 60.0 / tempo
            messages = []
            for frame, data in _events(notes, tempo, self.rate):
                kind = "note_on" if data[0] == 0x90 else "note_off"
                messages.append(Message(kind, note=data[1], velocity=data[2], time=frame / self.rate))
            del per_beat
            out = self.p(
                messages, duration=frames / self.rate, sample_rate=self.rate, num_channels=2, buffer_size=BLOCK
            )
        else:
            out = self.p(
                _stereo(audio if audio is not None else np.zeros((2, frames)), frames), self.rate, buffer_size=BLOCK
            )
        return _stereo(out, frames)


class HostedNative(Hosted):
    """A device of Live's in the renderer's own version (zpkt.daw.native): arithmetic, no plug-in to open."""

    transport = True  # it needs none

    def __init__(self, device: Device, rate: int, blobs: Path | None = None) -> None:
        self.rate = rate
        self.name = device["name"]
        self.device = device
        self.key: np.ndarray | None = None  # what a keyed Compressor listens to: set before `run`
        self.xml = (blobs / device["xml"]).read_bytes() if blobs is not None and device.get("moves") else None

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        from zpkt.daw import native

        fed = _stereo(audio if audio is not None else np.zeros((2, frames)), frames)
        key = _stereo(self.key, frames) if self.key is not None else None
        return _stereo(native.run_device(self.device, fed, self.rate, tempo, start_beat, key, self.xml), frames)


class HostedRack(Hosted):
    """A Drum Rack in the renderer's own version (zpkt.daw.drumrack): samples, and each pad's devices in these hosts."""

    transport = True
    is_instrument = True

    def __init__(self, device: Device, blobs: Path, rate: int) -> None:
        from zpkt.daw import drumrack

        self.rate, self.blobs = rate, blobs
        self.name = device["name"]
        self.settings = device["rack"]
        self.opened = drumrack.open_pads(self.settings, blobs, rate)

    def plugins(self) -> list[Hosted]:
        from zpkt.daw import drumrack

        return [plug for fx in drumrack.hosted(self.opened) for plug in fx.plugins()]

    def inner(self) -> list[Hosted]:
        from zpkt.daw import drumrack

        return list(drumrack.hosted(self.opened))

    def close(self) -> None:
        from zpkt.daw import drumrack

        for fx in drumrack.hosted(self.opened):
            fx.close()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        return self.onward(0, {}, audio, frames=frames, tempo=tempo, start_beat=start_beat, notes=notes)

    def onward(
        self, since: int, held: dict[Any, Any], _audio: np.ndarray | None, *, frames: int, tempo: float,
        start_beat: float, notes: Sequence[Note] = (),
    ) -> np.ndarray:  # fmt: skip
        """The same from frame `since` on. What was played before is in `held`, for the next time."""
        from zpkt.daw import drumrack

        made = drumrack.render(
            self.settings,
            notes,
            frames=frames,
            tempo=tempo,
            start_beat=start_beat,
            rate=self.rate,
            blobs=self.blobs,
            opened=self.opened,
            since=since,
            held=held,
        )
        return _stereo(made, frames - since)


class HostedParallel(Hosted):
    """Chains side by side (a substitute's `parallel`): each is fed the same sound and their outputs are summed, as
    an Audio Effect Rack of Live's does it. Every plug-in's delay is taken out by its own host, so the chains
    arrive together. The chains run at once, a thread each."""

    transport = True

    def __init__(self, device: Device, blobs: Path, rate: int) -> None:
        self.rate, self.blobs = rate, blobs
        self.name = device["name"]
        self.chains = device["parallel"]
        self.opened = [[load_device(inner, blobs, rate) for inner in chain] for chain in self.chains]

    def plugins(self) -> list[Hosted]:
        return [plug for chain in self.opened for fx in chain for plug in fx.plugins()]

    def inner(self) -> list[Hosted]:
        return [fx for chain in self.opened for fx in chain]

    def close(self) -> None:
        for chain in self.opened:
            for fx in chain:
                fx.close()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        return self.onward(0, {}, audio, frames=frames, tempo=tempo, start_beat=start_beat)

    def onward(
        self, since: int, _held: dict[Any, Any], audio: np.ndarray | None, *, frames: int, tempo: float,
        start_beat: float, notes: Sequence[Note] = (),
    ) -> np.ndarray:  # fmt: skip
        """The same from frame `since` on."""
        fed = seen(audio if audio is not None else np.zeros((2, frames), dtype=np.float32), 0, frames)

        def one(chain: list[Hosted]) -> np.ndarray:
            sound = fed
            for fx in chain:
                sound = fx.run(sound, frames=frames, tempo=tempo, start_beat=start_beat)
            return seen(sound, since, frames)

        out = np.zeros((2, frames - since), dtype=np.float32)
        for sound in together(one, self.opened):  # summed in the chains' own order, whichever was done first
            out += sound
        return out


def together(work: Any, items: Sequence[Any]) -> list[Any]:
    """`work` of each item, all at once in a thread each, answered in the items' order."""
    if len(items) < 2:
        return [work(item) for item in items]
    with ThreadPoolExecutor(len(items), thread_name_prefix="daw-chain") as pool:
        return list(pool.map(work, items))


def settle(opened: Sequence[Hosted]) -> None:
    """Loaded devices made ready to run: the main run loop turns once for all their plug-ins (each takes its
    state in there), then each is run warm. On the process's main thread."""
    plugs = [plug for fx in opened for plug in fx.plugins()]
    if plugs:
        plugs[0].fx.idle(SETTLE_S)  # type: ignore[attr-defined]
    for plug in plugs:
        plug.ready()


def open_device(device: Device, blobs: Path, rate: int) -> Hosted:
    """Open a project's plug-in device with the state the project holds for it, ready to run."""
    fx = load_device(device, blobs, rate)
    settle([fx])
    return fx


def open_chain(devices: Sequence[Device], blobs: Path, rate: int) -> list[Hosted]:
    """A stage's devices, all open and ready to run. Half a second of run loop serves them all: opened one after
    the other, each waited that long by itself."""
    opened: list[Hosted] = []
    try:
        for device in devices:
            opened.append(load_device(device, blobs, rate))
        settle(opened)
    except BaseException:
        for fx in opened:
            fx.close()
        raise
    return opened


lender: Callable[[Device, Path, int], Hosted] | None = None  # who has the plug-ins open already (zpkt.daw.keep)


def blank(device: Device, rate: int) -> vst2.Vst2 | vst3.Vst3:
    """A VST2 or VST3 loaded, and not yet given the state the project holds for it (`load_device` does that)."""
    if device["kind"] == "vst2":
        return vst2.Vst2(device["path"], rate=rate, block=BLOCK)
    return vst3.Vst3(device["path"], rate=rate, block=BLOCK, name=device["name"])


def load_device(device: Device, blobs: Path, rate: int, loaded: vst2.Vst2 | vst3.Vst3 | None = None) -> Hosted:
    """A project's device loaded with its state, its plug-ins not yet ready to run (`settle`). `loaded`: the plug-in
    is there already (`blank`)."""
    if device.get("parallel") is not None:
        return HostedParallel(device, blobs, rate)
    if device.get("rack") is not None and device["kind"] == "live":
        return HostedRack(device, blobs, rate)
    if device.get("native") is not None and device["kind"] == "live":
        return HostedNative(device, rate, blobs)
    state = (blobs / device["state"]).read_bytes() if device.get("state") else b""
    if not Path(device.get("path", "")).exists():
        raise HostError(f"{device['name']}: no plug-in at {device.get('path') or '(no path)'}")
    if lender is not None and device["kind"] in ("vst2", "vst3"):
        return lender(device, blobs, rate)
    if device["kind"] == "vst2":
        assert not isinstance(loaded, vst3.Vst3)
        return HostedVst2(device, state, rate, loaded)
    if device["kind"] == "vst3":
        assert not isinstance(loaded, vst2.Vst2)
        return HostedVst3(device, state, rate, loaded)
    if device["kind"] == "au":
        controller = (blobs / device["controller"]).read_bytes() if device.get("controller") else b""
        return HostedPedalboard(device, state, controller, rate)
    raise HostError(f"{device['name']} is a {device['kind']} device: the renderer does not host it")


def read_audio(file: str | Path, frames: int) -> np.ndarray:
    """A file of the cache as float32 stereo of `frames`: an array of ours (.npy) or a file Live exported (.wav)."""
    file = Path(file)
    if file.suffix != ".wav":
        return np.asarray(np.load(file))
    import soundfile as sf

    data, _rate = sf.read(file, dtype="float32", always_2d=True)
    audio = np.zeros((2, frames), dtype=np.float32)
    n = min(frames, len(data))
    audio[:, :n] = data[:n].T[:2] if data.shape[1] > 1 else np.repeat(data[:n].T, 2, axis=0)
    return audio


def play(
    fx: Hosted,
    device: Device,
    audio: np.ndarray | None,
    *,
    frames: int,
    rate: int,
    tempo: float,
    start_beat: float,
    notes: Sequence[Note] = (),
) -> np.ndarray:
    """An open device over the sound. A plug-in whose own switch has an envelope (`switch`) is given only the
    stretches it runs on, so it goes on where it stopped, as in Live (native.gate); its clock skips what it missed.
    A device of Live's in our version does that itself (native.run_device)."""
    if device.get("switch") and not isinstance(fx, HostedNative) and audio is not None:
        from zpkt.daw import native

        def part(piece: np.ndarray, _key: None, _at: Any) -> np.ndarray:
            return fx.run(piece, frames=piece.shape[1], tempo=tempo, start_beat=start_beat)

        return native.switched(device["switch"], _stereo(audio, frames), None, rate, tempo, start_beat, part)
    return fx.run(audio, frames=frames, tempo=tempo, start_beat=start_beat, notes=notes)


def run_chain(job: dict[str, Any], opened: list[Hosted] | None = None) -> dict[str, Any]:
    """A stage, in a worker process: `devices` in order over the audio in `input` (a .npy, or None for an
    instrument fed `notes`), written to `output`. `keys` names the file a keyed device listens to, by its place in
    `devices`. `opened` is the devices open already (`open_chain`); without it they are opened and closed here.
    A job that names what the chain made `before` runs only the stretch that changed, when that holds
    (zpkt.daw.ranges). Answers what ran and how long opening and each device took, for the render's record."""
    began = time.time()
    rate, frames = int(job["rate"]), int(job["frames"])
    own = opened is None
    if opened is None:
        opened = open_chain(job["devices"], Path(job["blobs"]), rate)
    opening = time.time() - began
    found: dict[str, Any] = {}
    if job.get("before"):
        from zpkt.daw import ranges

        held = opened

        def fresh() -> None:
            for fx in held:
                fx.close()
            held[:] = open_chain(job["devices"], Path(job["blobs"]), rate)

        made, found = ranges.again(job, opened, fresh)
        if made is not None:
            if own:
                for fx in opened:
                    fx.close()
            return _answer(job, made, [], opening, began, found)
        if found.pop("used", False):  # the plug-ins have run: the whole song gets new ones
            fresh()
    try:
        audio = read_audio(job["input"], frames) if job.get("input") else None
        notes = job.get("notes") or ()
        ran = []
        lag = 0  # the delay of the plug-ins so far: Live counts a plug-in's blocks from when the sound reaches it
        for i, (device, fx) in enumerate(zip(job["devices"], opened, strict=True)):
            t0 = time.time()
            fx.lag, lag = lag, lag + fx.delay
            key = (job.get("keys") or {}).get(str(i))
            if key and isinstance(fx, HostedNative):
                fx.key = read_audio(key, frames)
            audio = play(
                fx,
                device,
                audio,
                frames=frames,
                rate=rate,
                tempo=job["tempo"],
                start_beat=job["start_beat"],
                notes=notes if i == 0 else (),
            )
            kind = (
                "native" if isinstance(fx, HostedNative) else "rack" if isinstance(fx, HostedRack) else device["kind"]
            )
            took = round(time.time() - t0, 3)
            ran.append({"name": fx.name, "kind": kind, "transport": fx.transport, "seconds": took, **fx.did()})
    finally:
        if own:
            for fx in opened:
                fx.close()
    return _answer(job, audio, ran, opening, began, found)


def _answer(
    job: dict[str, Any],
    audio: np.ndarray | None,
    ran: list[dict[str, Any]],
    opening: float,
    began: float,
    found: dict[str, Any],
) -> dict[str, Any]:
    frames = int(job["frames"])
    out = Path(job["output"])
    tmp = out.with_suffix(f".{os.getpid()}.tmp.npy")  # this worker's own: another run may be making the same sound
    np.save(tmp, _stereo(audio if audio is not None else np.zeros((2, frames)), frames))
    tmp.replace(out)
    return {
        "output": str(out),
        "devices": ran,
        "opening": round(opening, 3),
        "seconds": round(time.time() - began, 3),
        **found,
    }
