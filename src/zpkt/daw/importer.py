"""Read an Ableton Live set (.als) into a zpkt.daw project: what plays where, through what, and at what level.

    project = importer.from_als("song_HW003_drums.als", "projects/HW003/daw/drums")

Nothing here opens Live. Each track's and device's XML is kept as a blob, so the parts only Live can render are sent
back to it exactly as they were saved. What the engine cannot yet carry over is written on the track as a flag
(`flags`), never dropped silently: automation, a track delay, a tap from another track's output, a tempo change.
"""

from __future__ import annotations

import copy
import gzip
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

from zpkt.daw import drumrack, host, native
from zpkt.daw.model import MAIN_ID, Project, sha

TRACK_KINDS = {"AudioTrack": "audio", "MidiTrack": "midi", "GroupTrack": "group", "ReturnTrack": "return"}
SHORTEST_FADE_S = 0.004  # Live's default fade at a clip's edge
FADE_RATES = (44100, 48000)
FADE_SIDES = (("edge_in", "fade_in"), ("edge_out", "fade_out"))
FADE_BENDS = ("FadeInCurveSkew", "FadeInCurveSlope", "FadeOutCurveSkew", "FadeOutCurveSlope", "CrossfadeInState")
PASS_DEVICES = ("zpkt loudness", "zpkt listen", "zpkt desk meter")  # zpkt's own Max meters: sound goes through as is
VST3_DIRS = ("/Library/Audio/Plug-Ins/VST3", "~/Library/Audio/Plug-Ins/VST3")
AU_DIRS = ("/Library/Audio/Plug-Ins/Components", "~/Library/Audio/Plug-Ins/Components")
SILENT = 0.0004  # a send at Live's lowest setting sends nothing
BEFORE_TIME = -1e6  # an automation event before the song: the value it starts with


