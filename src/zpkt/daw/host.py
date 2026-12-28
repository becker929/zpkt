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

import os
import struct
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import vst2

BLOCK = 512
LIVE_DEVICE_RATE = 48000  # Live compensates a plug-in's delay as reported at its audio device's rate, not the export's
SETTLE_S = 0.5  # main run loop time a plug-in gets to take its state in
# Silence a plug-in is run on, transport stopped, before the render: in Live the engine is always running, so a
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
NAME_BYTES = 28  # a program's name in the parameter-style state a set keeps for a VST2 without chunks
_B64 = ".ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+"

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


class Hosted:
    """A device open in a host. `transport` is true when the plug-in is told the tempo and position."""

    name = ""
    transport = False
    is_instrument = False

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        raise NotImplementedError

    def close(self) -> None:
        pass

    def plugins(self) -> list[Hosted]:
        """The plug-ins this holds that are loaded and not yet run warm (`settle`)."""
        return []

    def ready(self) -> None:
        """What a plug-in still does after the main run loop has turned, before it can be run."""

    def __enter__(self) -> Hosted:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class HostedVst2(Hosted):
    transport = True

    def __init__(self, device: dict[str, Any], state: bytes, rate: int) -> None:
        self.rate = rate
        self.fx = vst2.Vst2(device["path"], rate=rate, block=BLOCK)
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
        lead, lead_beat = lead_in(tempo, start_beat, self.rate)
        if lead:
            self.fx.process(frames=lead, tempo=tempo, start_beat=lead_beat)
        out = self.fx.process(
            fed, frames=total, midi=_events(notes, tempo, self.rate), tempo=tempo, start_beat=start_beat
        )
        if fed is not None:
            out = live_silence(out)
        return _stereo(out[:, delay:], frames)

    def close(self) -> None:
        self.fx.close()


class HostedVst3(Hosted):
    transport = True

    def __init__(self, device: dict[str, Any], state: bytes, rate: int) -> None:
        from zpkt.daw import vst3

        self.rate = rate
        self.fx = vst3.Vst3(device["path"], rate=rate, block=BLOCK, name=device["name"])
        self.name = device["name"]
        self.is_instrument = self.fx.is_instrument
        if state:
            self.fx.set_state(state)

    def plugins(self) -> list[Hosted]:
        return [self]

    def ready(self) -> None:
        self.fx.process(frames=int(WARM_S * self.rate), playing=False)
        self.fx.reset()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        delay = self.fx.latency
        total = frames + delay
        fed = _stereo(audio, total) if audio is not None else None
        events = [(frame, data[1], float(data[2]), data[0] == 0x90) for frame, data in _events(notes, tempo, self.rate)]
        lead, lead_beat = lead_in(tempo, start_beat, self.rate)
        if lead:
            self.fx.process(frames=lead, tempo=tempo, start_beat=lead_beat)
        out = self.fx.process(fed, frames=total, notes=events, tempo=tempo, start_beat=start_beat)
        if fed is not None:
            out = live_silence(out)
        return _stereo(out[:, delay:], frames)

    def close(self) -> None:
        self.fx.close()


class HostedPedalboard(Hosted):
    def __init__(self, device: dict[str, Any], state: bytes, controller: bytes, rate: int) -> None:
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
    """A device of Live's in the engine's own version (zpkt.daw.native): arithmetic, no plug-in to open."""

    transport = True  # it needs none

    def __init__(self, device: dict[str, Any], rate: int, blobs: Path | None = None) -> None:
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
    """A Drum Rack in the engine's own version (zpkt.daw.drumrack): samples, and each pad's devices in these hosts."""

    transport = True
    is_instrument = True

    def __init__(self, device: dict[str, Any], blobs: Path, rate: int) -> None:
        from zpkt.daw import drumrack

        self.rate, self.blobs = rate, blobs
        self.name = device["name"]
        self.settings = device["rack"]
        self.opened = drumrack.open_pads(self.settings, blobs, rate)

    def plugins(self) -> list[Hosted]:
        from zpkt.daw import drumrack

        return [plug for fx in drumrack.hosted(self.opened) for plug in fx.plugins()]

    def close(self) -> None:
        from zpkt.daw import drumrack

        for fx in drumrack.hosted(self.opened):
            fx.close()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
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
        )
        return _stereo(made, frames)


