"""New parts of a project, made from the command line: a track, and a device on a track.

    +track Hats2 audio                         an audio track, in front of the returns, playing into the main
    +track Lead midi after=Bass out=Drums bus  a MIDI track right after Bass that plays into the track Drums bus
    Lead/+device from=Bass/2                   a copy of Bass's device 2 (its place or its name) at the chain's end
    Lead/+device utility gain=-6dB width=0.5   a Utility of Live's, in the renderer's own version (zpkt.daw.native)
    Lead/+device eq hp=80 bell=1000,-3,2       an EQ Eight: hp, hp48, ls, bell, notch, hs, lp, lp48 = Hz[,dB[,Q]]
    Lead/+device eq bell=300,-4 beats=128-192  the same, heard in these beats only
    Lead/+device comp threshold=-18dB ratio=4  a Compressor: also attack=10 release=80 (ms) knee=6 gain=3dB wet=0.5 peak=on
    Lead/+device drive drive=9dB out=-6dB      a Saturator: also type=soft (or analog, hard: a clipper) wet=0.5. Only Rust plays it
    Lead/+device ... at=0                      at a place in the chain (0 is the top) instead of its end

`after=` works as in Live: the new track joins the group of the track it stands behind. `out=` names the track it
plays into: a group (it becomes a member), any other track, or `main`.

Every device made here comes with the XML Live loads it from (a blob, as an imported device has): a copy keeps its
own, a Utility or an EQ Eight is the set's own first one (or the model that comes with the package, Live 12) with
the settings written in, and what the renderer plays is read back from that XML by the importer. So the renderer and a
set written from the project (`zpkt daw export-set`) hold the same device. Only a device the renderer can run itself
is added: a hosted plug-in, or one of Live's that it has its own version of.
"""

from __future__ import annotations

import copy
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from zpkt.daw import importer, native, plan
from zpkt.daw.model import Device, Move, Project, ProjectError, Track, TrackKind, sha

TRACK = re.compile(r"^\+track\s+(?P<name>.+?)\s+(?P<kind>audio|midi)(?P<rest>(?:\s+(?:after|out)=.*)?)$")
DEVICE = re.compile(r"^(?P<track>.+?)/\+device\s+(?P<rest>.+)$")
BEATS = re.compile(r"(?:^|\s)beats=(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)(?=\s|$)")
FADE_S = 0.02  # an EQ for some beats comes and goes in this time, so that nothing clicks
ADDED_FROM = 5000  # the first number of a device made here: no chain of a set is that long
BANDS = {"hp48": 0, "hp": 1, "ls": 2, "bell": 3, "notch": 4, "hs": 5, "lp": 6, "lp48": 7}
COMP_OFF = ("AutoReleaseControlOnOff", "SideListen", "Live8LegacyMode", "SideChain/OnOff", "SideChainEq_On")
CURVES = {"analog": 0, "soft": 1, "hard": 5}  # Live's Analog Clip, Soft Sine and Digital Clip
COMP_KEY = "SideChain/RoutedInput/Routable/Target"
MODELS = Path(__file__).with_name("static") / "devices.xml"


def is_part(line: str) -> bool:
    return bool(TRACK.match(line) or DEVICE.match(line))


def _options(rest: str, names: Sequence[str]) -> dict[str, str]:
    """`after=Bass out=Drums bus` as {"after": "Bass", "out": "Drums bus"}: a value runs to the next option."""
    keys = "|".join(names)
    return {
        hit["key"]: hit["value"].strip()
        for hit in re.finditer(rf"(?P<key>{keys})=(?P<value>.*?)(?=\s+(?:{keys})=|$)", rest.strip())
    }


def _named(project: Project, line: str, name: str) -> Track:
    found = next((t for t in project.data["tracks"] if t["name"] == name), None)
    if found is None:
        raise ProjectError(f"{line!r}: no track {name!r}")
    return found


def _family(project: Project, track: Track) -> list[Track]:
    """The track and, for a group, everything in it (members of members too), as they stand in the project."""
    out, ids = [track], {track["id"]}
    for t in project.data["tracks"]:
        if t["group"] in ids and t["kind"] not in ("main", "return"):
            out.append(t)
            ids.add(t["id"])
    return out


