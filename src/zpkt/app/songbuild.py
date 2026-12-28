"""Build a song from a spec, through the app, as an agent: how Mossy makes music through ZPKT (becker929/zpkt#234).

Mossy never touches Live. It writes a spec; this builder, run on the Mac between Mossy's sessions, turns the spec into
a song of Mossy's own (song_mossy_<id>) by asking the app's bus for each step as the agent, so every step passes the
app's checks (zpkt.app.bus: the gate, the wrong-set guard, the lock, the lasting log) and the agent may do only what
zpkt.app.effects.OWN_SONG_MAY lets it do on a song of its own. Two steps are edits of the saved set file, because
Live's object model cannot make them: a Serum 2 preset (zpkt.ableton_live.serum2) and Arrangement automation
(zpkt.ableton_live.als.automate). For those the builder saves the song, backs the file up, edits it, and has the app open it
again (song.reload).

    zpkt build run SPEC.json --out DIR            build, bounce, and write DIR/build.json with every step
    zpkt build run SPEC.json --out DIR --motl CMD   render it with MotL instead: no Live, no app
    zpkt build check SPEC.json [--motl]         check the spec only (for MotL: its fields too)

The spec's fields, its limits and its check are zpkt.engine.spec: MotL renders the same spec, so they live
below the app.

The builder stops at the first step that fails and says which; build.json has every step it asked for, its answer
and its time, and the bounced files' paths and short sheets. A song that was started stays, for a person to look at.

With `--motl CMD` (zpkt.engine) the same spec is rendered by MotL's `song` (CMD is its command: the compiled
program, or `python3 -I .../targets/song.py`, the reference; MotL's `engine` still renders a spec that uses no
MotL-only field) and nothing asks Live or the app. The patterns, paints and lines become the same notes the app
would write; a kit's pads play the samples of Live's own Drum Rack preset (the one sample each pad plays at velocity
100, converted to 48 kHz with ffmpeg into DIR/samples, its choke groups, and its tuning, volume and pan); every
instrument (Operator, Serum 2, any) is MotL's one synth; the mix and the stems are measured with the same short
sheet as a bounce. It plays automation of a track's volume, pan and sends A and B, a synth's cutoff (Operator's
filter frequency, Serum 2's "Filter 1 Freq"), and a MotL effect's numbers. It skips, and lists in build.json's
`skipped`, Serum 2's presets, mods and params and any other automation; the rest of each pad's own processing
(envelopes, filter, effects) is listed in `ignored`, and notes past the song's end in `dropped_notes`. build.json has
the same shape, with `rendered_by: "engine"`.
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zpkt.engine.spec import EFFECTS, PAD, BuildFailed, Log, SpecError, check, song_name

Submit = Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]


def build(
    spec: dict[str, Any],
    submit: Submit,
    out: Path | None = None,
    *,
    edit_file: Callable[[str, dict[str, Any]], list[str]] | None = None,
) -> dict[str, Any]:
    """Build the spec through `submit` (the app's bus, as the agent); returns the log's data. `edit_file(name,
    spec)` makes the offline edits (Serum presets, automation) on the saved set and says what it did; None skips
    them (tests). Raises SpecError for a spec that cannot be built and BuildFailed at the first step that fails."""
    problems = check(spec)
    if problems:
        raise SpecError("; ".join(problems))
    log = Log(out / "build.json" if out else None, spec)
    name = song_name(spec)
    log.note(song=name)

    def ask(kind: str, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.monotonic()
        code, reply = submit(kind, args)
        log.step(kind, args, code, reply, time.monotonic() - t0)
        if code != 200:
            log.note(ok=False, failed_at=kind, error=str(reply.get("error", reply))[:600])
            raise BuildFailed(f"{kind} answered {code}: {str(reply.get('error', reply))[:300]}")
        return reply

    ask("song.new", {"title": f"mossy {spec['id']}"})
    ask("tempo.set", {"bpm": float(spec["tempo"])})
    for t in spec["tracks"]:
        made = {"name": t["name"], **({"kit": t["kit"]} if t.get("kit") else {"instrument": t["instrument"]})}
        ask("steps.new_track", made)
        for pat in t.get("patterns") or []:
            ask("steps.write", {"track": t["name"], "bar": pat["bar"], "pattern": pat["pattern"]})
            if pat.get("repeat"):
                bars = int(pat["pattern"].get("bars", 1))
                ask("steps.paint", {"track": t["name"], "from_bar": pat["bar"], "bars": bars, "to": pat["repeat"]})
        for line in t.get("lines") or []:
            args = {"track": t["name"], "bar": line["bar"], "line": line["line"]}
            if "transpose" in line:
                args["transpose"] = line["transpose"]
            ask("steps.line", args)
    ask("song.save", {})
    needs_edit = spec.get("automation") or any(t.get("preset") for t in spec["tracks"])
    if needs_edit and edit_file is not None:
        try:
            done = edit_file(name, spec)
        except Exception as exc:
            log.note(ok=False, failed_at="file edit", error=f"{type(exc).__name__}: {str(exc)[:500]}")
            raise BuildFailed(f"editing the set file failed: {exc}") from exc
        log.note(file_edits=done)
        ask("song.reload", {})
    bounce = spec.get("bounce") or {}
    bars = bounce.get("bars", [1, spec["bars"]])
    files: list[dict[str, Any]] = []
    for what in [["mix"], *([bounce["stems"]] if bounce.get("stems") else [])]:
        reply = ask(
            "render.bounce",
            {
                "what": what if len(what) > 1 else what[0],
                "bars": bars,
                "name": spec["id"],
                "silent_ok": bool(bounce.get("silent_ok")),
            },
        )
        files += list(reply.get("files") or [])
    if out is not None:
        for f in files:
            src = Path(str(f.get("file", "")))
            if src.exists():
                shutil.copy2(src, out / src.name)
                f["copied"] = src.name
    log.note(ok=True, files=files, finished=time.strftime("%Y-%m-%d %H:%M:%S"))
    return log.data


def edit_set_file(name: str, spec: dict[str, Any]) -> list[str]:
    """The offline edits on the saved set: each Serum 2 track's preset (with its mods and params), then each
    automation. The file is backed up first, to <sets_dir>/set-backups. Returns what was done, in words."""
    from zpkt.ableton_live import als, config
    from zpkt.ableton_live.als import automate
    from zpkt.ableton_live.serum2.als import find_serum, set_state
    from zpkt.ableton_live.serum2.cli import _patched, find_preset

    path = config.rig().set_path(name)
    backup = config.rig().sets_dir / "set-backups" / f"{name}.{time.strftime('%Y%m%d-%H%M%S')}.als"
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    done = [f"backed up the set to {backup.name}"]
    tree = als.load(path)
    for t in spec["tracks"]:
        if not t.get("preset"):
            continue
        preset = find_preset(t["preset"])
        serum = _patched(preset, list(t.get("mod") or []), list(t.get("param") or []))
        proc, ctl = serum.state()
        set_state(tree, find_serum(tree, t["name"]), proc, ctl)
        done.append(f"{t['name']}: Serum 2 preset {preset.stem}")
    for a in spec.get("automation") or []:
        automate.write(
            tree,
            a["track"],
            a["device"],
            a["param"],
            int(a["bars"][0]),
            int(a["bars"][1]),
            [tuple(x) for x in a["points"]],
            shape=a.get("shape", "ramp"),
            units=a.get("units", "raw"),
        )
        done.append(f"{a['track']}: automation of {a['param']} over bars {a['bars'][0]}-{a['bars'][1]}")
    als.save(tree, path, overwrite=True)
    return done


def run(spec_path: Path, out: Path) -> dict[str, Any]:
    """Build the spec at `spec_path` through the running app as the agent, into `out`."""
    from zpkt.ableton_live import config
    from zpkt.app.client import AppClient

    spec = json.loads(spec_path.read_text())
    if not config.rig().app_live:
        raise BuildFailed(
            "the app runs without Ableton Live here (app_live in rig.toml): render the spec with --motl CMD"
        )
    client = AppClient("agent")
    if not client.up():
        raise BuildFailed("the zpkt app is not running")
    out.mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps(spec, indent=1))
    return build(spec, lambda kind, args: client.submit(kind, args), out, edit_file=edit_set_file)


# The spec's names keep working from here too, for scripts outside the repo that import them from the builder.
__all__ = [
    "EFFECTS", "PAD", "BuildFailed", "Log", "SpecError", "Submit", "build", "check", "edit_set_file", "run",
    "song_name",
]  # fmt: skip
