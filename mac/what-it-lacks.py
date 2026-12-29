"""What stops a song in `zpkt daw` when every track is on: the settings of each device and clip that it can't play.

    .venv/bin/python mac/what-it-lacks.py song_HW003_drums

It reads the project and its cache, and changes nothing. It prints settings and numbers: no preset, sample or path.
"""

from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import soundfile as sf

from zpkt.daw import lacks, places, plan, runs, substitute
from zpkt.daw.model import Project
from zpkt.daw.render import NeedsLive, Render

SKIP = re.compile(
    r"LomId|IsExpanded|BreakoutIsExpanded|ModulationSource|ParametersList|LastSelected|LastPreset|UserName|Annotation"
    r"|SourceContext|OverwriteProtection|AutomationTarget|ModulationTarget|MidiC|View|FileRef|Name$|Path|Browser"
    r"|Pointee|Folded|/Id$|Memorized|Lead|Trail|MixInEditMode|Uri|Hash|Size|Crc|Date|Selected|Lom|Slice|Onsets"
    r"|ShouldShow|NumVisible|DeviceChain|Branch|Preset|Buffer|Macro|WarpMarker"
)
KEPT = re.compile(r"Sprite(Name|Category|Index)|Macro(Controls|Values)?\.?\d*$")
first: dict[str, dict[str, str]] = {}


def short(value: str) -> str:
    try:
        return f"{float(value):.6g}"
    except ValueError:
        return {"true": "on", "false": "off"}.get(value, value[:24])


def leaves(dev: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}

    def walk(elem: ET.Element, at: str) -> None:
        for child in elem:
            path = f"{at}/{child.tag}" if at else child.tag
            if child.tag == "Manual" or path in out or (SKIP.search(path) and not KEPT.search(path)):
                continue
            manual = child.find("Manual")
            value = (manual if manual is not None else child).get("Value")
            if value is not None:
                out[path] = short(value)
            walk(child, path)

    walk(dev, "")
    return out


def settings(dev: ET.Element) -> str:
    """All of the first device of a kind, and of the next ones what differs from it."""
    mine = leaves(dev)
    base = first.setdefault(dev.tag, mine)
    if base is not mine:
        mine = {k: v for k, v in mine.items() if base.get(k) != v}
    return " ".join(f"{k}={v}" for k, v in mine.items()) or "(same)"


def sound(file: str) -> str:
    try:
        info = sf.info(file)
        return f"{info.format} {info.samplerate} Hz x{info.channels} {info.duration:.3f} s"
    except Exception as exc:  # what stops zpkt is said, whatever it is
        return f"not readable here ({type(exc).__name__}, there: {Path(file).exists()})"


def show(dev: ET.Element, pad: str = "  ", played: Counter[int] | None = None) -> None:
    on = dev.find("On/Manual")
    name = ""
    for at in ("PluginDesc/VstPluginInfo/PlugName", "PluginDesc/Vst3PluginInfo/Name"):
        found = dev.find(at)
        name = name or (found.get("Value", "") if found is not None else "")
    print(f"{pad}{dev.tag} {name}{'' if on is None or on.get('Value') == 'true' else ' (off)'}")
    if name:
        return
    parts = dev.findall("Player/MultiSampleMap/SampleParts/MultiSamplePart")
    for part in parts:
        file = part.find("SampleRef/FileRef/Path")
        print(f"{pad}  sample {sound(file.get('Value', '') if file is not None else '')}")
    print(f"{pad}  {settings(dev)}")
    for kind in ("Branches", "ReturnBranches"):
        for branch in dev.findall(f"{kind}/*"):
            info = {k.split("/")[-1]: v for k, v in leaves_of_branch(branch).items()}
            note = 128 - int(info.get("ReceivingNote", "128")) if "ReceivingNote" in info else None
            if played is not None and note is not None and note != 128 and not played[note]:
                continue  # a pad that the song never hits
            print(f"{pad}  - {branch.tag} note {note} hits {played[note] if played and note else '?'} {info}")
            for inner in branch.findall("DeviceChain/*/Devices/*"):
                show(inner, pad + "    ")


def leaves_of_branch(branch: ET.Element) -> dict[str, str]:
    out = {}
    for elem in ("BranchInfo", "ZoneSettings", "KeyRange", "VelocityRange", "BranchSelectorRange"):
        for part in branch.iter(elem):
            out |= {f"{elem}/{c.tag}": short(c.get("Value", "")) for c in part if c.get("Value") is not None}
            break
    for at in ("MixerDevice/Volume", "MixerDevice/Panorama", "MixerDevice/Speaker", "IsSoloed", "MixerDevice/On"):
        found = branch.find(at)
        if found is not None:
            manual = found.find("Manual")
            out[at] = short((manual if manual is not None else found).get("Value", ""))
    out["sends"] = ",".join(short(s.get("Value", "")) for s in branch.findall("MixerDevice/Sends/*/Send/Manual"))
    return out


