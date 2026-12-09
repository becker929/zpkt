"""zpkt.engine: render an agent's song spec with MotL's `engine` in place of Ableton Live (MotL's roadmap, phase 5).

    zpkt build run SPEC.json --out DIR --engine "python3 -I MOTL/targets/engine.py"

The spec is the one zpkt.app.songbuild builds in Live through the app's bus; here nothing asks the app or Live. The
engine is a command that takes `PROJECT MIX [TRACK STEM]...` and writes 48 kHz float WAVs (its brief:
targets/engine/README.md in the MotL repo): the Python reference now, a compiled MotL program later. Its command is
the `--engine` option and nothing else: there is no default.

- `kits`: a kit's pads, read from Live's Drum Rack preset in the Core Library: each pad's pitch and the one sample it
  plays at velocity 100, and its choke group.
- `project`: the spec as the engine's project: notes from the patterns, paints and lines as the app writes them,
  the kits' samples and chokes, the bounce and stems, and the automation the engine can play.
- `render`: the kits, the project, the samples converted to 48 kHz (ffmpeg, cached in the build's folder), the
  engine run for the mix and the stems, and each file measured with the short sheet Live's bounce answers with
  (zpkt.audio.brief.short_sheet). build.json has the app path's shape, with `rendered_by: "engine"`.

What the engine cannot do is said in build.json, never dropped silently: `mapped` (an instrument as the engine's
synth, automation turned into its settings), `skipped` (Serum 2 presets, mods and params; automation it has no
setting for), `ignored` (each pad's own processing in the kit) and `dropped_notes` (notes past the song's end).
"""
