# Agent quickstart

Read this first. It is one page. The long docs are at the end.

## What zpkt is

zpkt is a Python package for making techno on a Mac. An agent changes the song, renders it and measures the render.
A person decides by ear. There are two ways to work, and neither is the default:

- **`zpkt daw`** is a DAW of its own, without a window. It works on a project made from a Live set. Live stays closed.
- **`zpkt ableton_live`** drives Ableton Live 12, in the set that is open there.

Use the one that the person asks for. If they have not said, look for `AGENTS.local.md` in the repo root, then ask.
Stay in that one: do not move a job from one to the other on your own.

Two parts serve both. `zpkt.audio` measures a render: loudness, true peak, dynamics, spectra. `zpkt.app` is the
interface, and the one door to Live: it queues, locks and records every change.

Run every command from the repo root with `uv run`.

## Working in `zpkt daw`

1. `zpkt daw import SET` makes a project from a Live set (a name or a path). `zpkt daw list` names the projects.
2. `zpkt daw plan PROJECT` says what it can render, and names each device that needs a stand-in.
3. `zpkt daw set PROJECT "Kick.volume=-3dB"` edits the project. The Live set is not touched.
   A plug-in's knob goes by its name: `"Kick bus/Decapitator.Drive+=10%"`. `zpkt daw knobs PROJECT "Kick bus/Decapitator"` lists them.
4. `zpkt daw render PROJECT --track Kick --start 0 --end 32` renders those beats. Without `--track` it renders Main.
   `--vary "Kick.volume=-6dB,-3dB"` makes a version per value in one run.
5. `zpkt daw save PROJECT "NAME"` keeps the song as a version. It holds no sound and is tiny, so save before a larger change.
   `zpkt daw open PROJECT NAME` goes back to it, and `zpkt daw compare PROJECT NAME` renders it beside the song.
6. `zpkt daw export PROJECT` renders the whole song into a file that stays. Other renders may be deleted later.
7. `zpkt daw export-set PROJECT FILE.als` writes the edited project as a new Live set.

On a rig in shadow mode, steps 3 and 4 also need the edit in plain words: `--prompt "lower the kick by 3 dB"`, one for
each thing. Use the person's own words where you have them. A small model reads each prompt, and its own edit is shown
under yours as an option. It is not applied. Where it differs from yours, tell the person, so that they can choose.

A device that only Live has, with no stand-in, stops the render. The answer names the track and the device. Tell the
person, or add a stand-in to the project's `substitutes.json`. The answer also says when it used sound that Live made
earlier (`made_by_live_earlier`). `src/zpkt/daw/README.md` has the rest.

## Working in Ableton Live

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
To suggest an alternative to hear, make a page with compare options (Pages, Compare): your user presses the pad.

## Never

1. In Live: never open your own connection to Live. Go through `zpkt app`. `--direct` skips it and is not recorded.
2. In Live: never work on an original project. Work on a copy. The set must be one of ours (its name starts with
   `zpkt_` by default).
3. Never believe a render worked until you have measured its peak. A silent bounce looks fine in every log.

## Building a song from a spec (an agent with no way into Live)

An agent that cannot reach the app (a sandboxed one) still makes music through ZPKT: it writes a song spec (tempo,
tracks with a kit or an instrument such as Serum 2 with a preset, step patterns and lines, bar-ranged automation,
what to bounce), and the builder makes it on the Mac as the agent: `zpkt build run SPEC.json --out DIR`. The
song is the agent's own (`song_mossy_<id>`), every step passes the app's checks, and DIR gets the bounced WAVs and
`build.json`, every step and its answer. The spec's shape is in the docstring of `src/zpkt/engine/spec.py`;
`zpkt build check SPEC.json` checks one.

`zpkt build run SPEC.json --out DIR --motl CMD` renders the same spec with MotL's `song` (CMD: the compiled
program, or `python3 -I <motl>/targets/song.py`) and touches no Live and no app (`src/zpkt/engine/`). Kits play
the samples of Live's own Drum Rack presets with each pad's tuning, volume and pan, every instrument is MotL's
one synth, and the files get the same sheets as a bounce. Automation of volume, pan, sends A and B, a synth's filter
cutoff and any effect's numbers is played; Serum 2 presets, mods and params and any other automation are skipped,
and `build.json` lists them (`skipped`, `ignored`).

The MotL path also takes fields the Live path refuses (MotL-only; `zpkt build check --motl SPEC.json`):
audio tracks of clips (`"clips": [{"file", "bar", "beat", "gain_db"}]`, the collage's cut files), group tracks
(`"group": ["Kick", "Rumble"]`), each track's `"effects"` (eq, compress with a sidechain `"key"`, saturate, delay,
reverb, limit), `"volume_db"`, `"pan"` and `"sends"` (`space`, `echo`), a kit's `"pads"` (tune, volume, pan), the
main's chain (`"main": {"effects": [...]}`), automation of an effect's number (`"effect": 1, "param": "hz"`), 64
tracks, 512 bars, and stems of groups and returns. The same docstring has every field and its range.

## Where the long docs are

| Need | Read |
|---|---|
| Install and a first export | [getting-started.md](getting-started.md) |
| Rules for editing this repo | [`../AGENTS.md`](../AGENTS.md) |
| The app: bus, web, API, Pages and compare options | [`../src/zpkt/app/README.md`](../src/zpkt/app/README.md) |
| `zpkt daw`: projects, stand-ins, renders, edits | [`../src/zpkt/daw/README.md`](../src/zpkt/daw/README.md) |
| Driving Live: modules, commands, settings | [`../src/zpkt/ableton_live/README.md`](../src/zpkt/ableton_live/README.md) |
| What crashes Live from LOM code | [`../agent/skills/ableton-guide/SKILL.md`](../agent/skills/ableton-guide/SKILL.md) |
| Measuring renders | [`../src/zpkt/audio/README.md`](../src/zpkt/audio/README.md) |
