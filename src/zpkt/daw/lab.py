"""Asking Live how one of its devices sounds, so the renderer can learn to do the same (zpkt.daw.native).

    cases = {"bell": [{"device": "Eq8", "set": {"Bands.0/ParameterA/IsOn": True, "Bands.0/ParameterA/Gain": 6.0}}]}
    files = lab.run(project, cases, out)           # one track a case, exported by Live: {"bell": Path(...)}
    {"device": "StereoGain", "auto": {"Gain": [[0, 1.0], [4, 0.25]]}}   # a setting with an envelope: [beat, value]
    {"mixer": {"Volume": [[0, 1.0], [4, 0.1]]}}                         # the track's own fader, drawn
    {"track": "Kick", "index": 2, "state": "5643...", "auto": {"ParameterList/PluginFloatParameter[@Id='0']/ParameterValue": [...]}}
    table = lab.report(cases, files, project)      # per case: what Live did, and how close the renderer's version is

A case is a chain of devices, each a copy of one in the project's own set (so it is the set's version of Live) put
in a known state (`NEUTRAL`) and then given the case's settings: a path inside the device's XML and a value. Every
case plays the same probe: an impulse on the left, an impulse on the right, two seconds of noise (each side its
own), an impulse on both, half a second of DC on the left, and a second's ramp from -1 to 1 (the right side runs
the other way). A linear device is known completely from the two impulses (`responses`); the noise says whether
the whole signal agrees, and a device that is not linear shows there and draws its curve on the ramp.

This is how EQ Eight and Utility were taken over: three runs, 165 cases, about 30 s of Live each
(tests/daw/data/lab_devices.json holds the cases).
"""

from __future__ import annotations

import copy
import math
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import native
from zpkt.daw.livepatch import Builder, PatchError, is_patch, patch_names
from zpkt.daw.model import Project
from zpkt.daw.render import Render

# Where the probe's parts begin, in samples, and how long they are.
LEFT_AT, RIGHT_AT, BOTH_AT = 4410, 48510, 189630
NOISE_AT, NOISE_FRAMES = 92610, 88200
STEP_AT, STEP_FRAMES = 233730, 22050
RAMP_AT, RAMP_FRAMES = 260190, 44100
IMPULSE = 0.5
PROBE = "lab-probe"  # the probe's name in the cache while a lab runs

# The state a device is put in before a case's settings: everything off or in the middle.
_BAND = {"IsOn": False, "Mode": 3, "Freq": 1000.0, "Gain": 0.0, "Q": 0.7071067095}
NEUTRAL: dict[str, dict[str, Any]] = {
    "Eq8": {
        **{f"Bands.{i}/{side}/{k}": v for i in range(8) for side in ("ParameterA", "ParameterB") for k, v in _BAND.items()},
        "AdaptiveQ": False, "Scale": 1.0, "GlobalGain": 0.0, "Precision": 0, "Mode": 0,
    },
    "StereoGain": {
        "PhaseInvertL": False, "PhaseInvertR": False, "ChannelMode": 1, "StereoWidth": 1.0, "MidSideBalance": 1.0,
        "MidSideBalanceOn": False, "Mono": False, "BassMono": False, "BassMonoFrequency": 120.0, "Balance": 0.0,
        "Gain": 1.0, "Mute": False, "DcFilter": False,
    },
    "Saturator": {
        "PreDrive": 0.0, "PreDcFilter": False, "Type": 0, "ColorOn": False, "BaseDrive": 0.0, "ColorFrequency": 1000.0,
        "ColorWidth": 0.3, "ColorDepth": 0.0, "PostClip": 0, "PostDrive": 0.0, "DryWet": 1.0, "Oversampling": False,
    },
    "Compressor2": {
        "Threshold": 0.2511887252, "Ratio": 4.0, "Attack": 1.0, "Release": 30.0, "Knee": 6.0, "Model": 1, "LookAhead": 0,
        "LogEnvelope": True, "GainCompensation": False, "Gain": 0.0, "DryWet": 1.0, "SideChainEq_On": False,
        "SideChainEq_Mode": 5, "SideChainEq_Freq": 80.0, "SideChainEq_Q": 0.7071067691, "AutoReleaseControlOnOff": False,
        "SideChain/OnOff": False, "SideListen": False,
    },
}  # fmt: skip