class HostedParallel(Hosted):
    """Chains side by side (a substitute's `parallel`): each is fed the same sound and their outputs are summed, as
    an Audio Effect Rack of Live's does it. Every plug-in's delay is taken out by its own host, so the chains
    arrive together. The chains run at once, a thread each."""

    transport = True

    def __init__(self, device: dict[str, Any], blobs: Path, rate: int) -> None:
        self.rate, self.blobs = rate, blobs
        self.name = device["name"]
        self.chains = device["parallel"]
        self.opened = [[load_device(inner, blobs, rate) for inner in chain] for chain in self.chains]

    def plugins(self) -> list[Hosted]:
        return [plug for chain in self.opened for fx in chain for plug in fx.plugins()]

    def close(self) -> None:
        for chain in self.opened:
            for fx in chain:
                fx.close()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Note] = ()
    ) -> np.ndarray:
        fed = _stereo(audio if audio is not None else np.zeros((2, frames)), frames)

        def one(chain: list[Hosted]) -> np.ndarray:
            sound = fed
            for fx in chain:
                sound = fx.run(sound, frames=frames, tempo=tempo, start_beat=start_beat)
            return _stereo(sound, frames)

        out = np.zeros((2, frames), dtype=np.float32)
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


def open_device(device: dict[str, Any], blobs: Path, rate: int) -> Hosted:
    """Open a project's plug-in device with the state the project holds for it, ready to run."""
    fx = load_device(device, blobs, rate)
    settle([fx])
    return fx


def open_chain(devices: Sequence[dict[str, Any]], blobs: Path, rate: int) -> list[Hosted]:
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


def load_device(device: dict[str, Any], blobs: Path, rate: int) -> Hosted:
    """A project's device loaded with its state, its plug-ins not yet ready to run (`settle`)."""
    if device.get("parallel") is not None:
        return HostedParallel(device, blobs, rate)
    if device.get("rack") is not None and device["kind"] == "live":
        return HostedRack(device, blobs, rate)
    if device.get("native") is not None and device["kind"] == "live":
        return HostedNative(device, rate, blobs)
    state = (blobs / device["state"]).read_bytes() if device.get("state") else b""
    if not Path(device.get("path", "")).exists():
        raise HostError(f"{device['name']}: no plug-in at {device.get('path') or '(no path)'}")
    if device["kind"] == "vst2":
        return HostedVst2(device, state, rate)
    if device["kind"] == "vst3":
        return HostedVst3(device, state, rate)
    if device["kind"] == "au":
        controller = (blobs / device["controller"]).read_bytes() if device.get("controller") else b""
        return HostedPedalboard(device, state, controller, rate)
    raise HostError(f"{device['name']} is a {device['kind']} device: the engine does not host it")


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
    device: dict[str, Any],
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


def run_chain(job: dict[str, Any], opened: Sequence[Hosted] | None = None) -> dict[str, Any]:
    """A stage, in a worker process: `devices` in order over the audio in `input` (a .npy, or None for an
    instrument fed `notes`), written to `output`. `keys` names the file a keyed device listens to, by its place in
    `devices`. `opened` is the devices open already (`open_chain`); without it they are opened and closed here.
    Answers what ran and how long opening and each device took, for the render's record."""
    began = time.time()
    rate, frames = int(job["rate"]), int(job["frames"])
    own = opened is None
    if opened is None:
        opened = open_chain(job["devices"], Path(job["blobs"]), rate)
    opening = time.time() - began
    try:
        audio = read_audio(job["input"], frames) if job.get("input") else None
        notes = job.get("notes") or ()
        ran = []
        for i, (device, fx) in enumerate(zip(job["devices"], opened, strict=True)):
            t0 = time.time()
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
            ran.append(
                {"name": fx.name, "kind": kind, "transport": fx.transport, "seconds": round(time.time() - t0, 3)}
            )
    finally:
        if own:
            for fx in opened:
                fx.close()
    out = Path(job["output"])
    tmp = out.with_suffix(f".{os.getpid()}.tmp.npy")  # this worker's own: another run may be making the same sound
    np.save(tmp, _stereo(audio if audio is not None else np.zeros((2, frames)), frames))
    tmp.replace(out)
    return {
        "output": str(out),
        "devices": ran,
        "opening": round(opening, 3),
        "seconds": round(time.time() - began, 3),
    }