def add_track(project: Project, line: str) -> Track:
    """`+track NAME audio|midi [after=TRACK] [out=TRACK|main]`: the new track, put into the project."""
    hit = TRACK.match(line)
    if not hit:
        raise ProjectError(f"{line!r}: write +track <name> audio|midi [after=<track>] [out=<track>|main]")
    name = hit["name"].strip()
    kind: TrackKind = "midi" if hit["kind"] == "midi" else "audio"
    tracks = project.data["tracks"]
    if any(t["name"] == name for t in tracks):
        raise ProjectError(f"{line!r}: there is a track {name!r} already")
    asked = _options(hit["rest"], ("after", "out"))
    after = _named(project, line, asked["after"]) if "after" in asked else None
    if after is not None and after["kind"] in ("return", "main"):
        raise ProjectError(f"{line!r}: a track cannot stand behind {after['name']}: the returns and the main come last")
    group, out = (after["group"], "group") if after is not None and after["group"] != -1 else (-1, "main")
    if after is not None and group != -1:
        out = "group"
    target = asked.get("out", "")
    if target and target.lower() != "main":
        into = _named(project, line, target)
        if into["kind"] == "main":
            out = "main"
        elif into["kind"] == "return":
            raise ProjectError(f"{line!r}: a track plays into a return by its send, not by its output")
        elif into["kind"] == "group":
            if after is not None and after not in _family(project, into):
                after = None  # a member stands among the group's members: behind the last of them
            after = after if after is not None and after is not into else _family(project, into)[-1]
            group, out = into["id"], "group"
        else:
            out = f"track:{into['id']}"
    elif target:
        out = "main"
    if after is not None and after["kind"] == "group" and group != after["id"]:
        after = _family(project, after)[-1]  # behind a group is behind all of it
    if after is None:  # in front of the returns and the main
        at = next((i for i, t in enumerate(tracks) if t["kind"] in ("return", "main")), len(tracks))
    else:
        at = tracks.index(after) + 1
    new: Track = {
        "id": max([t["id"] for t in tracks] + [0]) + 1,
        "name": name,
        "kind": kind,
        "group": group,
        "out": out,
        "volume": 1.0,
        "pan": 0.0,
        "on": True,
        "sends": [0.0] * sum(t["kind"] == "return" for t in tracks),
        "clips": [],
        "devices": [],
        "xml": "",  # no track of Live's stands behind it: a set written from the project makes one
        "print": sha(f"a new {kind} track".encode()),
        "flags": [],
        "added": True,
        "clips_edited": True,  # whatever it will hold, the set does not
    }
    tracks.insert(at, new)
    return new


# ---- devices ---------------------------------------------------------------------------------------------------------


def _put(dev: ET.Element, path: str, value: object) -> None:
    found = dev.find(path)
    if found is None:
        raise ProjectError(f"the model of {dev.tag} has no {path}")
    manual = found.find("Manual")
    text = str(value).lower() if isinstance(value, bool) else repr(value) if isinstance(value, float) else str(value)
    (manual if manual is not None else found).set("Value", text)


def _model(project: Project, tag: str) -> ET.Element:
    """A device of this kind to write settings into: the project's own first one (its set's version of Live), or
    the one that comes with the package."""
    for track in project.data["tracks"]:
        for device in track["devices"]:
            known = device.get("native") is not None or tag == "Saturator"  # that one is played by a stand-in
            if device.get("tag") == tag and known and not device.get("automated"):
                try:
                    return ET.fromstring(project.blob(device["xml"]))
                except (ProjectError, ET.ParseError):
                    continue
    found = ET.parse(MODELS).getroot().find(tag)
    if found is None:
        raise ProjectError(f"no track of this song has a {tag} to take as a model, and none comes with zpkt")
    return copy.deepcopy(found)


