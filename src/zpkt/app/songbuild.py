"""Build a song from a spec, through the app, as an agent: how Mossy makes music through ZPKT (becker929/zpkt#234).

Mossy never touches Live. It writes a spec; this builder, run on the Mac between Mossy's sessions, turns the spec into
a song of Mossy's own (song_mossy_<id>) by asking the app's bus for each step as the agent, so every step passes the
app's checks (zpkt.app.bus: the gate, the wrong-set guard, the lock, the lasting log) and the agent may do only what
zpkt.app.effects.OWN_SONG_MAY lets it do on a song of its own. Two steps are edits of the saved set file, because
Live's object model cannot make them: a Serum 2 preset (zpkt.live.serum2) and Arrangement automation
(zpkt.live.als.automate). For those the builder saves the song, backs the file up, edits it, and has the app open it
again (song.reload).

    zpkt build run SPEC.json --out DIR            build, bounce, and write DIR/build.json with every step
    zpkt build run SPEC.json --out DIR --engine CMD   render it with MotL's engine instead: no Live, no app
    zpkt build check SPEC.json                    check the spec only

The spec (JSON):

    {
      "id": "r1-s01",                         letters, digits and dashes; the song is song_mossy_<id> and is new
      "title": "Collimated Grid, Study 01",   optional, for people
      "tempo": 124,
      "bars": 8,                              the song's length, which the bounce covers unless "bounce" says
      "tracks": [
        {"name": "Drums", "kit": "909 Core Kit",
         "patterns": [{"bar": 1, "pattern": {steps.write's pattern}, "repeat": [3, 5, 7]}]},
        {"name": "Bass", "instrument": "Serum 2",
         "preset": "BA - 303 Punchier", "mod": ["velocity>VoiceFilter.kParamFreq[0]=20"], "param": ["NAME=RAW"],
         "lines": [{"bar": 1, "line": {steps.line's line}, "transpose": [0, 0, 0, 1]}]}
      ],
      "automation": [
        {"track": "Bass", "device": "Serum 2", "param": "...", "bars": [5, 8],
         "points": [[0, 0.52], [16, 0.62]], "shape": "ramp", "units": "raw"}
      ],
      "bounce": {"bars": [1, 8], "stems": ["Bass"], "silent_ok": false}
    }

A track has a "kit" (steps.kits) or an "instrument" (one of Live's, or Serum 2). "patterns" are written with
steps.write and stamped onto the bars in "repeat" with steps.paint; "lines" with steps.line. "preset", "mod" and
"param" need "instrument": "Serum 2". The bounce is always the mix, plus up to four stems.

The builder stops at the first step that fails and says which; build.json has every step it asked for, its answer
and its time, and the bounced files' paths and short sheets. A song that was started stays, for a person to look at.

With `--engine CMD` (zpkt.engine) the same spec is rendered by MotL's `engine` (CMD is its command: the compiled
program, or `python3 -I .../targets/engine.py`, the reference) and nothing asks Live or the app. The patterns, paints
and lines become the same notes the app would write; a kit's pads play the samples of Live's own Drum Rack preset
(the one sample each pad plays at velocity 100, converted to 48 kHz with ffmpeg into DIR/samples, and its choke
groups); every instrument (Operator, Serum 2, any) is the engine's one synth; the mix and the stems are measured with
the same short sheet as a bounce. It plays automation of a track's volume, pan and sends A and B, and a synth's
cutoff (Operator's filter frequency, Serum 2's "Filter 1 Freq"). It skips, and lists in build.json's `skipped`,
Serum 2's presets, mods and params and any other automation; each pad's own processing (tuning, envelopes, filter,
effects) is listed in `ignored`, and notes past the song's end in `dropped_notes`. build.json has the same shape,
with `rendered_by: "engine"`.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
MAX_TRACKS = 8
MAX_BARS = 128
MAX_STEMS = 4
SERUM = "serum 2"


class SpecError(ValueError):
    """What is wrong with a spec, every problem at once."""


class BuildFailed(RuntimeError):
    """A step the app refused or that failed; the build log says which."""


Submit = Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]


# ---- the spec -------------------------------------------------------------------------------------------------------
def check(spec: Any) -> list[str]:
    """Every problem with the spec, in words; [] when it can be built. Checks the shape only: Live and the app check
    the rest when the steps run (a kit that is not there, a pattern of the wrong size)."""
    p: list[str] = []
    if not isinstance(spec, dict):
        return ["the spec is a JSON object"]
    if not isinstance(spec.get("id"), str) or not ID.match(spec["id"]):
        p.append("'id' is 1 to 32 lower-case letters, digits and dashes, starting with a letter or digit")
    tempo = spec.get("tempo")
    if not isinstance(tempo, int | float) or isinstance(tempo, bool) or not 40 <= tempo <= 300:
        p.append("'tempo' is a number of BPM from 40 to 300")
    bars = spec.get("bars")
    if not isinstance(bars, int) or isinstance(bars, bool) or not 1 <= bars <= MAX_BARS:
        p.append(f"'bars' is a whole number from 1 to {MAX_BARS}")
        bars = MAX_BARS
    tracks = spec.get("tracks")
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= MAX_TRACKS:
        p.append(f"'tracks' is a list of 1 to {MAX_TRACKS} tracks")
        tracks = []
    names: set[str] = set()
    for i, t in enumerate(tracks, 1):
        where = f"track {i}"
        if not isinstance(t, dict):
            p.append(f"{where} is an object")
            continue
        name = t.get("name")
        if not isinstance(name, str) or not name.strip() or name.strip().lower().startswith("mon "):
            p.append(f"{where}: 'name' is a name that does not start with 'mon '")
        elif name in names:
            p.append(f"{where}: two tracks are called {name!r}")
        else:
            names.add(name)
        kit, inst = t.get("kit"), t.get("instrument")
        if bool(isinstance(kit, str) and kit.strip()) == bool(isinstance(inst, str) and inst.strip()):
            p.append(f"{where}: give 'kit' or 'instrument', one of them")
        serum = isinstance(inst, str) and inst.strip().lower() == SERUM
        if any(k in t for k in ("preset", "mod", "param")) and not serum:
            p.append(f"{where}: 'preset', 'mod' and 'param' are for an 'instrument' of 'Serum 2'")
        for k in ("mod", "param"):
            if k in t and not (isinstance(t[k], list) and all(isinstance(x, str) for x in t[k])):
                p.append(f"{where}: '{k}' is a list of strings")
        for j, pat in enumerate(t.get("patterns") or [], 1):
            if (
                not isinstance(pat, dict)
                or not isinstance(pat.get("pattern"), dict)
                or not _bar_ok(pat.get("bar"), bars)
            ):
                p.append(f"{where}, pattern {j}: {{'bar': 1..{bars}, 'pattern': {{...}}, 'repeat': [bars]}}")
                continue
            rep = pat.get("repeat", [])
            if not isinstance(rep, list) or not all(_bar_ok(b, bars) for b in rep):
                p.append(f"{where}, pattern {j}: 'repeat' is a list of bars from 1 to {bars}")
        for j, line in enumerate(t.get("lines") or [], 1):
            if (
                not isinstance(line, dict)
                or not isinstance(line.get("line"), dict)
                or not _bar_ok(line.get("bar"), bars)
            ):
                p.append(f"{where}, line {j}: {{'bar': 1..{bars}, 'line': {{...}}, 'transpose': [..]}}")
    for i, a in enumerate(spec.get("automation") or [], 1):
        where = f"automation {i}"
        if not isinstance(a, dict) or a.get("track") not in names:
            p.append(f"{where}: 'track' is one of the spec's tracks")
            continue
        b = a.get("bars")
        if not (isinstance(b, list) and len(b) == 2 and all(_bar_ok(x, bars) for x in b) and b[0] <= b[1]):
            p.append(f"{where}: 'bars' is [first, last] within 1..{bars}")
        if not isinstance(a.get("param"), str) or "device" not in a:
            p.append(f"{where}: needs 'device' and 'param'")
        pts = a.get("points")
        if not (isinstance(pts, list) and pts and all(isinstance(x, list) and len(x) == 2 for x in pts)):
            p.append(f"{where}: 'points' is a list of [beat from the first bar, value]")
    bounce = spec.get("bounce") or {}
    if not isinstance(bounce, dict):
        p.append("'bounce' is an object")
    else:
        stems = bounce.get("stems", [])
        if not isinstance(stems, list) or len(stems) > MAX_STEMS or not all(s in names for s in stems):
            p.append(f"'bounce'.'stems' is a list of up to {MAX_STEMS} of the spec's track names")
        b = bounce.get("bars", [1, bars])
        if not (isinstance(b, list) and len(b) == 2 and all(_bar_ok(x, bars) for x in b) and b[0] <= b[1]):
            p.append(f"'bounce'.'bars' is [first, last] within 1..{bars}")
    return p


def _bar_ok(b: Any, bars: int) -> bool:
    return isinstance(b, int) and not isinstance(b, bool) and 1 <= b <= bars


def song_name(spec: dict[str, Any]) -> str:
    """The set's name: song_mossy_ and the id (zpkt.app.songs.file_name of the title "mossy <id>")."""
    from zpkt.app.songs import file_name

    return file_name(f"mossy {spec['id']}")