def clip(one: dict, tempo: float, raw: ET.Element | None) -> str:
    gone = ("name", "file", "notes", "kind")
    said = " ".join(f"{k}={short(str(v)) if not isinstance(v, bool) else v}" for k, v in one.items() if k not in gone)
    marks = (
        []
        if raw is None
        else [(float(m.get("SecTime", 0)), float(m.get("BeatTime", 0))) for m in raw.iter("WarpMarker")]
    )
    rates = [round((b - a) / (t - s) * 60, 4) for (s, a), (t, b) in zip(marks, marks[1:], strict=False) if t > s]
    more = {}
    for name in ("TransientResolution", "TransientLoopMode", "TransientEnvelope", "GranularityTones",
                 "GranularityTexture", "FluctuationTexture", "ComplexProFormants", "ComplexProEnvelope", "HiQ", "Ram",
                 "IsSongTempoLeader"):  # fmt: skip
        found = raw.find(name) if raw is not None else None
        if found is not None:
            more[name] = short(found.get("Value", ""))
    moves = len(raw.findall("Envelopes/Envelopes/ClipEnvelope")) if raw is not None else 0
    return f"{said} | tempo {tempo:g} marks {len(marks)} rates {rates[:12]} {more} envelopes {moves} | {sound(one['file'])}"


def main(name: str) -> None:
    places.move_in = lambda *_: 0  # what a render does to the cache's folder first: not here
    places.current = lambda *_: True
    project = runs.find(name)
    everything = Project(project.dir, project.data)
    for track in everything.data["tracks"]:
        track["on"] = True  # in memory only
    plan.alone(everything)
    stood = substitute.applied(everything, log=lambda _line: None)
    render = Render(stood, whole=True, log=lambda _line: None)
    render.post(stood.track("Main"))
    live = [job for job in render.jobs.values() if job["kind"] == "live"]
    missing = lacks.missing(stood, live)
    print(f"tempo {project.tempo}, {project.end_beat()} beats, stand-ins {len(substitute.table(project))}")
    print("stand-ins for:", Counter(row["tag"] for row in substitute.table(project)))
    for name, what in missing.items():
        track = stood.track(name)
        print(f"\n## {name}: {', '.join(what)}")
        print("chain:", " > ".join(f"{d['index']}:{lacks.shown(d)}{'' if d['on'] else '(off)'}{'' if plan.hosted(d) else '*'}" for d in track["devices"]))  # fmt: skip
        print("flags", track["flags"], "volume", track["volume"], "group" if track["group"] >= 0 else track["out"], "sends", track["sends"])  # fmt: skip
        whole = ET.fromstring(project.blob(track["xml"]))
        raws = whole.findall("DeviceChain/MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")
        played: Counter[int] = Counter()
        lines: Counter[str] = Counter()
        for one in track["clips"]:
            if one["kind"] == "midi":
                played.update(int(n[0]) for n in one["notes"])
                continue
            raw = next((r for r in raws if float(r.get("Time", "nan")) == one["start"]), None)
            lines[clip(one, project.tempo, raw)] += 1
        for line in list(lines)[:14]:
            print("clip", line)
        if len(lines) > 14:
            print("and", len(lines) - 14, "more clips")
        if played:
            notes = [n for c in track["clips"] if c["kind"] == "midi" for n in c["notes"]]
            print("notes", dict(sorted(played.items())), "lengths", sorted({round(n[2], 3) for n in notes})[:12], "velocities", sorted({round(n[3]) for n in notes})[:20])  # fmt: skip
        for device in track["devices"]:
            if not device["on"] or plan.hosted(device) or device["kind"] == "pass":
                continue
            dev = ET.fromstring(project.blob(device["xml"]))
            show(dev, played=played)
            for move in device.get("automation") or []:
                values = [e[1] for e in move["events"]]
                print(
                    f"    moves {move['path']}: {len(values)} points {min(values)} to {max(values)} step {move['step']}"
                )
    print("\n## Live's own sound of these stages in the cache")
    for label, use in (("as now", lambda: plan.alone(everything)), ("with Live", lambda: plan.use_trust(None))):
        use()
        for of, state in (("stand-ins", stood), ("Live's own", everything)):
            seen = Render(state, whole=True, log=lambda _line: None)
            seen.post(state.track("Main"))
            jobs = [j for j in seen.jobs.values() if j["kind"] == "live"]
            print(label, of, {j["track_name"]: seen.have(j["fp"]) for j in jobs if j["track_name"] in missing})
    print("references:", len(list((project.dir / "refs").glob("**/*.wav"))) if (project.dir / "refs").exists() else 0)
    print("\n## every project: Live's devices that are on and that zpkt can't play, stretched clips by mode")
    tags: Counter[str] = Counter()
    modes: Counter[str] = Counter()
    kinds: Counter[str] = Counter()
    plan.use_trust(None)
    for folder in set(runs.projects().values()):
        try:
            other = Project.load(folder)
        except Exception as exc:
            print("one does not read:", type(exc).__name__)
            continue
        for track in other.tracks:
            for d in track["devices"]:
                if d["on"] and d["kind"] == "live" and not plan.hosted(d) and not d["tag"].startswith("Mx"):
                    tags[lacks.shown(d)] += 1
                    if d["tag"] in ("Saturator", "AutoFilter2", "AutoFilter", "Reverb", "Gate"):
                        got = leaves(ET.fromstring(other.blob(d["xml"])))
                        kinds[f"{d['tag']} type {got.get('Type', got.get('Filter_Type', got.get('FilterType')))} hq {got.get('Oversampling')}"] += 1  # fmt: skip
            for c in track["clips"]:
                if c["kind"] == "audio" and not c["plain"]:
                    modes[f"mode {c['mode']} pitch {'yes' if c['pitch'] else 'no'} stretchable {bool(c.get('stretchable'))}"] += 1  # fmt: skip
    print(tags.most_common())
    print(kinds.most_common())
    print(modes.most_common())


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except NeedsLive as exc:
        print(exc)
