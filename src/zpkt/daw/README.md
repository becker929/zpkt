# zpkt.daw: a DAW of our own, without a window

zpkt.daw owns the project, the plug-ins and the render. It asks Live only for what only Live can do (Live's own
devices and instruments, warped clips), by handing it a small set made for that one job. Each thing Live still does
is a thing to take over later, and nothing is taken over until our sound has been checked against Live's.

```bash
zpkt daw import song_HW003_drums          # a project from a Live set (name or path)
zpkt daw plan song_HW003_drums            # what is ours, what still goes to Live
zpkt daw render song_HW003_drums --end 32 # Main, beats 0 to 32, 32-bit float WAV
zpkt daw check song_HW003_drums --plugins --end 32   # each hosted plug-in against Live
zpkt daw trust                            # which plug-ins the engine hosts itself
zpkt daw status                           # running, done, failed; also the page at /daw/ of the app
```

## How a render works

1. **The project** (`model.py`, `importer.py`) is a folder: `project.json` (tracks, clips, devices, faders, sends,
   routing) and `blobs/` (each plug-in's saved state and each Live device's XML, named by hash). The importer reads
   an `.als` without Live. The Live set stays the place where music is written; import again after a change.
2. **The plan** (`plan.py`) cuts each track's chain into stages. A stage is `ours` (plug-ins we host and trust) or
   `live` (everything else). A plain unwarped clip is played by us; a warped clip, an instrument of Live's or a
   MIDI track whose instrument we do not trust is a source stage for Live.
3. **The render** (`render.py`) turns stages into jobs. A job's fingerprint is computed from its description (the
   engine version, the range, the clips, the devices' blobs and the fingerprints of its inputs), before any audio
   exists. A job whose file is in `cache/` is not run again: after an edit only what depends on it is rendered.
   Jobs of ours run in parallel, one process per plug-in chain.
4. **Live's stages** (`livepatch.py`) go out in waves. All Live stages that are ready are written as one patch set
   (`lab_dawpatch_a.als` beside the source set): one track per stage, holding the original track (a source stage)
   or our audio as an unwarped clip followed by the original devices. Live exports all tracks at once and each
   file goes into the cache. The set that was in front is opened again. Everything goes through the zpkt app.
5. **Mixing** (faders, balance, groups, sends, returns, Main) is ours.

## Plug-in hosting

| Kind | Host | Notes |
|---|---|---|
| VST2 | `vst2.py`, our own (ctypes) | state from the set's chunk or parameter list; tempo and position answered |
| VST3 | `vst3.py`, our own (ctypes) | processor only; state from the set; notes and tempo given per block |
| Audio Unit | pedalboard | no transport; none of our sets use one yet |

`host.py` runs a chain the way Live does. What we measured Live doing, and now do too:

- Clips and notes start on the next whole sample (`ceil`), never the nearest.
- An unfaded clip edge is not a hard cut: Live fades it over 4 ms with a smoothstep curve, evaluated every 32
  samples (measured at 44.1 kHz only).
- An export runs plug-ins in offline mode, and they have already run in the open set: we give each one a second
  of silence first.
- Plug-in delay is compensated by what the plug-in reports at Live's device rate (48 kHz), not the export rate.
- Some plug-ins apply their state only on the main run loop: we turn it after setting state.

## Trust: what is checked, and what the verdicts mean

`validate.plugins` runs each hosted plug-in twice in Live (two separate loads) and once in our host, all fed the
signal that really reaches it in the song, and compares them. `validate.tracks` compares a whole track.

| Verdict | Meaning |
|---|---|
| exact | residual below -90 dB: the same audio |
| inaudible | residual below -60 dB |
| same sound | Live does not repeat itself either, and we differ from Live no more than Live does |
| close, differs | not ours yet |

`trust.py` keeps the verdicts per plug-in for the whole rig (`<data_dir>/daw/trust.json`). A plug-in is hosted by
us only while every check of it passed; otherwise its stage goes to Live, which is always right. A person can
decide the other way: `zpkt daw trust "Serum 2 (vst3)" --ours`.

Every render's files and every check's numbers go into the audio log (`logbook.py`).

## What Live still does (the list to shrink)

- All of Live's own devices. In the first set imported they are most of the chain: EQ Eight, Utility, Compressor,
  Saturator, Auto Filter, Glue Compressor. Taking over EQ Eight and Utility first removes the most Live stages.
- Warped clips, clips with explicit fades or pitch, Live's instruments, frozen tracks.
- Tracks with automation (mixer or device): the plan names them (`whole`), the render does not handle them yet.
- Plug-ins not yet matching: Serum 2 (its controller state is not applied), SSL FlexVerb, Supermassive as VST2.

## Known gaps

The pan law (3 dB) is a guess not yet checked against Live. Sends, returns and Main have not been checked end to
end. Live crashed loading one patch set (24 stages, 26 December 2026); the Live door now says so and keeps the
set (`<project>/patch/<time>/refused.als`), but the cause is not found.

## Modules

| Module | What |
|---|---|
| `model` | the project folder, blobs, fingerprints |
| `importer` | `.als` to project |
| `plan` | stages, coverage |
| `render` | jobs, cache, parallel run, mixing |
| `host`, `vst2`, `vst3` | plug-in hosting |
| `livepatch` | patch sets and the door to Live |
| `validate`, `trust` | our sound against Live's; which plug-ins are ours |
| `runs`, `logbook`, `cli` | run records, the audio log, `zpkt daw` |