def beats(tempo: float, rate: int) -> float:
    """The range a lab set plays: whole beats that hold the probe."""
    return float(math.ceil((RAMP_AT + RAMP_FRAMES + rate // 2) / rate * tempo / 60.0))


def probe(frames: int) -> np.ndarray:
    """The test signal, 2 x frames. The same at every rate, counted in samples."""
    if frames < RAMP_AT + RAMP_FRAMES:
        raise ValueError(f"the probe needs {RAMP_AT + RAMP_FRAMES} frames, the range has {frames}")
    x = np.zeros((2, frames), dtype=np.float32)
    x[0, LEFT_AT] = IMPULSE
    x[1, RIGHT_AT] = IMPULSE
    x[:, NOISE_AT : NOISE_AT + NOISE_FRAMES] = np.random.default_rng(7).uniform(-0.3, 0.3, (NOISE_FRAMES, 2)).T
    x[:, BOTH_AT] = IMPULSE / 2
    x[0, STEP_AT : STEP_AT + STEP_FRAMES] = 0.2
    ramp = np.linspace(-1.0, 1.0, RAMP_FRAMES, dtype=np.float32)
    x[0, RAMP_AT : RAMP_AT + RAMP_FRAMES] = ramp
    x[1, RAMP_AT : RAMP_AT + RAMP_FRAMES] = -ramp
    return x


def responses(audio: np.ndarray, frames: int = 64) -> dict[str, np.ndarray]:
    """What an impulse on one side gave on each side: "LL" is the left's answer to the left, "LR" the right's answer
    to the left, and so on. For a linear device these are the device."""
    return {
        "LL": audio[0, LEFT_AT : LEFT_AT + frames] / IMPULSE,
        "LR": audio[1, LEFT_AT : LEFT_AT + frames] / IMPULSE,
        "RL": audio[0, RIGHT_AT : RIGHT_AT + frames] / IMPULSE,
        "RR": audio[1, RIGHT_AT : RIGHT_AT + frames] / IMPULSE,
    }


def _put(dev: ET.Element, path: str, value: Any) -> None:
    found = dev.find(path)
    if found is None:
        raise PatchError(f"a {dev.tag} has no setting {path}")
    manual = found.find("Manual")
    text = str(value).lower() if isinstance(value, bool) else repr(value) if isinstance(value, float) else str(value)
    (manual if manual is not None else found).set("Value", text)


def device(template: ET.Element, settings: dict[str, Any]) -> ET.Element:
    """A copy of a device of the set, switched on, in its neutral state, with `settings` (XML path -> value)."""
    dev = copy.deepcopy(template)
    for path, value in {"On": True, **NEUTRAL.get(dev.tag, {}), **settings}.items():
        _put(dev, path, value)
    return dev


def _templates(made: Builder) -> dict[str, ET.Element]:
    """One device of each kind the set has, to copy."""
    found: dict[str, ET.Element] = {}
    for original in made.originals.values():
        for dev in original.findall("DeviceChain/DeviceChain/Devices/*"):
            found.setdefault(dev.tag, dev)
    return found


def _own(made: Builder, project: Project, spec: dict[str, Any]) -> ET.Element:
    """The device a case names by where it is in the song ({"track": name, "index": n}), as it is set there, switched
    on, with the case's settings on top. This is how a lab hears one device of a song by itself."""
    original = made.originals.get(project.track(spec["track"])["id"])
    found = original.findall("DeviceChain/DeviceChain/Devices/*") if original is not None else []
    if not 0 <= int(spec["index"]) < len(found):
        raise PatchError(f"{spec['track']} has no device {spec['index']} in the set")
    dev = copy.deepcopy(found[int(spec["index"])])
    for path, value in {"On": True, **spec.get("set", {})}.items():
        _put(dev, path, value)
    if spec.get("state"):
        _state(dev, spec["state"])
    return dev


STATES = (
    "PluginDesc/VstPluginInfo/Preset/VstPreset/Buffer",
    "PluginDesc/Vst3PluginInfo/Preset/Vst3Preset/ProcessorState",
)


def _state(dev: ET.Element, state: str) -> None:
    """Give a plug-in of the set another saved state (hex, as a host of ours wrote it: `Vst2.chunk`, `Vst3.state`).
    A plug-in's sound is in its state; the numbers in its parameter list only say where its controls stand."""
    held = next((found for path in STATES if (found := dev.find(path)) is not None), None)
    if held is None:
        raise PatchError(f"a {dev.tag} keeps no plug-in state to replace")
    held.text = state.upper()


AUTO_IDS = 900_000_000  # ids for automated parameters until the builder gives the track its own (`_fresh`)


def automate(track: ET.Element, target: ET.Element | None, points: list[list[Any]]) -> None:
    """Draw an envelope for one parameter of the track (`target`: the parameter's element, in a device or in the
    mixer): `points` are [beat, value], the first one also the value from before the song. A bool makes a switch's
    events, an int a choice's, a float a number's (two points on one beat are a jump)."""
    holder = target.find("AutomationTarget") if target is not None else None
    envelopes = track.find("AutomationEnvelopes/Envelopes")
    if holder is None or envelopes is None or not points:
        raise PatchError("nothing to automate there: the setting has no automation target")
    ident = str(AUTO_IDS + sum(1 for _ in track.iter("AutomationEnvelope")) + 1000 * len(list(track.iter("Devices"))))
    taken = {e.get("Id") for e in track.iter("AutomationTarget")}
    while ident in taken:
        ident = str(int(ident) + 1)
    holder.set("Id", ident)
    env = ET.SubElement(envelopes, "AutomationEnvelope", Id=str(len(envelopes)))
    ET.SubElement(ET.SubElement(env, "EnvelopeTarget"), "PointeeId", Value=ident)
    auto = ET.SubElement(env, "Automation")
    events = ET.SubElement(auto, "Events")
    first = points[0][1]
    tag = "BoolEvent" if isinstance(first, bool) else "EnumEvent" if isinstance(first, int) else "FloatEvent"
    for n, (beat, value) in enumerate([[-63072000, first], *points]):
        text = str(value).lower() if isinstance(value, bool) else repr(value)
        ET.SubElement(events, tag, Id=str(n), Time=repr(beat), Value=text)
    state = ET.SubElement(auto, "AutomationTransformViewState")
    ET.SubElement(state, "IsTransformPending", Value="false")
    ET.SubElement(state, "TimeAndValueTransforms")


def build(
    render: Render, cases: dict[str, list[dict[str, Any]]], work: Path, inputs: dict[str, np.ndarray] | None = None
) -> Builder:
    """The lab set: a track a case, playing the probe (or the case's own input) through the case's devices."""
    made = Builder(render, work)
    templates = _templates(made)
    render.keep(PROBE, probe(render.frames))
    for name, chain in cases.items():
        if not name.isidentifier():
            raise PatchError(f"a case's name becomes a track's and a file's: {name!r} has to be letters and digits")
        signal = PROBE
        if inputs and name in inputs:
            signal = f"{PROBE}-{name}"
            heard = np.zeros((2, render.frames), dtype=np.float32)
            given = np.asarray(inputs[name], dtype=np.float32)[:, : render.frames]
            heard[:, : given.shape[1]] = given
            render.keep(signal, heard)
        track = made._new_shell(name, signal)
        devices = track.find("DeviceChain/DeviceChain/Devices")
        assert devices is not None
        for spec in chain:
            if "mixer" in spec:  # the track's own fader, balance or switch, drawn: {"mixer": {"Volume": [[0, 1.0]]}}
                for path, points in spec["mixer"].items():
                    automate(track, track.find(f"DeviceChain/Mixer/{path}"), points)
                continue
            if "track" in spec:
                devices.append(_own(made, render.project, spec))
                devices[-1].set("Id", str(len(devices) - 1))
                for path, points in spec.get("auto", {}).items():
                    automate(track, devices[-1].find(path), points)
                continue
            if spec["device"] not in templates:
                raise PatchError(f"the project's set has no {spec['device']} to copy: use a project whose set has one")
            made_device = device(templates[spec["device"]], spec.get("set", {}))
            made_device.set("Id", str(len(devices)))  # two copies of one device in a chain: Live refuses equal ids
            devices.append(made_device)
            for path, points in spec.get("auto", {}).items():  # a setting drawn as the song goes: [[beat, value]]
                automate(track, made_device.find(path), points)
        made._place(track)
    return made


def run(
    project: Project,
    cases: dict[str, list[dict[str, Any]]],
    out: Path,
    rate: int = 44100,
    inputs: dict[str, np.ndarray] | None = None,
) -> dict[str, Path]:
    """Have Live play every case and answer its files. The set that was in front is in front again afterwards.
    `inputs` gives a case its own sound to play instead of the probe (2 x frames at `rate`); the set is as long as
    the longest of them."""
    from zpkt.ableton_live import config, session
    from zpkt.ableton_live import render as live_render
    from zpkt.ableton_live.app_transport import via_app

    out.mkdir(parents=True, exist_ok=True)
    length = beats(project.tempo, rate)
    longest = max((audio.shape[1] for audio in (inputs or {}).values()), default=0)
    length = max(length, float(math.ceil((longest + rate // 2) / rate * project.tempo / 60.0)))
    render = Render(project, 0.0, length, rate=rate, salt=f"lab-{time.time()}", tail=0.0)  # a probe, not a song
    try:
        made = build(render, cases, out, inputs)
        source = Path(project.data["source"]["als"])
        front, _guessed = session.front_set()
        name = next(n for n in patch_names(source.parent) if n != front)
        made.save(source.parent / f"{name}.als")
        if config.rig().set_path(name).resolve() != (source.parent / f"{name}.als").resolve():
            raise PatchError(f"Live would open another set under the name {name}")
        client = via_app("cli")
        session.open_set(client, name, save_current=bool(front) and not is_patch(front), timeout_s=300.0)
        try:
            live_render.export(
                client,
                out / "x.wav",
                0.0,
                length,
                mode="All Individual Tracks",
                bits=32,
                sample_rate=rate,
                pace="quick",
            )
        finally:
            back = source.stem if not front or is_patch(front) else front
            session.open_set(client, back, save_current=False, timeout_s=300.0)
    finally:
        render.settle()
        for left in render.cache.glob(f"{PROBE}*"):
            left.unlink(missing_ok=True)
    files = {name: out / f"x {name}.wav" for name in cases}
    missing = [name for name, file in files.items() if not file.is_file()]
    if missing:
        raise PatchError(f"Live wrote no file for {', '.join(missing[:5])}")
    return files


def read(file: Path, frames: int) -> np.ndarray:
    import soundfile as sf

    data, _rate = sf.read(file, dtype="float64", always_2d=True)
    audio = np.zeros((2, frames))
    n = min(frames, len(data))
    audio[:, :n] = data[:n].T[:2]
    return audio


def engine(
    chain: list[dict[str, Any]], templates: dict[str, ET.Element], x: np.ndarray, rate: int
) -> np.ndarray | None:
    """The same case by the renderer's own devices (None: one of them is not taken over with these settings)."""
    audio = x
    for spec in chain:
        settings = native.read(device(templates[spec["device"]], spec.get("set", {})))
        if settings is None:
            return None
        audio = native.run(settings, audio, rate)
    return audio


def _db(x: np.ndarray) -> float:
    return float(20.0 * np.log10(max(float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))), 1e-20)))


def report(
    cases: dict[str, list[dict[str, Any]]], files: dict[str, Path], project: Project, rate: int = 44100
) -> list[dict[str, Any]]:
    """Per case: how far the renderer's version is from Live's file, in dB under Live's own level (None: not taken)."""
    render = Render(project, 0.0, beats(project.tempo, rate), rate=rate, tail=0.0)
    templates = _templates(Builder(render, files[next(iter(files))].parent))
    x = probe(render.frames)
    rows = []
    for name, chain in cases.items():
        live = read(files[name], render.frames)
        ours = engine(chain, templates, x, rate)
        level = _db(live)
        if ours is None:
            residual = None
        elif level < -300.0:
            residual = -400.0 if _db(ours) < -300.0 else 0.0  # Live gave silence: so must the renderer
        else:
            residual = round(_db(live - ours) - level, 1)
        rows.append({"case": name, "devices": [spec["device"] for spec in chain], "residual_db": residual})
    return rows
