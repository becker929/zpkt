"""zpkt.engine: render an agent's song spec with MotL's `song` in place of Ableton Live (MotL's roadmap, phase 6).

    zpkt build run SPEC.json --out DIR --engine "python3 -I MOTL/targets/song.py"

The spec is the one zpkt.app.songbuild builds in Live through the app's bus, plus the engine-only fields the Live
path refuses (audio tracks with clips, groups, effects with sidechain keys, levels and sends, pads, the main's chain,
automation of an effect's numbers; zpkt.engine.spec has them); here nothing asks the app or Live. The engine is
a command that takes `PROJECT MIX [NAME STEM]...` and writes 48 kHz float WAVs (its brief: targets/song/README.md in
the MotL repo; MotL's `engine`, targets/engine/README.md, still renders a spec with no engine-only field, up to four
stems): the Python reference now, a compiled MotL program later. Its command is the `--engine` option and nothing
else: there is no default.

- `spec`: the song spec's fields, limits and check, which the app's builder uses too.
- `kits`: a kit's pads, read from Live's Drum Rack preset in the Core Library: each pad's pitch, the one sample it
  plays at velocity 100, its choke group, and its tuning, volume and pan as the preset sets them.
- `project`: the spec as the engine's project: tracks of four kinds (kit, synth, audio, group) and their routes;
  notes from the patterns, paints and lines as the app writes them; the kits' samples, chokes and pads; the audio
  tracks' clips; each chain of effects (the main's too), fader, balance and sends; the bounce and stems; and the
  automation the engine can play.
- `render`: the kits, the project, the samples and clip files converted to 48 kHz (ffmpeg, cached in the build's
  folder), the engine run for the mix and the stems, and each file measured with the short sheet Live's bounce
  answers with (zpkt.audio.brief.short_sheet). build.json has the app path's shape, with `rendered_by: "engine"`.

What the engine cannot do is said in build.json, never dropped silently: `mapped` (an instrument as the engine's
synth, automation turned into its settings, pads, clips, groups and chains), `skipped` (Serum 2 presets, mods and
params; automation it has no setting for), `ignored` (the rest of each pad's own processing in the kit) and
`dropped_notes` (notes past the song's end).
"""
