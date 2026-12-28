"""Who renders what: each track's signal path cut into stages the renderer runs itself and stages patched out to Live.

    stages = plan.stages(track)      # [{"by": "ours" | "live", "devices": [...], "source": bool, "keys": [...]}, ...]
    report = plan.coverage(project)  # per track and in total: how much is ours, how many Live stages, what blocks

A stage is a run of neighbouring devices with one owner. Hosted plug-ins (VST2, VST3, AU) and the devices of Live's
that the renderer has its own version of (zpkt.daw.native: EQ Eight, Utility; zpkt.daw.drumrack: a Drum Rack of\none-shot samples) are ours when the rig trusts them
(`use_trust`, zpkt.daw.trust), and so are meters; Live's other devices, racks and Max devices are Live's, as are warped or repitched clips and Live's instruments (the
stage then starts at the track's own clips: `source`). A device that is switched off is left out. A track the renderer
cannot take apart yet (`whole`: automation it does not play, a delay, an input tapped from another track) is asked
of Live as one stem.
"""

from __future__ import annotations

from typing import Any

from zpkt.daw import drumrack, trust
from zpkt.daw.jobs import Owner, Stage
from zpkt.daw.model import PLUGIN_KINDS, Device, Project, Track

_trusted: set[str] | None = None  # None: every hosted plug-in is ours; a set: only these ("Name (kind)")


def use_trust(names: set[str] | None) -> None:
    """Choose which plug-ins the plan gives to the renderer: a set of trusted names (zpkt.daw.trust.trusted()), or
    None for every plug-in it can host, checked or not."""
    global _trusted
    _trusted = names


def hosted(device: Device) -> bool:
    """Is this device rendered by our renderer: a plug-in in its own hosts, or a device of Live's in its own version
    (zpkt.daw.native, with the settings the importer could read)?"""
    if device.get("rack") is not None and (not device["automated"] or device.get("followed")):
        return all(hosted(inner) for inner in drumrack.devices(device["rack"]))  # a Drum Rack: ours when its pads are
    if device.get("parallel") is not None:  # chains side by side (zpkt.daw.substitute): ours when every device is
        return all(hosted(inner) for chain in device["parallel"] for inner in chain)
    # A device with envelopes is ours when the renderer plays all of them (`followed`, importer._followed): its own
    # switch, and for a device of Live's in our version its other switches and the numbers whose scale is known.
    moving = device["automated"] and not device.get("followed")
    if moving or not (device["kind"] in PLUGIN_KINDS or device.get("native") is not None):
        return False
    if device.get("substitute"):
        return True  # put there to be ours (zpkt.daw.substitute): Live has no such device to be asked for
    return _trusted is None or trust.key(device) in _trusted


WHOLE_FLAGS = ("mixer automation", "track delay", "takes its input", "frozen", "tempo automation", "clip envelopes")


def source(track: Track) -> str:
    """Where the track's own sound starts: "none", "clips" (plain audio, ours), "midi" (into a hosted instrument),
    or "live" (clips or an instrument only Live can play)."""
    clips = track["clips"]
    if not clips:
        return "none"
    audio = [c for c in clips if c["kind"] == "audio"]
    if len(audio) == len(clips):
        return "clips" if all(c["plain"] for c in audio) else "live"
    first = next((d for d in track["devices"] if d["on"] and d["kind"] != "pass"), None)
    if first and hosted(first) and first.get("native") is None and track["kind"] == "midi":
        return "midi"
    return "live"


def whole(track: Track) -> list[str]:
    """Why the track is asked of Live as one stem ([] when it is not)."""
    return [f for f in track["flags"] if f.startswith(WHOLE_FLAGS)]


def stages(track: Track) -> list[Stage]:
    """The track's stages in order, before its fader."""
    src = source(track)
    out: list[Stage] = []
    if src == "live":
        out.append({"by": "live", "devices": [], "source": True, "keys": []})
    for device in track["devices"]:
        if not device["on"] or device["kind"] == "pass":
            continue
        by: Owner = "ours" if hosted(device) else "live"
        if not out or out[-1]["by"] != by:
            out.append({"by": by, "devices": [], "source": False, "keys": []})
        out[-1]["devices"].append(device["index"])
        if device.get("key"):
            out[-1]["keys"].append(device["key"])
    return out


def coverage(project: Project) -> dict[str, Any]:
    """What the renderer does itself in this project and what it still asks of Live."""
    rows = []
    for track in project.tracks:
        st = stages(track)
        active = [d for d in track["devices"] if d["on"] and d["kind"] != "pass"]
        rows.append(
            {
                "id": track["id"],
                "name": track["name"],
                "kind": track["kind"],
                "source": source(track),
                "clips": len(track["clips"]),
                "devices": len(active),
                "ours": sum(hosted(d) for d in active),
                "live_stages": sum(s["by"] == "live" for s in st),
                "keyed": sum(bool(s["keys"]) for s in st),
                "whole": whole(track),
                "path": " > ".join(
                    ("clips" if s["source"] else "")
                    + ("+" if s["source"] and s["devices"] else "")
                    + (f"{s['by']}[{len(s['devices'])}]" if s["devices"] else ("" if s["source"] else s["by"]))
                    for s in st
                ),
            }
        )
    live_tags: dict[str, int] = {}
    plugins: dict[str, int] = {}
    for track in project.tracks:
        for d in track["devices"]:
            if not d["on"]:
                continue
            if d["kind"] == "live" and not hosted(d):
                live_tags[d["tag"]] = live_tags.get(d["tag"], 0) + 1
            elif d["kind"] in PLUGIN_KINDS or d["kind"] == "live":
                key = trust.key(d)
                plugins[key] = plugins.get(key, 0) + 1
    sounding = [r for r in rows if r["clips"] or r["devices"] or r["kind"] in ("main", "group", "return")]
    return {
        "tracks": rows,
        "totals": {
            "tracks": len(rows),
            "all_ours": sum(r["live_stages"] == 0 and not r["whole"] for r in sounding),
            "sounding": len(sounding),
            "devices": sum(r["devices"] for r in rows),
            "devices_ours": sum(r["ours"] for r in rows),
            "live_stages": sum(r["live_stages"] for r in rows),
            "keyed": sum(r["keyed"] for r in rows),
            "whole": sum(bool(r["whole"]) for r in rows),
        },
        "live_devices": dict(sorted(live_tags.items(), key=lambda kv: -kv[1])),
        "plugins": dict(sorted(plugins.items(), key=lambda kv: -kv[1])),
    }