def read_xml(als: str | Path) -> ET.Element:
    raw = Path(als).read_bytes()
    return ET.fromstring(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def _v(elem: ET.Element | None, path: str, default: str = "") -> str:
    found = elem.find(path) if elem is not None else None
    return found.attrib.get("Value", default) if found is not None else default


def _f(elem: ET.Element | None, path: str, default: float = 0.0) -> float:
    try:
        return float(_v(elem, path, str(default)))
    except ValueError:
        return default


def _hex(elem: ET.Element | None) -> bytes:
    return bytes.fromhex(re.sub(r"\s", "", elem.text or "")) if elem is not None else b""


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def find_bundle(name: str, dirs: tuple[str, ...], suffix: str) -> str:
    """The plug-in bundle a device's name means, searched by name in the plug-in folders ("" when none is there)."""
    want = _norm(name)
    for d in dirs:
        root = Path(d).expanduser()
        if root.is_dir():
            for bundle in sorted(root.rglob(f"*{suffix}")):
                if _norm(bundle.stem) == want:
                    return str(bundle)
    return ""


INSTRUMENTS = frozenset(
    [
        "Operator",
        "OriginalSimpler",
        "MultiSampler",
        "UltraAnalog",
        "Collision",
        "LoungeLizard",
        "StringStudio",
        "InstrumentVector",
        "Drift",
        "InstrumentMeld",
        "InstrumentImpulse",
        "DrumCell",
        "InstrumentGroupDevice",
        "DrumGroupDevice",
        "MxDeviceInstrument",
    ]
)


def role(dev: ET.Element) -> str:
    """What a device takes and gives: "instrument" (notes in, sound out), "midi" (notes in, notes out) or
    "audio". Only an audio device can stand on an audio track: Live quits when a set puts an instrument there."""
    if dev.tag in INSTRUMENTS:
        return "instrument"
    if dev.tag.startswith("Midi") or dev.tag == "MxDeviceMidiEffect":
        return "midi"
    if dev.tag in ("PluginDevice", "AuPluginDevice"):
        if (
            _v(dev, "PluginDesc/Vst3PluginInfo/DeviceType") == "1"
            or _v(dev, "PluginDesc/VstPluginInfo/Category") == "2"
        ):
            return "instrument"
        if _v(dev, "PluginDesc/AuPluginInfo/ComponentType") in ("1635085685", "aumu"):
            return "instrument"
    return "audio"


def _automated(track: ET.Element) -> dict[str, list[list[Any]]]:
    """The track's automation targets that have a real envelope (more than a starting value), by id: the envelope's
    points as [beat, value, kind of event]. A switch's value is a bool; the point before the song says what the
    value is until the first point in it."""
    found: dict[str, list[list[Any]]] = {}
    for env in track.findall("AutomationEnvelopes/Envelopes/AutomationEnvelope"):
        events = env.find("Automation/Events")
        points = []
        for e in events if events is not None else []:
            raw = e.attrib.get("Value", "0")
            value: Any = raw == "true" if raw in ("true", "false") else float(raw)
            points.append([float(e.attrib.get("Time", "0")), value, e.tag])
        if len(points) > 1 or any(p[0] > BEFORE_TIME for p in points):
            found[_v(env, "EnvelopeTarget/PointeeId")] = points
    return found


def clip_moves(clip: ET.Element) -> bool:
    """Does the clip hold an envelope that moves something (more than one value in it)?"""
    for env in clip.findall("Envelopes/Envelopes/ClipEnvelope"):
        events = env.find("Automation/Events")
        if len({e.attrib.get("Value") for e in (events if events is not None else [])}) > 1:
            return True
    return False


def _settle(track: ET.Element) -> None:
    """An envelope that never moves changes nothing but what the setting is: the setting takes the envelope's value
    (Live plays that, whatever the setting itself says) and the envelope is gone. A plug-in's parameter keeps its
    envelope unless the two agree: its sound is in its saved state, which the engine cannot set from a number."""
    holders = {}
    for holder in track.iter():
        target = holder.find("AutomationTarget")
        if target is not None:
            holders[target.attrib.get("Id")] = holder
    envelopes = track.find("AutomationEnvelopes/Envelopes")
    for env in list(envelopes) if envelopes is not None else []:
        events = env.find("Automation/Events")
        values = {e.attrib.get("Value", "0") for e in events} if events is not None else set()
        setting = holders.get(_v(env, "EnvelopeTarget/PointeeId"))
        manual = setting.find("Manual") if setting is not None else None
        if len(values) != 1 or setting is None or manual is None:
            continue
        (value,) = values
        if setting.tag == "ParameterValue" and manual.attrib.get("Value") != value:
            try:
                same = abs(float(manual.attrib.get("Value", "nan")) - float(value)) < 1e-9
            except ValueError:
                same = False
            if not same:
                continue
        manual.set("Value", value)
        assert envelopes is not None
        envelopes.remove(env)


def _moves(dev: ET.Element, automated: dict[str, list[list[Any]]]) -> list[dict[str, Any]]:
    """The device's own envelopes: where the parameter is in the device's XML (None when the place is not one of a
    kind, as inside a rack's chains), its points, and whether it only ever jumps (a switch or a choice, or a
    number that never changes), which is what the engine can follow in its own devices."""
    parents = {child: parent for parent in dev.iter() for child in parent}
    out = []
    for elem in dev.iter():
        target = elem.find("AutomationTarget")
        points = automated.get(target.attrib["Id"]) if target is not None else None
        if points is None:
            continue
        tags, at = [], elem
        while at is not dev:
            tags.append(at.tag)
            at = parents[at]
        path = "/".join(reversed(tags))
        jumps = all(p[2] != "FloatEvent" for p in points) or len({p[1] for p in points}) == 1
        move: dict[str, Any] = {
            "path": path if path and dev.findall(path) == [elem] else None,
            "events": [p[:2] for p in points],
            "step": jumps,
        }
        holder = parents.get(elem)
        if elem.tag == "ParameterValue" and holder is not None and holder.tag == "PluginFloatParameter":
            # A plug-in's parameter: its number (VST2) or id (VST3), and the scale the envelope's values are on
            # (the plug-in's own: 0 to 1 for most, -1 to 1 or 0.2 to 5 for some VST3 ones).
            move["param"] = int(_v(holder, "ParameterId", "-1"))
            move["range"] = [_f(holder, "LastUserRange/First", 0.0), _f(holder, "LastUserRange/Last", 1.0)]
        out.append(move)
    return out


def _targets(elem: ET.Element) -> set[str]:
    return {e.attrib["Id"] for e in elem.iter("AutomationTarget")}


def stable(xml: bytes) -> str:
    """A print of a track's or a device's XML that stays the same when Live saves the set again. Live gives new
    numbers to presets and file references on every save, counts takes and notes what was last selected; none of
    that is sound, and a fingerprint made of it would throw the cache away each time the set is saved."""
    xml = re.sub(rb' Id="-?\d+"', b"", xml)
    xml = re.sub(rb'<(TakeCounter|LastSelected\w+) Value="-?\d+"', rb"<\1", xml)  # counters and what was last clicked
    xml = re.sub(rb"\s+", b"", xml)
    # A plug-in that keeps its state as a zip (Kilohearts) zips it anew on every save: the same bytes, another time
    # of day in each zip header (the local one, 504B0304, and the directory's, 504B0102).
    xml = re.sub(rb"(504B0304[0-9A-F]{12}|504B0102[0-9A-F]{16})[0-9A-F]{8}", rb"\g<1>00000000", xml)
    return sha(xml)


def role_of(project: Project, device: dict[str, Any]) -> str:
    """`role` of a project's device (projects imported before the role was kept read it from the device's XML)."""
    return device.get("role") or role(ET.fromstring(project.blob(device["xml"])))


def _followed(
    out: dict[str, Any], dev: ET.Element, moves: list[dict[str, Any]], ours: bool, tempo: float = 120.0
) -> None:
    """What a device's envelopes do, for the engine: `switch` (the device's own switch as the song goes), `moves`
    (its other settings) and `followed` when the engine plays all of it (native.run_device, host.run_chain): a
    plug-in with nothing but its switch drawn, or with envelopes on parameters that `host.follows` takes and no
    switch; a device of Live's in our version with what `native.follows` takes."""
    # What the automation does is part of what the device is: a redrawn envelope is another sound.
    out["automation"] = moves
    out["print"] = sha((out["print"] + json.dumps(moves, sort_keys=True)).encode())
    switch = [m for m in moves if m["path"] == "On"]
    rest = [m for m in moves if m["path"] != "On"]
    if switch:
        out["on"] = True  # at some point of the song
    hosted = out["kind"] in ("vst2", "vst3") and not switch and host.follows(out, rest)  # a plug-in's parameters
    if (not rest and (ours or out["kind"] != "live")) or (
        rest and ((ours and native.follows(dev, rest, tempo)) or hosted)
    ):
        out["followed"] = True
        if switch:
            out["switch"] = switch[0]["events"]
        if rest:
            out["moves"] = rest


def _device(project: Project, dev: ET.Element, index: int, automated: dict[str, list[list[Any]]]) -> dict[str, Any]:
    xml = ET.tostring(dev)
    out: dict[str, Any] = {
        "kind": "live",
        "tag": dev.tag,
        "name": _v(dev, "UserName") or dev.tag,
        "on": _v(dev, "On/Manual", "true") == "true",
        "index": index,
        "xml": project.put(xml),
        "print": stable(xml),
        "automated": bool(_targets(dev) & automated.keys()),
        "role": role(dev),
    }
    vst2, vst3, au = dev.find("PluginDesc/VstPluginInfo"), dev.find("PluginDesc/Vst3PluginInfo"), None
    if dev.tag == "AuPluginDevice":
        au = dev.find("PluginDesc/AuPluginInfo")
    if vst2 is not None:
        preset = vst2.find("Preset/VstPreset")
        kind = int(_v(preset, "Type", "0")).to_bytes(4, "big").decode("latin1")
        out.update(
            kind="vst2",
            name=_v(vst2, "PlugName"),
            path=_v(vst2, "Path"),
            state=project.put(_hex(preset.find("Buffer") if preset is not None else None)),
            state_kind=kind,
            program=int(_v(preset, "ProgramNumber", "0")),
        )
    elif vst3 is not None:
        preset = vst3.find("Preset/Vst3Preset")
        name = _v(vst3, "Name")
        out.update(
            kind="vst3",
            name=name,
            path=find_bundle(name, VST3_DIRS, ".vst3"),
            state=project.put(_hex(preset.find("ProcessorState") if preset is not None else None)),
            controller=project.put(_hex(preset.find("ControllerState") if preset is not None else None)),
        )
    elif au is not None:
        preset = au.find("Preset/AuPreset")
        name = _v(au, "Name")
        out.update(
            kind="au",
            name=name,
            path=find_bundle(name, AU_DIRS, ".component"),
            state=project.put(_hex(preset.find("Buffer") if preset is not None else None)),
        )
    elif dev.tag.startswith("MxDevice"):
        patch = Path(_v(dev, "SourceContext/Value/BranchSourceContext/OriginalFileRef/FileRef/Path") or "").stem
        patch = patch or Path(next((p.attrib["Value"] for p in dev.iter("Path") if p.attrib.get("Value")), "")).stem
        out["name"] = patch or out["name"]
        if patch in PASS_DEVICES:
            out["kind"] = "pass"
    if out["kind"] in ("vst2", "vst3", "au") and not out.get("path"):
        out["kind"], out["missing"] = "live", True  # not installed where we look: Live still knows where it is
    elif out["kind"] in ("vst2", "vst3", "au") and out["automated"]:
        moves = _moves(dev, automated)
        if moves:
            _followed(out, dev, moves, False, project.tempo)
    elif out["kind"] == "live":
        moves = _moves(dev, automated) if out["automated"] else []
        settings = native.read(dev)  # a device of Live's the engine has its own version of, as it is set here
        if settings is not None:
            out["native"] = settings
        if moves:
            _followed(out, dev, moves, settings is not None and dev.tag != "DrumGroupDevice", project.tempo)
        else:
            out["automated"] = False
        if dev.tag == "DrumGroupDevice":  # its pads' devices are devices of the project too (index: 1, 2... a pad)
            inner: list[tuple[ET.Element, dict[str, Any]]] = []

            def describe(elem: ET.Element, i: int) -> dict[str, Any]:
                inner.append((elem, _device(project, elem, i, automated)))
                return inner[-1][1]

            rack = drumrack.read(dev, describe, automated)
            if rack is not None:
                out["rack"] = rack
                # Envelopes inside the rack: ours when each is a pad's switch (drumrack plays it) or sits in a
                # pad's device that the engine follows.
                ours = set(drumrack.switches(dev))
                for elem, described in inner:
                    if not described["automated"] or described.get("followed"):
                        ours |= _targets(elem)
                if out["automated"] and (_targets(dev) & automated.keys()) <= ours:
                    out["followed"] = True
    if out["kind"] == "live":
        for side in dev.iter("SideChain"):
            target = _v(side, "RoutedInput/Routable/Target")
            hit = re.match(r"AudioIn/Track\.(\d+)/(\w+)", target)
            if hit and _v(side, "OnOff/Manual") == "true":
                out["key"] = {"track": int(hit.group(1)), "tap": hit.group(2)}
    return out


def whole_samples(seconds: float) -> bool:
    """Is a drawn fade of this length a whole number of samples long at a rate we render at? Then Live's own
    rounding decides whether it is one sample shorter (0.1 s is 4409 samples at 44.1 kHz, 0.02 s is 882), and
    the engine cannot say which: such a clip stays Live's."""
    return any(abs(seconds * rate - round(seconds * rate)) < 1e-3 for rate in FADE_RATES)


def _audio_clip(clip: ET.Element) -> dict[str, Any]:
    warped = _v(clip, "IsWarped") == "true"
    out = {
        "kind": "audio",
        "name": _v(clip, "Name"),
        "start": float(clip.attrib["Time"]),
        "end": _f(clip, "CurrentEnd"),
        "file": _v(clip, "SampleRef/FileRef/Path"),
        "warped": warped,
        "mode": int(_v(clip, "WarpMode", "0")),
        "from_s": _f(clip, "Loop/LoopStart"),
        "to_s": _f(clip, "Loop/LoopEnd"),
        "gain": _f(clip, "SampleVolume", 1.0),
        "pitch": _f(clip, "PitchCoarse") + _f(clip, "PitchFine") / 100.0,
        "fade_in": _f(clip, "Fades/FadeInLength"),
        "fade_out": _f(clip, "Fades/FadeOutLength"),
        "edge_in": _v(clip, "Fades/IsDefaultFadeIn", "true") == "true",
        "edge_out": _v(clip, "Fades/IsDefaultFadeOut", "true") == "true",
        "off": _v(clip, "Disabled") == "true",
    }
    envelopes = clip.find("Envelopes/Envelopes")
    # Two kinds of edge are measured: Live's default one (4 ms), and a fade drawn on an unwarped clip with the
    # curve left as it comes (its length is in seconds). With a fade dragged to nothing Live does something else
    # again (a 1 ms fade after the clip's end, a crossfade after a seam instead of before it), and a bent curve
    # is not measured.
    straight = all(_f(clip, f"Fades/{name}") == 0 for name in FADE_BENDS) and _v(clip, "Fade", "true") == "true"
    sides: tuple[tuple[bool, float], ...] = (
        (bool(out["edge_in"]), float(out["fade_in"])),  # type: ignore[arg-type]
        (bool(out["edge_out"]), float(out["fade_out"])),  # type: ignore[arg-type]
    )
    edges = all(
        length == 0 if default else length > 0 and straight and not whole_samples(length) for default, length in sides
    )
    out["fades"] = _v(clip, "Fade", "true") == "true"
    exact = bool(
        not warped
        and out["fades"]
        and out["pitch"] == 0
        and edges
        and (envelopes is None or len(envelopes) == 0)
        and Path(str(out["file"])).suffix
    )
    # What else the engine plays (render.free_clip), close to Live but not to the sample: a clip at another pitch
    # (Live runs through the file that much faster), a clip with its fades switched off (it starts at once and
    # fades for a millisecond after its end), and a warped clip in Beats or Re-Pitch mode whose markers lie on one
    # line (`bpm`: the importer keeps it only when that is the song's tempo, so nothing is stretched), looped or not.
    marks = [(float(m.attrib["SecTime"]), float(m.attrib["BeatTime"])) for m in clip.findall("WarpMarkers/WarpMarker")]
    rates = [(b1 - b0) / (s1 - s0) * 60.0 for (s0, b0), (s1, b1) in pairwise(marks) if s1 > s0]
    steady = bool(rates) and max(rates) - min(rates) < 1e-6 * max(rates)
    out["loop"] = warped and _v(clip, "Loop/LoopOn") == "true"
    out["rel"] = _f(clip, "Loop/StartRelative")
    out["bpm"] = rates[0] if warped and steady else None
    out["at_s"] = marks[0][0] - marks[0][1] * 60.0 / rates[0] if warped and steady else 0.0  # the file's time at beat 0
    hard = not out["fades"] and out["fade_in"] == 0 and out["fade_out"] == 0
    out["free"] = bool(
        not exact
        and (edges or hard)
        and (envelopes is None or len(envelopes) == 0)
        and Path(str(out["file"])).suffix
        and (not warped or (steady and out["mode"] in (0, 3) and out["pitch"] == 0))
    )
    # A warped clip that is stretched or moved in pitch is Live's own (its warp modes): what `substitute.stretched`
    # needs to know to play it with a stretcher of ours instead.
    out["stretchable"] = bool(
        not out["free"]
        and not exact
        and warped
        and steady
        and (edges or hard)
        and (envelopes is None or len(envelopes) == 0)
        and Path(str(out["file"])).suffix
    )
    out["plain"] = exact or out["free"]
    return out


def _midi_clip(clip: ET.Element) -> dict[str, Any]:
    notes = []
    for key in clip.findall("Notes/KeyTracks/KeyTrack"):
        pitch = int(_v(key, "MidiKey", "60"))
        for n in key.findall("Notes/MidiNoteEvent"):
            if n.attrib.get("IsEnabled", "true") == "true":
                notes.append([pitch, float(n.attrib["Time"]), float(n.attrib["Duration"]), float(n.attrib["Velocity"])])
    return {
        "kind": "midi",
        "name": _v(clip, "Name"),
        "start": float(clip.attrib["Time"]),
        "end": _f(clip, "CurrentEnd"),
        "loop_start": _f(clip, "Loop/LoopStart"),
        "loop_end": _f(clip, "Loop/LoopEnd"),
        "start_rel": _f(clip, "Loop/StartRelative"),
        "loop_on": _v(clip, "Loop/LoopOn") == "true",
        "off": _v(clip, "Disabled") == "true",
        "notes": sorted(notes, key=lambda n: (n[1], n[0])),
    }


def _out(track: ET.Element) -> str:
    target = _v(track, "DeviceChain/AudioOutputRouting/Target")
    hit = re.match(r"AudioOut/Track\.(\d+)/TrackIn", target)
    if hit:
        return f"track:{hit.group(1)}"
    return {"AudioOut/Main": "main", "AudioOut/GroupTrack": "group"}.get(target, "none")


def _bare(track: ET.Element) -> ET.Element:
    """The track without its devices. Each device has a print of its own, and a device that is off or only measures
    is no part of the sound: one of them (a meter that zips its state with the time of day) would otherwise change
    the track's print on every save."""
    bare = copy.deepcopy(track)
    devices = bare.find("DeviceChain/DeviceChain/Devices")
    for dev in list(devices) if devices is not None else []:
        devices.remove(dev)  # type: ignore[union-attr]
    return bare


def mixer_as_saved(project: Project, track: dict[str, Any]) -> dict[str, Any]:
    """The track's fader and balance as the set has them, before any edit, and which of the two are automated:
    {"volume", "pan", "automated": ["volume"]}."""
    elem = ET.fromstring(project.blob(track["xml"]))
    mixer, moved = elem.find("DeviceChain/Mixer"), _automated(elem)
    parts = {"volume": mixer.find("Volume"), "pan": mixer.find("Pan")} if mixer is not None else {}
    return {
        "volume": _f(mixer, "Volume/Manual", 1.0),
        "pan": _f(mixer, "Pan/Manual", 0.0),
        "automated": [name for name, part in parts.items() if part is not None and _targets(part) & moved.keys()],
    }


def _track(project: Project, elem: ET.Element, kind: str, pre: Sequence[bool] = ()) -> dict[str, Any]:
    """`pre`: which returns take what is sent to them before the sender's fader (the set's "Pre" buttons)."""
    chain = elem.find("DeviceChain")
    mixer = chain.find("Mixer") if chain is not None else None
    _settle(elem)
    automated = _automated(elem)
    flags = []
    devices = [
        _device(project, d, i, automated) for i, d in enumerate(elem.findall("DeviceChain/DeviceChain/Devices/*"))
    ]
    clips: list[dict[str, Any]] = []
    enveloped = False
    for c in elem.findall("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip"):
        clips.append(_audio_clip(c))
        enveloped |= not clips[-1]["off"] and clip_moves(c)
    for c in elem.findall("DeviceChain/MainSequencer/ClipTimeable/ArrangerAutomation/Events/MidiClip"):
        clips.append(_midi_clip(c))
        enveloped |= not clips[-1]["off"] and clip_moves(c)
    if enveloped:
        # An envelope inside a clip (pitch bend, a MIDI controller, a device's setting or the mixer, moved while
        # the clip plays): the engine plays none of them, so the track is Live's, as one stem.
        flags.append("clip envelopes")
    clips = [c for c in clips if not c.pop("off")]
    for one in clips:  # shorter than its two fades: Live shortens the fades by rules that are not measured
        if one["kind"] != "audio":
            continue
        fades = sum(SHORTEST_FADE_S if one[edge] else one[fade] for edge, fade in FADE_SIDES)
        if (one["end"] - one["start"]) * 60.0 / project.tempo < max(fades, 2 * SHORTEST_FADE_S):
            one["plain"] = False
        if one.get("free") and one["warped"] and abs(one["bpm"] - project.tempo) > 1e-6 * project.tempo:
            one["plain"] = one["free"] = False  # stretched: Live's own warping, which the engine does not copy
            one["stretchable"] = True
    moves: dict[str, list[list[Any]]] = {}
    send_moves: dict[str, list[list[Any]]] = {}
    if mixer is not None and _targets(mixer) & automated.keys():
        # The fader, the balance and the track's switch are the engine's (native.mixer_gains), and so is a send to
        # a return that is not set to "Pre" (native.send_gains); an envelope on anything else in the mixer (the
        # main's tempo, a return's own send) leaves the track to Live.
        ids = {}
        for name, path in (("volume", "Volume"), ("pan", "Pan"), ("on", "Speaker")):
            target = mixer.find(f"{path}/AutomationTarget")
            if target is not None and target.attrib["Id"] in automated:
                ids[target.attrib["Id"]] = name
        sent = {}
        for index, holder in enumerate(mixer.findall("Sends/TrackSendHolder")):
            target = holder.find("Send/AutomationTarget")
            before = index < len(pre) and pre[index]
            if (
                target is not None
                and target.attrib["Id"] in automated
                and kind not in ("main", "return")
                and not before
            ):
                sent[target.attrib["Id"]] = str(index)
        if kind == "main" or (_targets(mixer) & automated.keys()) - ids.keys() - sent.keys():
            flags.append("mixer automation")
        else:
            moves = {name: [p[:2] for p in automated[ident]] for ident, name in ids.items()}
            send_moves = {index: [p[:2] for p in automated[ident]] for ident, index in sent.items()}
    if _f(elem, "TrackDelay/Value") != 0:
        flags.append("track delay")
    if re.match(r"AudioIn/Track\.", _v(chain, "AudioInputRouting/Target")) and clips == [] and kind == "audio":
        tap = _v(chain, "AudioInputRouting/Target")
        if not tap.endswith("/TrackIn") and _v(chain, "MainSequencer/MonitoringEnum") != "2":
            flags.append(f"takes its input from {tap}")
    if _v(elem, "Freeze") == "true":
        flags.append("frozen")
    return {
        "id": int(elem.attrib.get("Id", "-1")),
        "name": _v(elem, "Name/EffectiveName"),
        "kind": kind,
        "group": int(_v(elem, "TrackGroupId", "-1")),
        "out": "none" if kind == "main" else _out(elem),
        "volume": _f(mixer, "Volume/Manual", 1.0),
        "pan": _f(mixer, "Pan/Manual", 0.0),
        "on": _v(mixer, "Speaker/Manual", "true") == "true" or "on" in moves,
        **({"moves": moves} if moves else {}),
        **({"send_moves": send_moves} if send_moves else {}),  # the number of the return -> its send's envelope
        "sends": [0.0 if (g := _f(s, "Send/Manual")) < SILENT else g for s in (mixer.findall("Sends/TrackSendHolder"))]
        if mixer is not None
        else [],
        "clips": sorted(clips, key=lambda c: c["start"]),
        "devices": devices,
        "xml": project.put(ET.tostring(elem)),
        "print": stable(ET.tostring(_bare(elem))),
        "flags": flags,
    }


def from_als(als: str | Path, folder: str | Path, name: str | None = None) -> Project:
    """Make (or remake) the project in `folder` from the set file. The cache of an earlier import is kept."""
    als = Path(als)
    root = read_xml(als)
    live = root.find("LiveSet")
    if live is None:
        raise ValueError(f"{als} is not a Live set")
    main = live.find("MainTrack")
    tempo = _f(main, "DeviceChain/Mixer/Tempo/Manual", 120.0)
    project = Project.new(folder, name or als.stem, tempo)
    # A return set to "Pre" takes what is sent to it before the sender's fader and balance.
    before = [e.get("Value") == "true" for e in live.findall("SendsPre/SendPreBool")]
    tracks = [_track(project, t, TRACK_KINDS[t.tag], before) for t in live.findall("Tracks/*") if t.tag in TRACK_KINDS]
    for index, ret in enumerate(t for t in tracks if t["kind"] == "return"):
        ret["pre"] = index < len(before) and before[index]
    if main is not None:
        main_track = _track(project, main, "main")
        main_track["id"], main_track["name"] = MAIN_ID, "Main"
        # Main's mixer also holds the tempo and the time signature: they are not the fader's automation.
        moved = _automated(main)
        tempo_target = main.find("DeviceChain/Mixer/Tempo/AutomationTarget")
        tempo_id = tempo_target.attrib["Id"] if tempo_target is not None else ""
        mixer = main.find("DeviceChain/Mixer")
        mixer_ids = (_targets(mixer) if mixer is not None else set()) - {tempo_id} - _time_signature_targets(main)
        flags = [f for f in main_track["flags"] if f != "mixer automation"]
        if tempo_id in moved:
            flags.append("tempo automation")
        named = {}
        for name, path in (("volume", "Volume"), ("pan", "Pan")):
            target = mixer.find(f"{path}/AutomationTarget") if mixer is not None else None
            if target is not None and target.attrib["Id"] in moved:
                named[target.attrib["Id"]] = name
        if (mixer_ids & moved.keys()) - named.keys():
            flags.append("mixer automation")
        elif named:  # the main's own fader and balance: the engine's (native.mixer_gains)
            main_track["moves"] = {name: [p[:2] for p in moved[ident]] for ident, name in named.items()}
        main_track["flags"] = flags
        tracks.append(main_track)
    project.data["tracks"] = tracks
    project.data["source"] = {
        "als": str(als.resolve()),
        "sha": sha(als.read_bytes()),
        "creator": root.attrib.get("Creator", ""),
        "next_id": int(_v(live, "NextPointeeId", "0")),
    }
    project.save()
    return project


def _time_signature_targets(main: ET.Element) -> set[str]:
    return {e.attrib["Id"] for sig in main.iter("TimeSignature") for e in sig.iter("AutomationTarget")}
