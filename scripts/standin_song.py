"""A small song on free plug-ins, to try the plug-in host on Linux, where nobody has the bought ones.

    apt-get install dpf-plugins-vst dragonfly-reverb-vst lsp-plugins-vst
    ZPKT_DATA_DIR=/tmp/standin .venv/bin/python scripts/standin_song.py
    ZPKT_DATA_DIR=/tmp/standin .venv/bin/python scripts/time_edits.py standin kick --late "Kick bus" --kept -- --all-ours

It makes a project named "standin" in the data folder: 132 seconds, 160 BPM, an instrument with notes, a track of hits,
a bus and a main chain. Its audio is made here. Give another data folder than your own, as above.

Its times say which way is faster, never how fast a Mac is. Three of the free plug-ins do not repeat themselves between
two openings (Kars, ZynChorus, Dragonfly Room Reverb), so none of them is in it. The multiband compressor answers a
change of its input in the last bit with a difference of about -80 dB, so expect that much between two ways to render.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import soundfile as sf

from zpkt.daw import runs, speed
from zpkt.daw.model import MAIN_ID, Project

RATE, TEMPO, SECONDS = 44100, 160.0, 132.0
DPF, DRAGONFLY, LSP = Path("/usr/lib/vst"), Path("/usr/lib/lxvst"), Path("/usr/lib/vst/lsp-plugins")


def plugin(index: int, name: str, path: Path, **more: Any) -> dict[str, Any]:
    if not path.exists():
        raise SystemExit(f"{path} is missing: install the packages this script names at its top")
    at = {"index": index, "kind": "vst2", "name": name, "tag": name, "on": True, "automated": False}
    return {**at, "xml": f"{name}-{index}", "path": str(path), **more}


def track(ident: int, name: str, kind: str = "audio", **more: Any) -> dict[str, Any]:
    routed = {"id": ident, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0}
    return {**routed, "on": True, "sends": [], "clips": [], "devices": [], "xml": f"xml-{ident}", "flags": [], **more}


def main() -> None:
    folder = runs.home() / "standin"
    project = Project.new(folder, "standin", TEMPO)
    hit = folder / "hit.wav"
    sf.write(hit, speed.probe(RATE, 3.0).T, RATE)
    notes = [[36, float(beat), 0.5, 100] for beat in range(16) if beat % 5 != 3]
    kick = {"kind": "midi", "start": 0.0, "end": 16.0, "loop_start": 0.0, "loop_end": 16.0, "start_rel": 0.0}
    hats = {"kind": "audio", "file": str(hit), "from_s": 0.0, "to_s": 1.5, "gain": 1.0, "pitch": 0, "fade_in": 0}
    hats |= {"fade_out": 0, "plain": True, "warped": False, "loop": False, "mode": 0, "bpm": None, "at_s": 0.0}
    end = int(SECONDS * TEMPO / 60)
    voice = plugin(0, "nekobi", DPF / "Nekobi-vst.so", role="instrument")
    plate = plugin(1, "plate", DRAGONFLY / "DragonflyPlateReverb-vst.so")
    hall = plugin(0, "hall", DRAGONFLY / "DragonflyHallReverb-vst.so")
    glue = [plugin(0, "glue", LSP / "compressor-stereo.so"), plugin(1, "bands", LSP / "mb-compressor-stereo.so")]
    project.data["tracks"] = [
        track(
            1, "kick", "midi", clips=[{**kick, "loop_on": False, "notes": notes}], devices=[voice, plate], out="track:3"
        ),
        track(2, "Hats", clips=[{**hats, "start": k, "end": k + 4.0} for k in range(0, end - 8, 8)], devices=[hall]),
        track(3, "Kick bus", devices=glue),
        track(MAIN_ID, "Main", "main", out="none", devices=[plugin(0, "limit", LSP / "limiter-stereo.so")]),
    ]
    for one in project.data["tracks"]:
        for device in one["devices"]:  # as a set keeps it: an edit of a knob reads it
            device["xml"] = device["print"] = project.put(f'<PluginDevice Id="{device["name"]}"/>'.encode())
    project.save()
    runs.register(project)
    print(f"made {project.dir}")


if __name__ == "__main__":
    main()