# ---- the build ------------------------------------------------------------------------------------------------------
class Log:
    """Every step: what was asked, the answer (cut short), how long it took. Written to build.json as it goes."""

    def __init__(self, path: Path | None, spec: dict[str, Any]) -> None:
        self.path = path
        self.data: dict[str, Any] = {"id": spec.get("id"), "started": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": []}

    def step(self, kind: str, args: dict[str, Any], code: int, reply: dict[str, Any], seconds: float) -> None:
        text = json.dumps(reply, default=str)
        self.data["steps"].append(
            {"kind": kind, "args": _short(args), "status": code, "reply": text[:2000], "seconds": round(seconds, 2)}
        )
        self.flush()

    def note(self, **kv: Any) -> None:
        self.data.update(kv)
        self.flush()

    def flush(self) -> None:
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1, default=str))


def _short(args: dict[str, Any]) -> Any:
    text = json.dumps(args, default=str)
    return args if len(text) <= 600 else text[:600] + "…"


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
    from zpkt.live import als, config
    from zpkt.live.als import automate
    from zpkt.live.serum2.als import find_serum, set_state
    from zpkt.live.serum2.cli import _patched, find_preset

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
    from zpkt.app.client import AppClient

    spec = json.loads(spec_path.read_text())
    client = AppClient("agent")
    if not client.up():
        raise BuildFailed("the zpkt app is not running")
    out.mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps(spec, indent=1))
    return build(spec, lambda kind, args: client.submit(kind, args), out, edit_file=edit_set_file)
