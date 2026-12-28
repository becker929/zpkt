"""Build a song from a spec, through the app, as an agent: how Mossy makes music through ZPKT (becker929/zpkt#234).

Mossy never touches Live. It writes a spec; this builder, run on the Mac between Mossy's sessions, turns the spec into
a song of Mossy's own (song_mossy_<id>) by asking the app's bus for each step as the agent, so every step passes the
app's checks (zpkt.app.bus: the gate, the wrong-set guard, the lock, the lasting log) and the agent may do only what
zpkt.app.effects.OWN_SONG_MAY lets it do on a song of its own. Two steps are edits of the saved set file, because
Live's object model cannot make them: a Serum 2 preset (zpkt.ableton_live.serum2) and Arrangement automation
(zpkt.ableton_live.als.automate). For those the builder saves the song, backs the file up, edits it, and has the app open it
again (song.reload).

    zpkt build run SPEC.json --out DIR            build, bounce, and write DIR/build.json with every step
    zpkt build run SPEC.json --out DIR --engine CMD   render it with MotL's engine instead: no Live, no app
    zpkt build check SPEC.json [--engine]         check the spec only (for the engine: its fields too)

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

With `--engine CMD` (zpkt.engine) the same spec is rendered by MotL's `song` (CMD is its command: the compiled
program, or `python3 -I .../targets/song.py`, the reference; MotL's `engine` still renders a spec that uses no
engine-only field) and nothing asks Live or the app. The patterns, paints and lines become the same notes the app
would write; a kit's pads play the samples of Live's own Drum Rack preset (the one sample each pad plays at velocity
100, converted to 48 kHz with ffmpeg into DIR/samples, its choke groups, and its tuning, volume and pan); every
instrument (Operator, Serum 2, any) is the engine's one synth; the mix and the stems are measured with the same short
sheet as a bounce. It plays automation of a track's volume, pan and sends A and B, a synth's cutoff (Operator's
filter frequency, Serum 2's "Filter 1 Freq"), and an engine effect's numbers. It skips, and lists in build.json's
`skipped`, Serum 2's presets, mods and params and any other automation; the rest of each pad's own processing
(envelopes, filter, effects) is listed in `ignored`, and notes past the song's end in `dropped_notes`. build.json has
the same shape, with `rendered_by: "engine"`.

**Engine-only fields.** The engine also takes what the Live path cannot build from a spec; `zpkt build run` without
`--engine` refuses a spec that uses any of them, in one sentence that names them (`zpkt build check --engine` checks
for the engine). The engine path takes up to 64 tracks (groups included), 512 bars and any number of stems: tracks,
groups, "space" or "echo" (the returns, Live's A and B).

    {"name": "Synths", "clips": [{"file": "cuts/saw.wav", "bar": 1, "beat": 2, "gain_db": -6}]}
        an audio track (zpkt's collage lane): each clip plays its file whole, unwarped, from its bar and beat (beats
        into the bar, default 0), at its gain (-70 to 24 dB, default 0). A file that is not absolute is relative to
        the spec's folder; one that is not a 48 kHz WAV is converted into DIR/samples.
    {"name": "Drums", "group": ["Kick", "Hats"]}
        a group track and the tracks it holds: they go into it, not into the main. Groups may hold groups.
    "volume_db": -3, "pan": -0.2, "sends": {"space": 0.15, "echo": 0.05}
        any track's fader (-70 to 6 dB; -70 is silence), balance (-1 to 1) and sends to the returns (0 to 1).
    "effects": [{"kind": "eq", "type": "peak", "hz": 300, "gain_db": -6, "q": 1.2}, ...]
        any track's chain, in order, up to 8 effects, each the engine's own with its numbers:
        eq: "type" (peak, low_shelf, high_shelf, low_pass, high_pass), "hz" 20..20000, "gain_db" -24..24 (0), "q"
            0.1..10 (0.707);
        compress: "threshold_db" -60..0, "ratio" 1..20, "attack_ms" 0.1..500 (10), "release_ms" 1..5000 (100),
            "makeup_db" 0..24 (0), and "key": a track (a group too) whose signal it listens to, a sidechain;
        saturate: "drive_db" 0..36, "mix" 0..1 (1);  delay: "time_ms" 1..2000, "feedback" 0..0.95, "mix" 0..1;
        reverb: "size", "damping", "mix", each 0..1;  limit: "ceiling_db" -30..0, "release_ms" 1..5000.
        (A default in brackets; a number without one must be given.) No group or key may need itself.
    "pads": {"36": {"tune": -2, "volume_db": -3, "pan": 0.1}}
        a kit's pads, by pitch: semitones, dB and balance added to what the kit's preset sets.
    "main": {"effects": [{"kind": "eq", "type": "high_pass", "hz": 30}, {"kind": "limit", "ceiling_db": -1.5,
             "release_ms": 60}]}
        the main's chain, as a track's: the master bus.
    {"track": "Kick", "effect": 1, "param": "hz", "bars": [1, 8], "points": [[0, 200], [32, 400]]}
        automation of an effect's number: "effect" is its place in the track's "effects" (from 1), "param" the
        number's name, the values in its units; "track": "Main" is the main's chain (unless a track is called
        "Main"). "shape" as for any automation.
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

# ---- engine-only fields: zpkt.engine renders them, the Live path refuses them ----------------------------------------
ENGINE_TRACKS = 64  # MotL's song: tracks, groups included
ENGINE_BARS = 512
RETURNS = ("space", "echo")  # Live's returns A and B
MAIN = "Main"  # automation's "track" for the main's effects (unless a track has that name)
MAX_EFFECTS = 8  # a chain's, the main's included
EQ_TYPES = ("peak", "low_shelf", "high_shelf", "low_pass", "high_pass")
# Each effect's numbers in the order of the engine's line: (field, lowest, highest, default; None: the spec gives it).
EFFECTS: dict[str, tuple[tuple[str, float, float, float | None], ...]] = {
    "eq": (("hz", 20, 20000, None), ("gain_db", -24, 24, 0.0), ("q", 0.1, 10, 0.707)),
    "compress": (
        ("threshold_db", -60, 0, None), ("ratio", 1, 20, None), ("attack_ms", 0.1, 500, 10.0),
        ("release_ms", 1, 5000, 100.0), ("makeup_db", 0, 24, 0.0),
    ),
    "saturate": (("drive_db", 0, 36, None), ("mix", 0, 1, 1.0)),
    "delay": (("time_ms", 1, 2000, None), ("feedback", 0, 0.95, None), ("mix", 0, 1, None)),
    "reverb": (("size", 0, 1, None), ("damping", 0, 1, None), ("mix", 0, 1, None)),
    "limit": (("ceiling_db", -30, 0, None), ("release_ms", 1, 5000, None)),
}  # fmt: skip
PAD = {"tune": (-48.0, 48.0), "volume_db": (-70.0, 6.0), "pan": (-1.0, 1.0)}  # semitones, dB, balance
VOLUME_DB, PAN, SEND, CLIP_GAIN_DB = (-70.0, 6.0), (-1.0, 1.0), (0.0, 1.0), (-70.0, 24.0)
CLIP_FIELDS = ("file", "bar", "beat", "gain_db")
TRACK_FIELDS = ("clips", "group", "effects", "volume_db", "pan", "sends", "pads")  # a track's engine-only fields


class SpecError(ValueError):
    """What is wrong with a spec, every problem at once."""


class BuildFailed(RuntimeError):
    """A step the app refused or that failed; the build log says which."""


Submit = Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]


# ---- the spec -------------------------------------------------------------------------------------------------------
def check(spec: Any, engine: bool = False) -> list[str]:
    """Every problem with the spec, in words; [] when it can be built. Checks the shape only: Live and the app check
    the rest when the steps run (a kit that is not there, a pattern of the wrong size). `engine`: for zpkt.engine,
    which also takes the engine-only fields (audio tracks, groups, effects, levels, pads, the main, effect
    automation, any number of stems), 64 tracks and 512 bars; without it a spec that uses one is refused, in one
    sentence that names them."""
    p: list[str] = []
    if not isinstance(spec, dict):
        return ["the spec is a JSON object"]
    max_tracks, max_bars = (ENGINE_TRACKS, ENGINE_BARS) if engine else (MAX_TRACKS, MAX_BARS)
    if not isinstance(spec.get("id"), str) or not ID.match(spec["id"]):
        p.append("'id' is 1 to 32 lower-case letters, digits and dashes, starting with a letter or digit")
    tempo = spec.get("tempo")
    if not isinstance(tempo, int | float) or isinstance(tempo, bool) or not 40 <= tempo <= 300:
        p.append("'tempo' is a number of BPM from 40 to 300")
    bars = spec.get("bars")
    if not isinstance(bars, int) or isinstance(bars, bool) or not 1 <= bars <= max_bars:
        p.append(
            f"'bars' is a whole number from 1 to {max_bars}" + ("" if engine else f" ({ENGINE_BARS} with --engine)")
        )
        bars = max_bars
    tracks = spec.get("tracks")
    if not isinstance(tracks, list) or not 1 <= len(tracks) <= max_tracks:
        p.append(
            f"'tracks' is a list of 1 to {max_tracks} tracks" + ("" if engine else f" ({ENGINE_TRACKS} with --engine)")
        )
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
        given = [bool(isinstance(kit, str) and kit.strip()), bool(isinstance(inst, str) and inst.strip())]
        if engine:
            given += ["clips" in t, "group" in t]
            if sum(given) != 1:
                p.append(f"{where}: give 'kit', 'instrument', 'clips' (an audio track) or 'group', one of them")
        elif "clips" not in t and "group" not in t and given[0] == given[1]:  # those two: refused below, engine-only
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
        if engine and (t.get("patterns") or t.get("lines")) and ("clips" in t or "group" in t):
            p.append(f"{where}: an audio track or a group plays no 'patterns' or 'lines'")
    if engine:
        p += _check_engine(spec, [t for t in tracks if isinstance(t, dict)], names, bars)
    for i, a in enumerate(spec.get("automation") or [], 1):
        where = f"automation {i}"
        main = engine or (isinstance(a, dict) and "effect" in a)  # else the Live path refuses 'effect' below
        if not isinstance(a, dict) or a.get("track") not in names | ({MAIN} if main else set()):
            p.append(f"{where}: 'track' is one of the spec's tracks" + (f" (or {MAIN!r}, the main)" if engine else ""))
            continue
        b = a.get("bars")
        if not (isinstance(b, list) and len(b) == 2 and all(_bar_ok(x, bars) for x in b) and b[0] <= b[1]):
            p.append(f"{where}: 'bars' is [first, last] within 1..{bars}")
        if "effect" in a and engine:
            pass  # checked with the chains (_check_engine)
        elif not isinstance(a.get("param"), str) or ("device" not in a and "effect" not in a):
            p.append(f"{where}: needs 'device' and 'param'")
        elif engine and a["track"] == MAIN and MAIN not in names:
            p.append(f"{where}: the main takes only its effects' automation ('effect' and 'param')")
        pts = a.get("points")
        if not (isinstance(pts, list) and pts and all(isinstance(x, list) and len(x) == 2 for x in pts)):
            p.append(f"{where}: 'points' is a list of [beat from the first bar, value]")
    bounce = spec.get("bounce") or {}
    if not isinstance(bounce, dict):
        p.append("'bounce' is an object")
    else:
        stems = bounce.get("stems", [])
        # the returns and more than four stems are engine-only: the Live path says so below, in its own sentence
        if not isinstance(stems, list) or not all(isinstance(s, str) and (s in names or s in RETURNS) for s in stems):
            p.append(
                "'bounce'.'stems' is a list of the spec's track names (groups too), 'space' or 'echo'"
                if engine
                else f"'bounce'.'stems' is a list of up to {MAX_STEMS} of the spec's track names"
            )
        b = bounce.get("bars", [1, bars])
        if not (isinstance(b, list) and len(b) == 2 and all(_bar_ok(x, bars) for x in b) and b[0] <= b[1]):
            p.append(f"'bounce'.'bars' is [first, last] within 1..{bars}")
    if not engine:
        used = engine_only(spec)
        if used:
            them = ", ".join(used[:-1]) + (" and " if len(used) > 1 else "") + used[-1]
            p.append(
                f"{them} {'is' if len(used) == 1 else 'are'} engine-only: Live cannot build "
                f"{'it' if len(used) == 1 else 'them'} from a spec, so render with --engine (zpkt.engine) or take "
                f"{'it' if len(used) == 1 else 'them'} out"
            )
    return p


def engine_only(spec: Any) -> list[str]:
    """The engine-only fields the spec uses, each in words with where it is ("'clips' (tracks 'Synths', 'Voices')"),
    in the order of TRACK_FIELDS, then the main, automation and the bounce."""
    if not isinstance(spec, dict):
        return []
    used: list[str] = []
    tracks = [t for t in spec.get("tracks") or [] if isinstance(t, dict)]
    for k in TRACK_FIELDS:
        on = [repr(t.get("name")) for t in tracks if k in t]
        if on:
            used.append(f"{k!r} (track{'s' if len(on) > 1 else ''} {', '.join(on)})")
    if "main" in spec:
        used.append("'main'")
    effects = [str(i) for i, a in enumerate(spec.get("automation") or [], 1) if isinstance(a, dict) and "effect" in a]
    if effects:
        used.append(f"'effect' (automation {', '.join(effects)})")
    bounce = spec.get("bounce")
    stems = bounce.get("stems") if isinstance(bounce, dict) else None
    if isinstance(stems, list):
        names = {t.get("name") for t in spec.get("tracks") or [] if isinstance(t, dict)}
        returns = [s for s in stems if s in RETURNS and s not in names]
        if returns:
            used.append(f"'bounce'.'stems' of the returns {returns}")
        if len(stems) > MAX_STEMS:
            used.append(f"{len(stems)} 'bounce'.'stems' (Live's bounce takes {MAX_STEMS})")
    return used


def _number(x: Any, lo: float, hi: float) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and lo <= x <= hi


def _check_effect(e: Any, where: str, names: set[str], own: str | None) -> list[str]:
    """An effect of a chain ({"kind", its numbers, "type" for an eq, "key" for a compressor}); `own` is the track
    whose chain it is (None: the main)."""
    if not isinstance(e, dict) or e.get("kind") not in EFFECTS:
        return [f"{where}: an effect is {{'kind': one of {', '.join(EFFECTS)}, and its numbers}}"]
    kind = str(e["kind"])
    fields = EFFECTS[kind]
    p: list[str] = []
    allowed = {
        "kind",
        *(f for f, _, _, _ in fields),
        *(("type",) if kind == "eq" else ()),
        *(("key",) if kind == "compress" else ()),
    }
    extra = sorted(str(k) for k in e if k not in allowed)
    if extra:
        p.append(
            f"{where}: {kind} has no {', '.join(map(repr, extra))}; it takes {', '.join(sorted(allowed - {'kind'}))}"
        )
    if kind == "eq" and e.get("type") not in EQ_TYPES:
        p.append(f"{where}: an eq's 'type' is one of {', '.join(EQ_TYPES)}")
    for f, lo, hi, default in fields:
        if f not in e and default is not None:
            continue
        if not _number(e.get(f), lo, hi):
            p.append(f"{where}: {kind}'s {f!r} is a number from {lo:g} to {hi:g}")
    if "key" in e and (not isinstance(e["key"], str) or e["key"] not in names or e["key"] == own):
        p.append(f"{where}: 'key' (the sidechain) is another of the spec's tracks")
    return p


def _check_engine(spec: dict[str, Any], tracks: list[dict[str, Any]], names: set[str], bars: int) -> list[str]:
    """The engine-only fields: clips, groups, effects and keys, levels and sends, pads, the main, effect automation;
    and that no group or sidechain needs itself."""
    p: list[str] = []
    needs: dict[str, list[str]] = {}
    held: dict[str, str] = {}
    chains: dict[str, list[Any]] = {}
    for i, t in enumerate(tracks, 1):
        name = str(t.get("name"))
        where = f"track {i} ({name!r})"
        need = needs.setdefault(name, [])
        clips = t.get("clips")
        if "clips" in t and not isinstance(clips, list):
            p.append(f"{where}: 'clips' is a list of {{'file', 'bar', 'beat', 'gain_db'}}")
        for j, c in enumerate(clips if isinstance(clips, list) else [], 1):
            at = f"{where}, clip {j}"
            if not isinstance(c, dict) or not isinstance(c.get("file"), str) or not c["file"].strip():
                p.append(f"{at}: {{'file': a sound file, 'bar': 1..{bars}, 'beat': beats into the bar, 'gain_db'}}")
                continue
            extra = sorted(str(k) for k in c if k not in CLIP_FIELDS)
            if extra:
                p.append(f"{at}: a clip has no {', '.join(map(repr, extra))}; it takes {', '.join(CLIP_FIELDS)}")
            if not _bar_ok(c.get("bar"), bars):
                p.append(f"{at}: 'bar' is a bar from 1 to {bars}")
            if "beat" in c and not _number(c["beat"], 0, 1e6):
                p.append(f"{at}: 'beat' is beats from the bar's start, 0 or more")
            if "gain_db" in c and not _number(c["gain_db"], *CLIP_GAIN_DB):
                p.append(f"{at}: 'gain_db' is a number from {CLIP_GAIN_DB[0]:g} to {CLIP_GAIN_DB[1]:g}")
        if "group" in t:
            members = t["group"]
            if not isinstance(members, list) or not all(isinstance(m, str) and m in names for m in members):
                p.append(f"{where}: 'group' is a list of the spec's tracks it holds")
                members = []
            for m in members:
                if m == name:
                    p.append(f"{where}: a group cannot hold itself")
                elif m in held:
                    p.append(f"{where}: {m!r} is in the group {held[m]!r} already")
                else:
                    held[m] = name
                    need.append(m)
        for k, (lo, hi) in (("volume_db", VOLUME_DB), ("pan", PAN)):
            if k in t and not _number(t[k], lo, hi):
                p.append(f"{where}: {k!r} is a number from {lo:g} to {hi:g}")
        sends = t.get("sends", {})
        if not isinstance(sends, dict) or not all(k in RETURNS and _number(v, *SEND) for k, v in sends.items()):
            p.append(f"{where}: 'sends' is {{'space': 0..1, 'echo': 0..1}}")
        pads = t.get("pads", {})
        if "pads" in t and not t.get("kit"):
            p.append(f"{where}: 'pads' are a kit's")
        elif not isinstance(pads, dict):
            p.append(f"{where}: 'pads' is {{pitch: {{'tune', 'volume_db', 'pan'}}}}")
        else:
            for pitch, pad in pads.items():
                at = f"{where}, pad {pitch}"
                if not str(pitch).isdigit() or not 0 <= int(pitch) <= 127:
                    p.append(f"{at}: a pad's key is its pitch, 0 to 127")
                elif not isinstance(pad, dict) or not pad:
                    p.append(f"{at}: a pad is {{'tune', 'volume_db', 'pan'}}")
                else:
                    for k, v in pad.items():
                        if k not in PAD or not _number(v, *PAD[k]):
                            ranges = ", ".join(f"{n!r} {lo:g} to {hi:g}" for n, (lo, hi) in PAD.items())
                            p.append(f"{at}: {k!r} is not a pad's setting ({ranges})")
        chain = t.get("effects", [])
        if not isinstance(chain, list) or len(chain) > MAX_EFFECTS:
            p.append(f"{where}: 'effects' is a list of up to {MAX_EFFECTS} effects")
            chain = []
        chains[name] = chain
        for j, e in enumerate(chain, 1):
            p += _check_effect(e, f"{where}, effect {j}", names, name)
            if isinstance(e, dict) and e.get("key") in names and e.get("key") != name:
                need.append(str(e["key"]))
    main = spec.get("main")
    if "main" in spec:
        chain = main.get("effects", []) if isinstance(main, dict) else None
        if not isinstance(chain, list) or len(chain) > MAX_EFFECTS or set(main or {}) - {"effects"}:
            p.append(f"'main' is {{'effects': up to {MAX_EFFECTS} effects}}")
            chain = []
        for j, e in enumerate(chain, 1):
            p += _check_effect(e, f"main, effect {j}", names, None)
        if MAIN not in names:
            chains[MAIN] = chain
    chains.setdefault(MAIN, [])
    loop = _loop(needs)
    if loop:
        p.append(f"the groups and sidechain keys make a loop: {' needs '.join(map(repr, loop))}")
    for i, a in enumerate(spec.get("automation") or [], 1):
        if not isinstance(a, dict) or "effect" not in a or a.get("track") not in chains:
            continue
        where, chain = f"automation {i}", chains[str(a["track"])]
        n = a["effect"]
        if not chain:
            p.append(f"{where}: {a['track']!r} has no 'effects' to automate")
            continue
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= len(chain):
            p.append(f"{where}: 'effect' is the effect's place in {a['track']!r}'s effects, 1 to {len(chain)}")
            continue
        e = chain[n - 1]
        fields = [f for f, _, _, _ in EFFECTS[e["kind"]]] if isinstance(e, dict) and e.get("kind") in EFFECTS else []
        if a.get("param") not in fields:
            p.append(f"{where}: 'param' is one of effect {n}'s numbers: {', '.join(fields)}")
        if "device" in a:
            p.append(f"{where}: an effect's automation has 'effect' and 'param', no 'device'")
    return p


def _loop(needs: dict[str, list[str]]) -> list[str]:
    """A loop among what each track needs worked out first (a group its tracks, a keyed compressor its key), as
    [a, b, ..., a]; [] when there is none."""
    state: dict[str, int] = {}  # 1: on the path, 2: done
    path: list[str] = []

    def visit(n: str) -> list[str]:
        state[n] = 1
        path.append(n)
        for m in needs.get(n, []):
            if state.get(m) == 1:
                return [*path[path.index(m) :], m]
            if m not in state:
                found = visit(m)
                if found:
                    return found
        state[n] = 2
        path.pop()
        return []

    for n in needs:
        if n not in state:
            found = visit(n)
            if found:
                return found
    return []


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
    from zpkt.app.client import AppClient

    spec = json.loads(spec_path.read_text())
    client = AppClient("agent")
    if not client.up():
        raise BuildFailed("the zpkt app is not running")
    out.mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps(spec, indent=1))
    return build(spec, lambda kind, args: client.submit(kind, args), out, edit_file=edit_set_file)