def _write(dev: ET.Element, settings: dict[str, Any]) -> None:
    """The settings `native.read` gives, written into a device of Live's (the other way round)."""
    _put(dev, "On", True)
    if dev.tag == "StereoGain":
        for path, key in (
            ("DcFilter", "dc"), ("PhaseInvertL", "invert_l"), ("PhaseInvertR", "invert_r"), ("ChannelMode", "channels"),
            ("StereoWidth", "width"), ("MidSideBalanceOn", "ms_on"), ("MidSideBalance", "ms"), ("Mono", "mono"),
            ("BassMono", "bass_mono"), ("BassMonoFrequency", "bass_freq"), ("Balance", "balance"), ("Gain", "gain"),
            ("Mute", "mute"),
        ):  # fmt: skip
            _put(dev, path, settings[key])
        if dev.find("LegacyMode") is not None:
            _put(dev, "LegacyMode", False)
        return
    if dev.tag == "Compressor2":
        for path, key in (
            ("Threshold", "threshold"), ("Ratio", "ratio"), ("Attack", "attack"), ("Release", "release"), ("Knee", "knee"),
            ("LookAhead", "look"), ("Gain", "gain"), ("GainCompensation", "makeup"), ("DryWet", "wet"),
        ):  # fmt: skip
            _put(dev, path, settings[key])
        _put(dev, "Model", 0 if settings["peak"] else 1)
        _put(dev, "LogEnvelope", True)
        for path in COMP_OFF:  # the model may listen to another track, or to a part of the sound
            if dev.find(path) is not None:
                _put(dev, path, False)
        if dev.find(COMP_KEY) is not None:
            _put(dev, COMP_KEY, "AudioIn/None")
        return
    if dev.tag == "Saturator":
        for path, key in (("Type", "type"), ("PreDrive", "drive"), ("PostDrive", "out"), ("DryWet", "wet")):
            _put(dev, path, settings[key])
        _put(dev, "Oversampling", True)
        clip = dev.find("PostClip/Manual")  # a switch once, and a choice of three since
        _put(dev, "PostClip", False if clip is not None and clip.get("Value") in ("true", "false") else 0)
        for path in ("ColorOn", "PreDcFilter"):
            _put(dev, path, False)
        return
    for path, key in (
        ("Mode", "channels"), ("Scale", "scale"), ("GlobalGain", "gain_db"), ("AdaptiveQ", "adaptive"),
        ("AdaptiveQFactor", "factor"), ("AdaptiveQAffectsShelves", "shelves"), ("Live8ShelfScaleLegacyMode", "legacy"),
    ):  # fmt: skip
        _put(dev, path, settings[key])
    _put(dev, "Precision", 0)
    for side, bands in (("ParameterA", settings["bands"]), ("ParameterB", settings["bands_b"])):
        for i in range(8):
            at = f"Bands.{i}/{side}"
            _put(dev, f"{at}/IsOn", i < len(bands))
            if i < len(bands):
                _put(dev, f"{at}/Mode", int(bands[i]["mode"]))
                for path, key in (("Freq", "freq"), ("Gain", "gain"), ("Q", "q")):
                    _put(dev, f"{at}/{path}", float(bands[i][key]))


def _within(line: str, what: str, value: float, low: float, high: float) -> float:
    if not low <= value <= high:
        raise ProjectError(f"{line!r}: {what} is {value:g}, and Live's goes from {low:g} to {high:g}")
    return float(value)


def _utility(line: str, words: Sequence[str]) -> dict[str, Any]:
    from zpkt.daw.edits import _gain, _switch

    settings: dict[str, Any] = {
        "device": "StereoGain", "dc": False, "invert_l": False, "invert_r": False, "channels": 1, "width": 1.0,
        "ms_on": False, "ms": 1.0, "mono": False, "bass_mono": False, "bass_freq": 120.0, "balance": 0.0, "gain": 1.0,
        "mute": False,
    }  # fmt: skip
    for word in words:
        key, eq, value = word.partition("=")
        try:
            if key == "gain" and eq:
                settings["gain"] = _within(line, "the gain", _gain(value), 0.0, 10.0 ** (35.0 / 20.0))
            elif key in ("width", "balance") and eq:
                low, high = (0.0, 4.0) if key == "width" else (-1.0, 1.0)
                settings[key] = _within(line, f"the {key}", float(value), low, high)
            elif key in ("mono", "mute", "dc") and eq:
                settings[key] = _switch(value)
            else:
                raise ValueError
        except ValueError:
            raise ProjectError(
                f"{line!r}: {word!r} is not a setting of a Utility here: gain=-6dB width=0.5 balance=-0.3 mono=on "
                "mute=on dc=on"
            ) from None
    return settings


