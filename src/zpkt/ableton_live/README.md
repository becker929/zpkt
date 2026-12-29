# zpkt.ableton_live: drive Ableton Live

`zpkt.ableton_live` (until 24 Nov 2026 the `zpkt ableton_live` package; `zpkt ableton_live` still works as a command and an import) turns intent into changes in Ableton Live 12 and audio out of it. It is a library first
(set knobs in the open set, export a short loop, pack several variants into one render) and a CLI
for shells, agents and hotkeys.

New here? [`docs/getting-started.md`](../../../docs/getting-started.md) installs the Remote Script and
gets you to a first export.

Everything that touches Live goes through two channels: the LOM, over the AbletonLiveMCP Remote
Script on 127.0.0.1:16619 (`zpkt.ableton_live.transport`), and the GUI, over AppleScript, only for what
the LOM cannot do: time edits, saving, the Export dialog (`zpkt.ableton_live.ui`). Each Live step is
guarded: before and after it, `session.check` makes sure no dialog is open, one of our sets is in
front and the LOM answers, and stops the run on anything else.

## Common asks, one command each

Look here before writing LOM code or reading a module. If an ask is missing and took more than one command, add
the command and a row.

| Ask | Command |
|---|---|
| Has a track's sound changed since it was measured? (a fingerprint per track, group, return and the mix; where each track's clips are) | `zpkt.ableton_live.soundstate.states(conn)` (the app keeps measurements by it: `zpkt.audio.audiolog`, the agent's `audio_known`) |
| What is messy in a MIDI clip's notes, and clean it (legato, phrases back on their figure, quantize, ghost notes) | `zpkt.ableton_live.tidy.look(notes, length, beats_per_bar, bar1)`, `tidy.apply(notes, ops, ...)` (no Live; the app's `midi.look` / `midi.tidy` read and write one clip, one History row) |
| Build a whole song from a spec, as an agent, and bounce it (a song of the agent's own, `song_mossy_<id>`) | `zpkt build run SPEC.json --out DIR` (`check SPEC.json` first; the spec is in zpkt.engine.spec); add `--motl CMD` to render it with MotL and no Live (zpkt.engine) |
| Is Live there, which set is in front? | `zpkt ableton_live check` |
| Open a set (saving the one in front) | `zpkt ableton_live open NAME` (`--no-save` discards it: answers Don't Save) |
| Load a set from its file again, even the one in front (discards unsaved changes) | `zpkt ableton_live reopen [NAME]` |
| What mix does a saved set hold? What differs between two saved sets? | `zpkt ableton_live als mix FILE [--against OTHER]` (offline, Live untouched) |
| Live crashed: what does its crash report say? | `zpkt ableton_live als crash` (the start of the newest report; `--all`: a line for each, with where in Live it was, so the same crash shows; Live untouched) |
| Automate a knob or fader over some bars (a filter sweep, a kick scoop) in the Arrangement | `zpkt ableton_live als automate SET.als OUT.als --spec writes.json --undo undo.json` (offline: ramps and steps over bounded bars, `als check`ed; load OUT on a copy; `zpkt.ableton_live.als.automate`) |
| Save the set (an explicit save, not Live's backup) | `zpkt ableton_live save [--as NAME] [--state NAME]` |
| Is sound getting from Live to the page? Which stretch breaks? | `zpkt app check-audio` (a 400 Hz test tone through every stage; `src/zpkt/app/README.md`, "Checking the sound's way") |
| Read Live's meters as numbers (Main and tracks), keep and restore the transport | `zpkt.ableton_live.probe`: `meters`, `listen`, `hold`, `put_back`, `loop_play`; `db` turns a meter's 0..1 into dBFS by a measured table |
| See whether Live's window shows sound, without a model | `zpkt.ableton_live.screenmeter`: `snapshot` twice (with sound, without), then `lit` |
| Keep the whole mix (every fader, send, mute, device value) | `zpkt ableton_live checkpoint take NAME` (about 3 s) |
| What changed since then? / Does Live match a recipe? | `zpkt ableton_live checkpoint diff NAME [OTHER]` (a recipe .json with a `"desk"` works) |
| Put a kept mix (or a recipe's desk) back | `zpkt ableton_live checkpoint put NAME [--only TRACK]` |
| Which mixes are kept for this set? | `zpkt ableton_live checkpoint ls` |
| What is this value: its range, unit, steps, default? | `zpkt ableton_live describe "TRACK/DEVICE/PARAM" ...` (state keys; one call for up to 32) |
| What is selected in Live? | `zpkt ableton_live selection` (track, device and parameter as a state key) |
| Will this page of controls work, and how does it land on the MiniLab? | `zpkt ableton_live page lint PAGE.json` (`zpkt.ableton_live.page`; contract `lib/contracts/page.schema.json`) |
| What changed between two mixes, and who moved it? | `zpkt.ableton_live.changes.between(a, b, who)`; one set's stream in `<sets_dir>/changes/<set>.jsonl` |
| Render a span to a file | `zpkt ableton_live export FILE --start BEAT --length BEATS` |
| Bounce the mix or one track or group over bars, and read it in a few numbers | the app's `render.bounce {what, bars}` and `render.measure {file, detail, against}` (an Ask agent's `bounce_audio` and `measure_audio`); underneath `zpkt.ableton_live.bounce.bounce(live, out, start, length, track=None)` and `zpkt.audio.brief` |
| Which output is Live playing through? / Play through another one | `zpkt ableton_live rig output [NAME]` (e.g. `Yeti`) |
| Render many variants of a section in one export | `zpkt ableton_live kit template ...`, then `zpkt ableton_live kit render BATCH KIT` (probe kits: the fast batch-render method) |
| Try a sound with knobs to turn | `zpkt ableton_live sound-test make --spec ...` (below) |
| What is on a track's chain? Add an audio effect, move a device, delete one | `zpkt.ableton_live.chain`: `look`, `add`, `move`, `delete` (each call short; the app's `live.change` uses them) |
| Every track and device name of the open set, in one call | `zpkt.ableton_live.chain.set_names(live)` (`{"track": [...], "device": [...]}`) |
| Make a new audio, MIDI or return track | `zpkt.ableton_live.newtrack.make(live, "audio", "Parallel")` (short calls: count, make, count, name; the app's `live.propose` uses it) |
| Which MIDI tracks are there? Which sounds does a Drum Rack track have? | `zpkt.ableton_live.steps.midi_tracks(live)`, `steps.sounds(live, "Drums")` (one call each) |
| Read a step pattern from the Arrangement, or write one | `zpkt.ableton_live.steps.read(live, "Drums", bar, bars)`, `steps.write(live, "Drums", bar, pattern)`: an exact clip's notes are replaced, a free span gets a clip, a clip in the way is never cut |
| Flip one step (a tap, a pad), change its velocity or length | `zpkt.ableton_live.steps.toggle(live, "Drums", bar, bars, 16, pitch, step)` (one call), `steps.set_step(...)` |
| Paint a pattern's clip across bars, erase copies, see which bars hold it | `zpkt.ableton_live.steps.paint(live, "Drums", from_bar, bars, [bars...])`, `steps.erase`, `steps.painted` (a hash per clip) |
| Put a span of bars back as it was (an undo) | `zpkt.ableton_live.steps.restore(live, "Drums", bar, bars, notes)`: one exact clip with exactly those notes, or with `None` no clip; the answer's `was` is what the span held, so the same call takes it back |
| Loop a pattern's bars, and put the loop back | `zpkt.ableton_live.steps.loop(live, bar, bars)` (returns what the loop was), `steps.loop_put(live, was)` |
| Which drum kits does Live's browser offer? Make a drum track | `zpkt.ableton_live.steps.kits(live)`, `steps.new_drum_track(live, "Drums", "909 Core Kit")`: a MIDI track in front of the first "mon " track with that kit (short calls; GUESSes about the browser and the track's index are marked) |
| Read a collage's lanes (audio tracks in a "Collage" group) and clips; add, move or delete a clip without cutting another | `zpkt.ableton_live.collage.read(live)`, `collage.add(live, lane, file, at, length, name)`, `collage.move(live, lane, start, to, to_lane)`, `collage.delete(live, lane, start)`: one call each; a clip in the way answers {"error", "blocked"} |
| Put collage lanes back as they were (an undo) | `zpkt.ableton_live.collage.snapshot(live, [lanes])`, then `collage.restore(live, snap)` |
| Slice, fade or reverse a collage clip (Live has no clip fades in the LOM, and a native trim crashed it) | `cut = collage.prepare(source, folder, in_s, out_s, fade_in, fade_out, reversed)` (offline), then `collage.swap(live, lane, start, cut, to, length)`: the clip is replaced by a clip of the whole cut file. `collage.edit_of(file, folder)` says how a file was cut |
| Set a collage clip's gain in dB; split it; copy it right after itself | `collage.set_gain(live, lane, start, db)`; `collage.split(live, lane, start, at, left_file, right_file)`; `collage.duplicate(live, lane, start, to_lane)`: one call each, and each brings the lanes before and after for an undo |
| Edit a whole collage lane: clips that overlap (crossfaded), with gaps, each with its own gain and fades | `regions = lane.regions_of(clips, tempo, folder)`, change them, `pieces = lane.plan(regions, tempo, folder)` (offline: cuts and mixes the files), then `collage.put_lane(live, track, pieces)` (one call; brings the lane before and after for an undo). The app's `lane.read` / `lane.put` do it, one History row |
| Warp a collage clip to a tempo, stretch it, or unwarp it | `collage.warp(live, lane, start, bpm=132.9)` (also `on=False`, `mode="complex"`); never set `clip.warping = True` yourself: Live may ask a question at its screen and wait |
| Put warp markers on any audio clip (a played-live take onto the grid; Detune too) | `collage.markers(live, track, start, [[seconds, clip_beat], ...], mode=4, fine=-17)`; `None` unwarps. The plan: `zpkt.audio.takes`; the checked app step: `live.propose` `{"warp": lane}` |
| Switch Live's metronome | `collage.metronome(live, True)` |
| Read a collage lane's effect devices with the lanes | `collage.read(live, {"Reverb": ["Dry/Wet"]})` (each lane's `devices`), or `collage.fx_device(live, lane, "Reverb")` for one lane's chain and every parameter of that device |
| What would Live show for a value that is not written yet? | `zpkt.ableton_live.describe.shown_for(live, [(key, raw), ...])` (one call; "-3.0 dB") |
| Set values by state key, on a page or not | `zpkt.ableton_live.writes.set_keys(live, [[key, raw], ...])` |
| A dialog is stuck | `zpkt ableton_live modals --reap` |
| Live is acting strange | `zpkt ableton_live rig check`, then `zpkt ableton_live rig reset` |
| Is a macOS prompt or another app's alert in front of Live? | `zpkt.ableton_live.sysprompts.scan()` (read-only; `session.check` and `rig check` stop on one) |
| Has the rig been healthy? What did the watchdog page? | `~/Library/Logs/zpkt/watch.json` (one look: `zpkt ableton_live rig watch`; runbook below) |

## When the watchdog pages you

The alert on the phone says what happened and what to do, so nobody has to look here. This section is for changing the
alerts, and for an agent that works on the rig.

`zpkt ableton_live rig watch` (`rigwatch.py`) looks at Live every two minutes (`lib/rig/README.md` installs it). It sends an
alert when it finds a new problem, and again each hour while the problem lasts. Every title starts with "zpkt:",
because Mossy's sessions share the phone topic. The words are in `alerts.py`.

Two problems wait for a second look in a row, so a real one arrives about two minutes later: "Live is waiting for your
answer" and "Live isn't responding". An export or a loading set looks the same for a moment. A running zpkt job is
normal, so it sends nothing. `watch.json` lists what was found and not sent under `quiet`.

It fixes one problem itself, and then sends nothing: Live with no sound output gets back the last one that worked. It
does not do that while a question is on the Mac's screen or a job holds Live (`--no-repair` turns it off). It never
restarts or closes anything, and presses no key unless started with `--answer-safe-dialogs`.

To stop the alerts while you make music, run `touch ~/.config/zpkt/working-on-music`. Delete that file to start them again.

`~/Library/Logs/zpkt/watch.json` holds the latest look, and `watch.jsonl` the ones before. There a problem has a `kind`
and its technical text.

The commands below are short for the full path that the alert gives, which works in any folder.

| The alert says | Why | What to do | `kind` |
|---|---|---|---|
| Your Mac is asking you a question | macOS or another app shows a prompt in front of Live. It takes the keys meant for Live. | Answer it on the Mac's screen. The answer is Anthony's: an agent answers only when he says which, and never sends Return or Escape blind. | `prompt` |
| Hammerspoon isn't answering | zpkt uses Hammerspoon to click in Live's menus. | `killall Hammerspoon; sleep 2; open -a Hammerspoon` | `supervisor` |
| Menu clicks are stuck on your Mac | A simple AppleScript did not finish in 10 seconds. | `killall osascript 'System Events'`. If it comes back, restart the Mac. | `supervisor` |
| Live is closed | Live quit or crashed. | Ignore it if you closed Live. If not, `zpkt ableton_live rig reset` opens it again. | `rig` |
| Live is waiting for your answer | Live has a dialog open. An export has one open too, and that is normal. | Answer it on the Mac's screen. `zpkt ableton_live rig reset --level soft` presses the safe answer on a plain one. Read any other first (`learn-tutorial` recovery.md, unnamed-dialog). | `rig` |
| Live asked a question, and zpkt closed it | `--answer-safe-dialogs` is on, and the dialog was a plain one. | Nothing. | `rig` |
| Live has no sound | Live has no audio output device, so every export is silent. | In Live, open Settings > Audio and pick a device under Audio Output Device. `zpkt ableton_live rig output NAME` does the same. | `rig`, `audio-log` |
| Live isn't responding | Live hangs, is loading a set, or is exporting. | Wait if it is loading or exporting. If not, `zpkt ableton_live rig reset`. It tries to save the set, then restarts Live. | `rig` |
| The Mac couldn't play a test sound | The Mac's sound goes to a TV that is off, or macOS audio is stuck. | `zpkt ableton_live rig check` plays a second in Live. If it says "ready", all is well. If not, `zpkt ableton_live rig reset --level restart`. | `rig` |
| Live's sound stalled | Live's log shows `Audio queue timeout`. | The same two commands. Listen to anything exported just before. | `audio-log` |
| Live lost its sound, but it's back | Live's log shows that it had no output device for a moment. | Nothing. Listen to anything exported just before. | `audio-log` |
| A zpkt job stopped halfway | A job was cut off before it could put Live back. | `zpkt ableton_live rig reset`, before you change the mix. It deletes tracks named Render and puts the settings back. | `rig` |
| Recording is on in Live | A record or overdub button is on. | Ignore it if you or zpkt is recording. If not, `zpkt ableton_live rig reset` turns it off. | `rig` |
| A check on Live didn't finish | One of the watchdog's own looks failed. | Ignore it once. If it comes back, run `zpkt ableton_live rig watch` and read the error. | `watch`, `rig` |

## Modules

| Module | Public API |
|---|---|
| `transport.py` | `LiveClient(host, port=None, timeout=15, retries=2)` (no port: the rig's `live_port`): `.run(code) -> result` (raises `LiveError`), `.execute(code) -> McpResult` (keeps `warning`, `elapsed`, `traceback`), `.ping() -> seconds`. `McpTransport`, `DryRunTransport`, `MockTransport`. Retries only while connecting: a sent request is never resent. |
| `ui.py` | `osa`, `osa_file` (rerun through Hammerspoon without an Accessibility grant), `menu`, `menu_enabled`, `front_title`, `windows`, `dialogs`, `close_dialogs`, `reap_modals`, `park_cursor` |
| `session.py` | `Guard`, `stop`, `check(client, where, *, expect_front=None, ours=True) -> str`, `open_set`, `save(name=None) -> bool`, `copy_set`, `front_set() -> (name, guessed)`, `reload_set`, `launch`, `restart`, `audio_clock_ok`, `memory`, `other_agent_active` |
| `state.py` | the one model of the whole mix: `State` (typed; values are `ShownRaw` pairs `[shown, raw]`), `take(client, only=None)`, `diff(a, b, ignore=())`, `summarize`, `put(client, state, only=None)` (writes only what differs, reads back), `load`/`load_dict` (a state, or a mix desk recipe's `"desk"`, read through `desk.py`), `save`, `path_for` |
| `desk.py` | the mix desk recipe's `desk` as a contract (pydantic; `lib/contracts/desk.schema.json` is generated from it) and `parse` |
| `inlive/` | rules that also run inside Live (stdlib, Python 3.11, loadable by path, or sent as source with `with_source`): `tracks` (a track by name: Main, returns without their letter), `shown` (the raw value that shows as "-6 dB"), `keys` (state keys and the three spellings of a send), `steps` (the half of `steps.py` that runs in Live: a span of the Arrangement, its clip and notes), `collage` (the half of `collage.py` that runs in Live) |
| `writes.py` | `set_raw(client, device, [(name, raw)])` and `read_raw`: device parameters a few to a call; `set_keys(client, [[key, raw]])`: values by state key |
| `chain.py` | a track's device chain, one short call at a time: `look(client, tracks)`, `names`, `has_effect`, `load_effect`, `add(client, track, device, at=None)`, `move(client, track, index, to)`, `delete(client, track, index, name)`; `ChainError` |
| `lane.py` | a collage lane as regions (offline): `regions_of` (read back from the clips and their sidecars), `check`, `plan` (the clips that play them: whole files, parts, and equal-power crossfade mixes; regions at two tempos refuse to overlap), `rev` |
| `collage.py` | a collage: audio clips on the lanes of a "Collage" group, by role. `read`, `add`, `move`, `delete`, `swap` (an edit: the clip plays another whole file), `set_gain`, `split`, `duplicate`, `fx_device`, `snapshot` and `restore` (one call each; nothing is ever cut: a clip in the way refuses; no clip is ever trimmed by its loop), `role_of`, `clip_id`, and offline: `peaks` (a waveform's min/max pairs), `prepare` (the file an edited clip plays: cut, reversed, faded, content-addressed with a sidecar), `edit_of`, `check_edit` |
| `steps.py` | a step pattern as MIDI notes in an Arrangement clip (never Session view). The grid, without Live: `Pattern`, `check`, `blank`, `to_notes(pattern, beats_per_bar)`, `from_notes(notes, bars, steps_per_bar, beats_per_bar, pitches=None)` (with `off_grid`), `content_hash`. In Live, short calls: `midi_tracks`, `sounds`, `read`, `write`, `toggle`, `set_step`, `paint` (16 copies to a call), `erase`, `painted`, `restore` (a span put back: the app's undo), `loop` and `loop_put`, `kits` and `new_drum_track` (`StepsError`). Clips are never cut; each change returns what was there before |
| `newtrack.py` | a new track in short calls: `make(client, kind, name)` for "audio", "midi" or "return" (`create` then `set_name`); `NewTrackError` |
| `knobs.py`, `units.py` | `Knob(track, device, param)`: `.id` (`track/Tag#i/param`), `.pipe_id` (`track\|Tag:i\|param`), `Knob.parse` (both); `set_many`, `read_many`, `apply(client, values, *, verify=True)`; `units.UNITS`, the measured .als-to-LOM conversions |
| `export.py` | `export(client, out, start, length, *, method="keys"\|"menu", staging=None, ...)`: both ways through the Export dialog; `export_by_menu` (no keystrokes, Main), `save_as(folder, name, *, project=True)`, `SavePanel(reach="where_popup"\|"go_to_folder")` |
| `render.py` | `export(...)`, the keystroke method (`export_audio.applescript`). `pace="quick"` asks the dialogs whether they are ready where the default `"steady"` waits a fixed time after each step: 5 s for an export that took 10 s, and a quick try that is unsure gives up without saving and is tried again steady. `stored=True` says the set's file stores the range as its time selection (a set just opened offers its dialog that selection, not the loop brace or the last clip's end): nothing is selected, the script checks the range the dialog offers and exports nothing if it differs, and the next try selects as always. `zpkt.daw` uses it; everything else is steady until it has proved itself there (a give-up leaves `export_quick_gave_up` in `bench.jsonl`) |
| `bounce.py` | one file for the mix or for one track, group or return: `facts(live, stop_playing=False)` (tempo, bar, song end, loop, tracks with kind, solo and mute, in one call) and `bounce(live, out, start_beat, length_beats, track=None, bits=24)` (one export, the file under the name asked for) |
| `ops.py` | `LiveOps(client, staging=None, save_panel=SavePanel())`: `run`, `guard`, `setp` and `mixer` in shown units, `params`, `load_item`, `select_track`, `devices`, `export`, `save_as`, for scripts that build and render sets (the arranger, the mix desk) |
| `timeops.py` | `select(client, start, length)` (when Edit > Select Loop stays grey it brings Live to the front and selects again), `delete`, `duplicate`, `copy`, `paste`, each checked by where the song ends |
| `record.py` | `record_arrangement` (writes `<take>.timing.json`), `record_via_resampling`: real-time takes |
| `panel.py` (+ `riff`, `panel_render`, `panel_blocks`, `mix`, `versions`, `song`) | `zpkt ableton_live sound-test` and `zpkt ableton_live song`: sound tests of an instrument or a mix, grids of versions, songs over sections; `panel_blocks` prints what Zpkt web reads |
| `rig.py`, `hold.py` | `zpkt ableton_live rig check/reset`; the one lock on Live and the notes that put an interrupted command's changes back |
| `sysprompts.py`, `rigwatch.py`, `alerts.py` | `scan() -> (front app, [Prompt])`, `open_prompts()`; `run_once(answer_safe=False)` behind `zpkt ableton_live rig watch` (the watchdog); `message(problems, look) -> (title, body)`, its words on the phone |
| `audio.py` | `check_audio(path, *, seconds)`, `slice_render`, `trim_take`, `best_lag`, `low_band`, `timeline_check` |
| `als/` | the .als offline: `file.py` (load/save, `resolve`, `current_value`, `set_manual`, `set_steps`, `add_device_from_donor`, `xml_hash`), `check.py` (`check -> Report`, `list_params`), `faults.py` (`faults`: what Live never saves), `crash.py` (the start of Live's crash report), `mix.py` (`mix_state`, `mix_lines`), `automate.py` (`write` ramps and steps over a bar range, `read`, `restore`: zpkt#226); all as `zpkt.ableton_live.als.<name>` |
| `probe_kit.py` | probe kits (`zpkt ableton_live kit`): `Kit`, `template`, `write_batch`, `render`, `merge_patterns`, `constant`, `scale`/`unscale`. Many variants of a section in one load and one export: the fast batch-render method |
| `library/` | the WIP library, read-only: `inventory(...)` scores each track's seven steps (`contrib/docs/workflow.md`) |
| `bench.py`, `config.py` | `timing(step, seconds, **fields)` to `<data_dir>/bench.jsonl`; `rig()`, the settings below |
| `models.py`, `codegen.py`, `builder.py`, `runner.py` | the first design: `ProjectConfig` → LOM steps → `StepRunner` (`zpkt build / execute`). Its one user, a prototype, was removed on 24 Nov 2026; I keep it for now to see whether it folds into something. `models.py` is the source of two `lib/contracts` schemas (`ableton_live/tools/gen_schemas.py`) |
| `ab.py` | A/B against "REF …" tracks and the master Spectrum (Hammerspoon hotkeys) |
| `testing/` | `FakeLive(song)`, an offline Live that runs the Remote Script's own code over a fake set; `fake_set(spec)`, `hw002_like()`, `MiniLab_3` ([README](testing/README.md)) |

Each CLI module (`cli.py`, `live_cli.py`, `state_cli.py`, `edit_cli.py`, `panel_cli.py`, `als_cli.py`,
`kit_cli.py`, `project_cli.py`) only parses arguments and prints; the work is in the modules above.

A render from Python:

```python
from zpkt.ableton_live import audio, config
from zpkt.ableton_live import knobs, render, session
from zpkt.ableton_live.knobs import Knob
from zpkt.ableton_live.transport import LiveClient

live = LiveClient.via_app()   # through the zpkt app, the one door to Live (it must be running)
session.check(live, "render:start")
knobs.apply(live, {Knob("zpkt_example_set", ("StereoGain", 0), "Gain"): 0.96})
out = config.rig().renders_dir / "take-0001.wav"
render.export(live, out, start_beat=8, length_beats=32)
audio.check_audio(out, seconds=32 * 60 / 160)
```

Renders are refused, not flagged: every export refuses a disk with less free than max(twice the render, 500 MB),
and a render whose length is known (`tempo=` to `render.export`, every `render.bounce`) is refused (Guard, or the
app's 422) when it is the wrong length (more than 50 ms off), silent (unless `silent_ok`), NaN/inf or unreadable.

Knob values are in the .als's units (the parameter's Manual), as in probe kits and knob readings; the mix state,
panels and the mix desk use Live's raw values instead. `units.UNITS` converts to the LOM's units and only holds conversions measured on
real devices; a knob without one is refused rather than guessed.

## Rig settings

What differs per Mac stays out of the repo. With no file and no variables set, everything lives
under `~/Music/zpkt/`. Each key comes from its environment variable, else
from `~/.config/zpkt/rig.toml` (or the file `ZPKT_RIG_CONFIG` names), else a neutral default.
Unknown keys are refused; `plans_dir`, retired with `zpkt ableton_live plan`, is still read and ignored.

| Key | Environment | Default | Used for |
|---|---|---|---|
| `live_app` | `ZPKT_LIVE_APP` | `Ableton Live 12 Suite` | `open -a`, quit, restart |
| `live_port` | `ZPKT_LIVE_PORT` | `16619` | the Remote Script's port, for every client and `--port` default; a test points it at a `FakeLive` |
| `sets_dir` | `ZPKT_SETS_DIR` | `~/Music/zpkt/sets` | the Live sets zpkt.ableton_live opens, copies and saves (named without `.als`); must be a Live Project folder |
| `data_dir` | `ZPKT_DATA_DIR` | `~/Music/zpkt/data` | probe kits (`kits/`), batch renders, `bench.jsonl` |
| `renders_dir` | `ZPKT_RENDERS_DIR` | `~/Music/zpkt/renders` | where `zpkt ableton_live export NAME` writes a bare file name |
| `set_prefixes` | `ZPKT_SET_PREFIXES` (comma-separated) | `["zpkt_"]` | sets the guards accept as ours; new kit and batch sets get the first |
| `live_prefs_dir` | `ZPKT_LIVE_PREFS_DIR` | the newest `~/Library/Preferences/Ableton/Live *` | `Log.txt`, for `other_agent_active` |
| `library_dir` | `ZPKT_LIBRARY_DIR` | `~/Music/zpkt/library` | work-in-progress Live projects, one folder per track, read-only (`zpkt ableton_live library inventory`) |
| `records_file` | `ZPKT_RECORDS_FILE` | `<library_dir>/records.toml` | what you have declared done per track; it beats the inventory's guess (`contrib/docs/workflow.md`) |

```toml
# ~/.config/zpkt/rig.toml (an example; use your own folders and prefixes)
sets_dir = "~/Music/MyProject"
data_dir = "~/Music/MyProject/probe-data"
set_prefixes = ["MyProject_pp_", "MyProject_v_"]
```


## CLI

Each of these is also `zpkt.ableton_live ...` (`zpkt ableton_live ping` is `zpkt ableton_live ping`). A command that changes Live goes through
`zpkt app` and refuses when it is not running; `--direct` skips the app and is not recorded.

```bash
zpkt ableton_live ping                                  # is the Remote Script listening?
zpkt ableton_live exec --json "result = len(song.tracks)"   # LOM code (also --file, --stdin)
zpkt ableton_live check [--expect SET] [--any-set]      # the session guard
zpkt ableton_live save [--as NAME] [--state NAME]       # File > Save, wait for the file; a named copy; the mix state
zpkt ableton_live checkpoint take|diff|put|ls NAME           # checkpoints: the whole mix, saved (README "Common asks")
zpkt ableton_live describe KEY... | selection | page lint PAGE.json   # what the one interface's pages are built from
zpkt ableton_live reset|clip create|device load/set/list   # build a set from the shell; `zpkt ableton_live surface apply` guesses units
zpkt ableton_live export take.wav [--start 8 --length 32] [--mode Main] [--bits 24]
zpkt ableton_live modals [--reap]                       # Live's modal dialogs; --reap presses only safe buttons
zpkt ableton_live als check FILE.als [--against SRC.als]     # offline self-checks before Live loads a set
zpkt ableton_live als crash [--all]                     # the start of Live's latest crash report
zpkt ableton_live als params FILE.als TRACK DEVICE_TAG
zpkt ableton_live als mix FILE.als [--against OTHER.als]      # the mix a saved set holds; what differs between two
zpkt ableton_live kit template KIT SRC KEEP_START KEEP_END P [--lead 8]
zpkt ableton_live kit render BATCH_SET KIT [--out DIR]
zpkt ableton_live record --arrangement --beats 80 --output take.wav
zpkt build --config project.json                # the first design: ProjectConfig → steps (dry run); execute runs them
zpkt ableton_live library inventory [--root DIR] [--exports DIR] [--measure] [--json | --markdown]   # each WIP track's seven steps
zpkt ableton_live ab toggle | next | status;  zpkt ableton_live spectrum
```

### A sound test, an instrument with its knobs: `zpkt ableton_live sound-test`

One command per step, for an agent answering in Zpkt web (or anyone at a shell):

```bash
zpkt ableton_live sound-test params Operator --grep 'wave|filter'     # names, ranges, what Live shows, choices (cached after the first read)
zpkt ableton_live sound-test make --spec - <<'JSON'                    # track + instrument + values + riff + render + the blocks to paste
{"name": "funk-bass", "instrument": "Operator", "tempo": 104,
 "params": {"Osc-A Wave": "Saw D", "Filter Freq": "600 Hz", "Filter Res": "45 %"},
 "notes": [["A2", 0, 0.4, 115], ["C3", 1.5, 0.4, 105], ["E3", 3, 0.5, 110]], "beats": 8,
 "controls": [{"param": "Filter Freq", "label": "Cutoff"}, "Filter Res"]}
JSON
zpkt ableton_live sound-test make --spec '{"sound": "saw", "seq": "A B C D", "every": 4}'   # the short form: no parameter names, name made up
zpkt ableton_live sound-test apply funk-bass --state '{"values": {"filter_freq": 0.7}}'   # the page's values back in; next version + A/B deck
zpkt ableton_live sound-test grid funk-bass --axes '{"cutoff": {"from": "200 Hz", "to": "2 kHz", "steps": 4}}'   # 4 versions in one deck, A B C D
zpkt ableton_live sound-test pick funk-bass 1 C                         # keep version C of grid 1 (sets Live; nothing is rendered again)
zpkt ableton_live sound-test make --spec '{"name": "buses", "bars": [17, 8], "faders": ["bus-kick", "bus-hats"]}'   # a mix test: tracks in the set, bars of the arrangement
zpkt ableton_live song make --spec '{"name": "tune", "tempo": 124, "sections": [{"name": "intro", "bars": 8, "parts": ["funk-bass"]}]}'   # sound tests' riffs over sections
zpkt ableton_live sound-test drop funk-bass                            # delete the track; renders stay
```

`make` adds a track called `panel NAME` at the end of the open set and renders the riff past the end of the
arrangement, at the spec's tempo. The clip, the render track, Live's take file, the tempo, the loop, the start marker,
the position, the selection and the arm states are put back, so it is safe beside a mix in progress; it refuses while
Live is playing. Parameter values are raw numbers, `"50%"` of the range, or the text Live shows (`"600 Hz"`,
`"-12 dB"`, `"Saw D"`); the knobs it prints carry Live's own readings (`display`). Renders and `NAME.panel.json` go to
`./renders` (`--out`). `zpkt ableton_live` (in the repo) runs the CLI from any folder; link it into a folder on PATH.

## Scripts from real tracks

The batch scripts I wrote for particular pieces (HW002's probe packs, the industrial short, proptest, Marrow, the
Rummage, Juice Box, the checklist's sounds), and `zpkt ableton_live plan` with its skills, are in a separate local repo,
zpkt-archive, since 24 November 2026; each needs the zpkt of git tag `pre-upgrade-2026-11-24` to run. What they still
had in common moved into the library: the menu export and Save As (`zpkt.ableton_live.export`) and the recipe steps
(`zpkt.ableton_live.ops`).

## Around zpkt.ableton_live

- Starting Live on a headless Mac: `lib/rig/start_headless.sh` (paths here are from the repo root).
- Skills for an agent that drives Live: `agent/`.
- `src/zpkt/ableton_live/remote_scripts/`: the Control Surface scripts (inside the package, so FakeLive finds them in an installed wheel) `install.sh` copies into Live's User Library.
  `AbletonLiveMCP` is the bridge (from opendining/ableton-mcp-server, MIT).
- `ableton_live/macros/hammerspoon/`: my desk hotkeys (A/B against a reference, spectrum, backups) and the
  supervisor for `contrib/harness`. `config.lua` holds the paths.

## Tests

```bash
uv run --all-extras pytest -q -p no:cacheprovider tests/ableton_live     # from the repo root; `make test` runs both halves
```

Without `--all-extras` the Serum 2 tests are skipped, since their packages are optional. Types and style:

```bash
uv run --all-extras mypy        # config in the root pyproject.toml: strict for the Live library and the CLI modules
uvx ruff check . && uvx ruff format --check .   # the root ruff.toml
```

Everything runs offline: `zpkt.ableton_live.testing.FakeLive`, which runs the Remote Script's own code over a fake
Live set (`testing/README.md`), a fake Remote Script on a free port, fakes for osascript and the GUI, the
BSD fixture set in `tests/ableton_live/fixtures` with devices planted the way Live writes them, small synthetic
sets written by `tests/ableton_live/synth_set.py` for the library tests, and synthetic audio. Nothing in the
tests talks to Live or reads a real project.


## Chops

`zpkt.ableton_live.chop` (Anthony, 15 December 2026: "chopped not stretched"): a lane split into words (`lane.words`) set on
the grid at its own speed and pitch: `words`, `on_grid`, `in_steps`, `pattern`. Offline; `lane.put` makes the clips.
