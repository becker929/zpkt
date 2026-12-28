"""`zpkt ableton_live serum2 ...`: Serum 2 patches and knobs without its window.

    zpkt ableton_live serum2 presets [QUERY]                          factory presets matching QUERY
    zpkt ableton_live serum2 render PRESET [--notes 69,72] [--wav F]  offline check of a preset
    zpkt ableton_live serum2 render PRESET --line @LINE.json --bpm 124 [--transpose 0,0,0,1] [--wav F]
                                                          the preset playing a steps line (#227) at tempo
    zpkt ableton_live serum2 apply SET.als TRACK --preset P [--knob NAME ...] [--mod SPEC ...] [--param NAME=RAW ...]

`apply` backs the set up (SET.als -> SET.<timestamp>.bak.als), writes the preset (plus edits) into
the track's Serum 2 and configures the knobs in encoder order, in place. Live must then reload
the set (`zpkt ableton_live reload`). Save Live first, or its unsaved changes are lost on reload.
--mod SPEC: "env2>Oscillator.kParamCoarsePit[0]=24" (source>Type.Param[module index]=amount).
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import typer

if TYPE_CHECKING:
    from zpkt.ableton_live.serum2.offline import Serum

app = typer.Typer(help=__doc__, no_args_is_help=True)
PRESETS = "/Library/Audio/Presets/Xfer Records/Serum 2 Presets/Presets"
MOD_RE = re.compile(r"^(\w+)>(\w+)\.(\w+)\[(\d+)\]=(-?[\d.]+)$")


def find_preset(query: str) -> Path:
    p = Path(query).expanduser()
    if p.is_file():
        return p
    hits = sorted(
        f
        for f in glob.glob(PRESETS + "/**/*.SerumPreset", recursive=True)
        if query.lower() in os.path.relpath(f, PRESETS).lower()
    )
    if not hits:
        raise typer.BadParameter(f"no factory preset matches {query!r}")
    return Path(hits[0])


@app.command()
def presets(query: str = typer.Argument("", help="Substring of the preset file name.")) -> None:
    """List factory presets (category folder / name)."""
    for f in sorted(glob.glob(PRESETS + "/**/*.SerumPreset", recursive=True)):
        if query.lower() in os.path.relpath(f, PRESETS).lower():
            print(os.path.relpath(f, PRESETS))


def _patched(preset: Path, mods: list[str], params: list[str]) -> Serum:
    from zpkt.ableton_live.serum2 import state as st
    from zpkt.ableton_live.serum2.als import mod_dest_ids
    from zpkt.ableton_live.serum2.offline import Serum

    s = Serum()
    template, _ = s.state()
    proc = st.preset_to_processor(preset.read_bytes(), template)
    if mods:
        blob = st.decode(proc)
        ids = mod_dest_ids()
        free = [
            k
            for k in sorted(blob.data, key=lambda k: int(k[7:]) if k[7:].isdigit() else 999)
            if k.startswith("ModSlot") and "source" not in blob.data[k]
        ]
        for spec in mods:
            m = MOD_RE.match(spec.replace(" ", ""))
            if not m:
                raise typer.BadParameter(f"--mod {spec!r}: want source>Type.Param[idx]=amount")
            src, typ, prm, idx, amt = m.groups()
            key = f"{typ}.{prm}"
            if key not in ids:
                raise typer.BadParameter(f"unknown mod destination {key} (see mod_dest_ids.json)")
            blob.data[free.pop(0)] = st.mod_slot(src, typ, prm, ids[key], float(amt), int(idx))
        proc = st.encode(blob)
    s.load(proc)
    for kv in params:
        name, raw = kv.rsplit("=", 1)
        s.set(name, float(raw))
    return s


def _find_line(obj: object, name: str | None) -> object:
    """The line in obj: obj itself when it has steps and no name is asked for, else the value under key `name`
    anywhere inside it."""
    if name is None:
        if isinstance(obj, dict) and "steps" in obj:
            return obj
        raise typer.BadParameter("the JSON is not a line (no steps); name the line with --line-name")
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if name in cur:
                return cur[name]
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    raise typer.BadParameter(f"no line named {name!r} in the JSON")


def line_seconds(line: object, bpm: float, transposes: list[int]) -> list[tuple[int, float, float, int]]:
    """A steps line (#227) as (pitch, start s, length s, velocity), played once per transpose entry."""
    from zpkt.ableton_live.steps import line_across

    if not 20 <= bpm <= 400:
        raise ValueError(f"a tempo of {bpm} BPM is outside 20..400")
    spb = 60.0 / bpm
    return [(p, s * spb, d * spb, v) for p, s, d, v in line_across(line, transposes)]  # type: ignore[arg-type]


@app.command()
def render(
    preset: str,
    notes: str = typer.Option("69,72", help="Comma-separated MIDI notes (a chord)."),
    wav: Path = typer.Option(None, help="Write the render here."),
    mod: list[str] = typer.Option([], help="Mod routing SPEC (repeatable)."),
    param: list[str] = typer.Option([], help="NAME=RAW (repeatable)."),
    line: str = typer.Option(None, help="A steps line (#227): inline JSON or @FILE.json. Replaces --notes."),
    line_name: str = typer.Option(None, help="The key of the line inside the JSON (searched at any depth)."),
    bpm: float = typer.Option(None, help="Tempo for --line, in BPM."),
    transpose: str = typer.Option("0", help="Semitones per pass of --line, e.g. 0,0,0,1 (four passes)."),
    tail: float = typer.Option(0.5, help="Seconds rendered after the last note of --line ends."),
) -> None:
    """Render a preset offline and print peak / RMS / spectral centroid."""
    import json

    from zpkt.ableton_live.serum2.offline import SR, check

    path = find_preset(preset)
    if line is not None:
        if bpm is None:
            raise typer.BadParameter("--line needs --bpm")
        text = Path(line[1:]).expanduser().read_text() if line.startswith("@") else line
        try:
            timed = line_seconds(
                _find_line(json.loads(text), line_name), bpm, [int(x) for x in transpose.split(",") if x.strip()]
            )
        except ValueError as e:
            raise typer.BadParameter(str(e)) from e
        s = _patched(path, mod, param)
        a = s.render(timed, dur=None, tail=tail)
    else:
        s = _patched(path, mod, param)
        a = s.render(tuple((int(n), 0.0, 1.2) for n in notes.split(",")), dur=2.5)
    print(path.name, check(a))
    if wav:
        import soundfile as sf

        sf.write(wav, a.T, SR)


@app.command()
def apply(
    set_path: Path,
    track: str,
    preset: str = typer.Option(..., help="Factory preset name or a .SerumPreset path."),
    knob: list[str] = typer.Option([], help="Serum parameter for encoder 1, 2, ... (repeatable)."),
    mod: list[str] = typer.Option([], help="Mod routing SPEC (repeatable)."),
    param: list[str] = typer.Option([], help="NAME=RAW (repeatable)."),
) -> None:
    """Write a preset (+ edits, + configured knobs) into TRACK's Serum 2, after a backup."""
    from zpkt.ableton_live import als
    from zpkt.ableton_live.serum2.als import configure, find_serum, set_state

    path = find_preset(preset)
    s = _patched(path, mod, param)
    proc, ctl = s.state()
    tree = als.load(set_path)
    dev = find_serum(tree, track)
    set_state(tree, dev, proc, ctl)
    if knob:
        configure(dev, [(k, s.get(k)) for k in knob])
    backup = set_path.with_name(f"{set_path.stem}.{time.strftime('%Y%m%d-%H%M%S')}.bak.als")
    shutil.copy2(set_path, backup)
    als.save(tree, set_path, overwrite=True)
    print(f"wrote {path.stem} into {track!r} in {set_path} (backup {backup.name}); now reload Live")