def _comp(line: str, words: Sequence[str]) -> dict[str, Any]:
    from zpkt.daw.edits import _gain, _switch

    settings: dict[str, Any] = {
        "device": "Compressor2", "threshold": 1.0, "ratio": 4.0, "attack": 1.0, "release": 30.0, "knee": 6.0, "peak": False,
        "look": 0, "gain": 0.0, "makeup": False, "wet": 1.0, "key_cut": None,
    }  # fmt: skip
    ranges = {"ratio": (1.0, 100.0), "attack": (0.01, 1000.0), "release": (1.0, 3000.0), "knee": (0.0, 18.0), "wet": (0.0, 1.0)}  # fmt: skip
    for word in words:
        key, eq, value = word.partition("=")
        try:
            if key == "threshold" and eq:
                settings[key] = _within(
                    line, "the threshold", _gain(value), 10.0 ** (-70.0 / 20.0), 10.0 ** (6.0 / 20.0)
                )
            elif key == "gain" and eq:
                settings[key] = _within(line, "the gain", float(value.strip().lower().removesuffix("db")), -36.0, 36.0)
            elif key in ranges and eq:
                settings[key] = _within(line, f"the {key}", float(value), *ranges[key])
            elif key in ("peak", "makeup") and eq:
                settings[key] = _switch(value)
            else:
                raise ValueError
        except ValueError:
            raise ProjectError(
                f"{line!r}: {word!r} is not a setting of a Compressor here: threshold=-18dB ratio=4 attack=10 release=80 (ms) "
                "knee=6 gain=3dB wet=0.5 peak=on makeup=on"
            ) from None
    return settings


def _drive(line: str, words: Sequence[str]) -> dict[str, Any]:
    settings: dict[str, Any] = {"device": "Saturator", "type": CURVES["soft"], "drive": 0.0, "out": 0.0, "wet": 1.0}
    for word in words:
        key, eq, value = word.partition("=")
        try:
            if key in ("drive", "out") and eq:
                level = float(value.strip().lower().removesuffix("db"))
                settings[key] = _within(
                    line, "the drive" if key == "drive" else "the output", level, -36.0, 36.0 if key == "drive" else 0.0
                )
            elif key == "wet" and eq:
                settings[key] = _within(line, "the wet", float(value), 0.0, 1.0)
            elif key == "type" and value in CURVES:
                settings[key] = CURVES[value]
            else:
                raise ValueError
        except ValueError:
            raise ProjectError(
                f"{line!r}: {word!r} is not a setting of a Saturator here: drive=9dB type=soft (or analog, hard) out=-6dB wet=0.5"
            ) from None
    return settings


def _eq(line: str, words: Sequence[str]) -> dict[str, Any]:
    from zpkt.daw.edits import _switch

    settings: dict[str, Any] = {
        "device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": 0.0, "adaptive": False, "factor": 1.12,
        "shelves": False, "legacy": False, "bands": [], "bands_b": [],
    }  # fmt: skip
    for word in words:
        key, eq, value = word.partition("=")
        try:
            if key in BANDS and eq:
                numbers = [float(n) for n in value.split(",")]
                if len(numbers) > 3:
                    raise ValueError
                freq, gain, q = numbers + [0.0, native.ROOT_HALF][len(numbers) - 1 :]
                settings["bands"].append(
                    {
                        "mode": BANDS[key],
                        "freq": _within(line, "a band's frequency", freq, 10.0, 22000.0),
                        "gain": _within(line, "a band's gain", gain, -15.0, 15.0),
                        "q": _within(line, "a band's Q", q, 0.1, 18.0),
                    }
                )
            elif key == "gain" and eq:
                level = value.strip().lower().removesuffix("db")
                settings["gain_db"] = _within(line, "the output gain", float(level), -12.0, 12.0)
            elif key == "scale" and eq:
                settings["scale"] = _within(line, "the scale", float(value), -2.0, 2.0)
            elif key == "adaptive" and eq:
                settings["adaptive"] = _switch(value)
            else:
                raise ValueError
        except (ValueError, IndexError):
            raise ProjectError(
                f"{line!r}: {word!r} is not a setting of an EQ Eight here: a band is hp, hp48, ls, bell, notch, hs, "
                "lp or lp48 = Hz[,dB[,Q]] (bell=1000,-3,2); also gain=-1dB scale=1 adaptive=on"
            ) from None
    if len(settings["bands"]) > 8:
        raise ProjectError(f"{line!r}: an EQ Eight has eight bands")
    return settings


