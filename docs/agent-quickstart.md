# Agent quickstart

Read this first. It is one page. The long docs are at the end.

## What zpkt is

zpkt is a Python package for making techno in Ableton Live 12 on a Mac. An agent changes the set, renders it and
measures the render. A person decides by ear. There are three parts:

- `zpkt.app` is the one door to Live. It queues, locks and records every change.
- `zpkt.ableton_live` drives Live: run code against the open set, set knobs, export audio.
- `zpkt.audio` measures a render: loudness, true peak, dynamics, spectra.

## Five commands

Run them from the repo root with `uv run`.

1. `zpkt app` starts the app. Leave it running in its own terminal. Changes to Live need it.
2. `zpkt ableton_live check` says which set is in front and whether a dialog is open. Run it before you act.
3. `zpkt ableton_live exec "result = song.tempo"` runs Python against Live's object model. Keep each call short.
4. `zpkt ableton_live export take.wav --start 8 --length 32` renders 32 beats from beat 8 through Live's Export dialog.
5. `zpkt audio measure take.wav` measures the file. Add `--json` for data. Add `--bars` for the tempo, where bar 1 starts, each bar's level in four bands and broadband, and
   the sections: boundaries (a 2-bar step of 2.5 dB or more, `--min-jump` to change it), graded builds, and whether
   the boundaries fall on 8-bar phrases (a permutation p-value). `--bpm` and `--anchor` set the grid by hand.

`zpkt ableton_live ping` tests the connection. Reads and `ping` work without the app.

If `ZPKT_AGENT=1` is set, you are an agent: you may read and make pages (`zpkt page make`), and the `zpkt ableton_live`
commands that change Live refuse you. To change values or devices, send the app one batch (`live.change`, the
`change_live` tool in Ask: `src/zpkt/app/README.md`, "A batch of changes"). To remove a device, make a track or run
code in Live, propose the batch (`propose_live` in Ask): your user taps "Do it" in the chat and the app runs it.
To suggest an alternative to hear, make a page with compare states (Pages, Compare): your user presses the pad.

## Never

1. Never open your own connection to Live. Go through `zpkt app`. `--direct` skips it and is not recorded.
2. Never work on an original project. Work on a copy. The set must be one of ours (its name starts with
   `zpkt_` by default).
3. Never believe a render worked until you have measured its peak. A silent bounce looks fine in every log.

## Building a song from a spec (an agent with no way into Live)

An agent that cannot reach the app (a sandboxed one) still makes music through ZPKT: it writes a song spec (tempo,
tracks with a kit or an instrument such as Serum 2 with a preset, step patterns and lines, bar-ranged automation,
what to bounce), and the builder makes it on the Mac as the agent: `zpkt build run SPEC.json --out DIR`. The
song is the agent's own (`song_mossy_<id>`), every step passes the app's checks, and DIR gets the bounced WAVs and
`build.json`, every step and its answer. The spec's shape is in the docstring of `src/zpkt/app/songbuild.py`;
`zpkt build check SPEC.json` checks one.

`zpkt build run SPEC.json --out DIR --engine CMD` renders the same spec with MotL's `song` (CMD: the compiled
program, or `python3 -I <motl>/targets/song.py`) and touches no Live and no app (`src/zpkt/engine/`). Kits play
the samples of Live's own Drum Rack presets with each pad's tuning, volume and pan, every instrument is the engine's
one synth, and the files get the same sheets as a bounce. Automation of volume, pan, sends A and B, a synth's filter
cutoff and any effect's numbers is played; Serum 2 presets, mods and params and any other automation are skipped,
and `build.json` lists them (`skipped`, `ignored`).

The engine path also takes fields the Live path refuses (engine-only; `zpkt build check --engine SPEC.json`):
audio tracks of clips (`"clips": [{"file", "bar", "beat", "gain_db"}]`, the collage's cut files), group tracks
(`"group": ["Kick", "Rumble"]`), each track's `"effects"` (eq, compress with a sidechain `"key"`, saturate, delay,
reverb, limit), `"volume_db"`, `"pan"` and `"sends"` (`space`, `echo`), a kit's `"pads"` (tune, volume, pan), the
main's chain (`"main": {"effects": [...]}`), automation of an effect's number (`"effect": 1, "param": "hz"`), 64
tracks, 512 bars, and stems of groups and returns. The songbuild docstring has every field and its range.

## Where the long docs are

| Need | Read |
|---|---|
| Install and a first export | [getting-started.md](getting-started.md) |
| Rules for editing this repo | [`../CLAUDE.md`](../CLAUDE.md) |
| The app: bus, web, API, Pages and compare states | [`../src/zpkt/app/README.md`](../src/zpkt/app/README.md) |
| Driving Live: modules, commands, settings | [`../src/zpkt/ableton_live/README.md`](../src/zpkt/ableton_live/README.md) |
| What crashes Live from LOM code | [`../agent/skills/ableton-guide/SKILL.md`](../agent/skills/ableton-guide/SKILL.md) |
| Measuring renders | [`../src/zpkt/audio/README.md`](../src/zpkt/audio/README.md) |

## A render without opening the set in Live

`zpkt daw import SET`, then `zpkt daw render SET --track NAME --start 0 --end 32`: the DAW of our own renders what it can itself, in parallel and from its cache. It does not go to Live by default: a stage that is only Live's and not yet cached stops the render, which names it; `--ableton-live` lets it make the trip. `zpkt daw plan SET` says which; `src/zpkt/daw/README.md` has the rest.