def _some_beats(project: Project, device: Device, line: str, begin: float, end: float) -> None:
    """The device is on in these beats only, and fades in and out just before them: on the first beat it is all there."""
    from zpkt.daw.edits import BEFORE

    fade = FADE_S * project.tempo / 60.0
    if not end - begin > 2.0 * fade:
        raise ProjectError(f"{line!r}: the beats go from a first to a later one, as in beats=128-192")
    into = begin - fade
    first = [[BEFORE, False], [into, True]] if into > 0.0 else [[BEFORE, True]]
    move: Move = {"path": "On", "events": [*first, [end - fade, False]], "step": True, "fade": FADE_S}
    device["automated"] = True
    importer._followed(device, ET.fromstring(project.blob(device["xml"])), [move], True, project.tempo)
    device["drawn"] = ["on"]


SETTINGS = {"utility": _utility, "eq": _eq, "eq8": _eq, "comp": _comp, "drive": _drive}


def _hostable(device: Device) -> bool:
    """Can the renderer run it itself (whether the rig trusts it yet or not)?"""
    was = plan._trusted, plan._refused
    plan.use_trust(None)
    try:
        return plan.hosted(device)
    finally:
        plan.use_trust(*was)


def add_device(project: Project, line: str) -> Device:
    """`TRACK/+device ...`: the new device, put into the track's chain."""
    from zpkt.daw.edits import _device

    hit = DEVICE.match(line)
    if not hit:
        raise ProjectError(
            f"{line!r}: write <track>/+device from=<track>/<device>, or utility ..., eq ..., comp ... or drive ..."
        )
    track = _named(project, line, hit["track"].strip())
    rest = hit["rest"].strip()
    place = re.search(r"(?:^|\s)at=(\d+)\s*$", rest)
    at = int(place[1]) if place else len(track["devices"])
    rest = rest[: place.start()].strip() if place else rest
    if at > len(track["devices"]):
        raise ProjectError(f"{line!r}: {track['name']} has {len(track['devices'])} devices: at={at} is past its end")
    beats = BEATS.search(rest)
    rest = BEATS.sub("", rest).strip() if beats else rest
    index = max([ADDED_FROM - 1] + [d["index"] for d in track["devices"]]) + 1
    words = rest.split()
    what = words[0].lower() if words else ""
    if rest.startswith("from="):
        source, slash, key = rest[5:].strip().rpartition("/")
        if not slash:
            raise ProjectError(f"{line!r}: write from=<track>/<device>, the device by its place or its name")
        original = _device(_named(project, line, source.strip()), key.strip())
        elem = ET.fromstring(project.blob(original["xml"]))
        _put(elem, "On", bool(original["on"]))
    elif what in SETTINGS:
        settings = SETTINGS[what](line, words[1:])
        elem = _model(project, settings["device"])
        _write(elem, settings)
        for name in elem.iter("UserName"):
            name.set("Value", "")
        got = native.read(elem)
        if what != "drive" and (got is None or any(got[key] != value for key, value in settings.items())):
            raise ProjectError(f"{line!r}: the device's XML does not read back as it was written: {got}")
    else:
        raise ProjectError(f"{line!r}: write from=<track>/<device>, or utility ..., eq ..., comp ... or drive ...")
    before = [d.get("role") for d in track["devices"][:at] if d["kind"] != "pass"]
    if importer.role(elem) != "audio":  # an instrument or a MIDI effect
        if track["kind"] != "midi" or any(r != "midi" for r in before):
            raise ProjectError(f"{line!r}: it takes notes: it stands on a MIDI track, in front of what gives sound")
    elif track["kind"] == "midi" and "instrument" not in before:
        raise ProjectError(f"{line!r}: {track['name']} has no instrument in front of that place: no sound to work on")
    device = importer._device(project, elem, index, {})
    if what != "drive" and not _hostable(device):
        raise ProjectError(
            f"{line!r}: {device['name']} ({device['tag']}) is a device only Live can run: the renderer cannot add it "
            "yet (a hosted plug-in, an EQ Eight, a Utility, a Compressor or a Saturator can be added)"
        )
    device["added"] = True
    if beats:
        if what not in ("eq", "eq8"):
            raise ProjectError(f"{line!r}: only an EQ can be for some beats")
        _some_beats(project, device, line, float(beats[1]), float(beats[2]))
    track["devices"].insert(at, device)
    return device
