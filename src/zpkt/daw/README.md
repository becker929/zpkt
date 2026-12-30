# zpkt.daw: a DAW of our own, without a window

zpkt.daw owns the project, the plug-ins and the render. It works with Ableton Live closed, and never opens it by
itself. In the place of a device that only Live has, it uses the project's stand-in. Where a song has none, the render
stops and names the track and the device. With `--ableton-live` on the line Live makes such a stage: it gets a small set
made for that one job.

A move from Python to Rust is planned: [the plan](../../../contrib/docs/design/rust-migration-plan.md).

```bash
zpkt daw new "Night 1" --tempo 128        # a song that starts from nothing, with no Live set
zpkt daw import song_HW003_drums          # a project from a Live set (name or path)
zpkt daw plan song_HW003_drums            # what is ours and what is missing, of the tracks that are heard
zpkt daw plan song_HW003_drums --no-substitutes  # the same without the stand-ins for Live's devices
zpkt daw render song_HW003_drums --end 32 # Main, beats 0 to 32, 32-bit float WAV
zpkt daw render song_HW003_drums --variant "as is" --vary "Fills 4.volume=-6dB,-12dB"   # three states, one run
zpkt daw save song_HW003_drums "fills up"  # keep the song as it is as a version: its settings, and no sound
zpkt daw open song_HW003_drums "fills up"  # go back to it. What was there is saved first
zpkt daw export song_HW003_drums          # the whole song as a file that stays until you delete it
zpkt daw renders song_HW003_drums         # the old renders on the disk, and what can go
zpkt daw set song_HW003_drums "Fills 4.volume=-6dB"  # edit the project itself (Live's set is not touched)
zpkt daw chat song_HW003_drums             # say what to change, and hear it. Off until you turn it on
zpkt daw export-set song_HW003_drums ~/out/edit.als  # the edited project as a new Live set, read back and compared
zpkt daw trust                            # which plug-ins and which of Live's devices the renderer does itself
zpkt daw status                           # running, done, failed; also the page at /daw/ of the app
zpkt daw clean                            # delete what runs left behind (old trip folders, references, cache)
zpkt daw speed                            # how many times faster than real time each hosted plug-in renders here
zpkt daw keep --stop                      # close the plug-ins that renders keep open (they close by themselves too)
```

These work in Live, so they need `--ableton-live` on the line, and the zpkt app running:

```bash
zpkt daw check song_HW003_drums --ableton-live --song    # Main and every stem against Live's own export of the set
zpkt daw check song_HW003_drums --ableton-live --warm    # each stage of Live's again, hearing files, as after an edit
zpkt daw check song_HW003_drums --ableton-live --plugins --end 32   # each plug-in and each device of ours against Live
zpkt daw lab song_HW003_drums cases.json --ableton-live  # ask Live how its own devices sound, a track a case
zpkt daw render song_HW003_drums --ableton-live          # with Live's own devices, made in Live where the cache has none
```

## A song that starts from nothing (`zpkt-daw/crates/zpkt-project/src/song.rs`)

    zpkt daw new "Night 1" --tempo 128              # as long as what you put into it
    zpkt daw new "Night 1" --tempo 128 --bars 64    # at least 64 bars
    zpkt daw set "Night 1" "+track Bass midi" "Bass: notes 0 4 36@0+1 36@2+1"

It has a tempo and a master, and nothing else. No Live set stands behind it, so nothing in it needs a stand-in.

- **The tempo stays** as it was chosen. zpkt daw has no edit for it.
- **The length** is where the last clip ends, or `--bars` if that is later. `bars=128` as an edit changes it, and `bars=0` takes
  it away. An empty song without a length is 8 bars of silence.
- **The folder** is `daw/<name>` in the rig's `sets_dir`, or `--to`.
- **Notes without an instrument are silent.** In a song from a Live set such a track still stops the render, because Live may
  play it in a way that the project doesn't know.
- **`set --clear` is refused**: there is no set to go back to. Versions and undo do that here.

Only the program in Rust makes such a song (`make rust`). Python asks it (`in_rust.py`), and reads and plays the song itself.

## How a render works

1. **The project** (`model.py`, `importer.py`) is a folder: `project.json` (tracks, clips, devices, faders, sends,
   routing) and `blobs/` (each plug-in's saved state and each Live device's XML, named by hash). The importer reads
   an `.als` without Live. The Live set stays the place where music is written; import again after a change.
2. **The plan** (`plan.py`) cuts each track's chain into stages. A stage is `ours` (plug-ins we host and trust,
   and the devices of Live's that the renderer has its own version of: EQ Eight, Utility, a Saturator that is all dry) or
   `live` (everything
   else). A plain unwarped clip is played by us; a warped clip, an instrument of Live's or a
   MIDI track whose instrument we do not trust is a source stage for Live.
3. **The render** (`render.py`) turns stages into jobs. A job's fingerprint is computed from its description (the
   renderer version, the range, the clips, the devices' blobs and the fingerprints of its inputs), before any audio
   exists. A job whose file is in `cache/` is not run again: after an edit only what depends on it is rendered.
   The cache keeps 12 GB a project, giving up what was not used for the longest time (after every render; a
   `--fresh` run takes its own audio out again), a trip's folder is deleted when its audio has moved into the
   cache, and `zpkt daw clean` also drops old references. A night of cold renders had left 60 GB behind.
   Jobs of ours run in parallel, one process per plug-in chain; each process opens its plug-ins when the render
   starts, before its input is there (`workers.py`). While `zpkt daw keep` runs, the plug-ins are open already and
   render only what an edit changed (`kept.py`).
4. **Live's stages** (`livepatch.py`) go out in as few trips as possible, because a trip costs about 20 s whatever
   it holds. One trip takes every Live stage whose input we have, and every stage whose input Live can make on the
   way: the stages are wired to each other inside one patch set (`lab_dawpatch_a.als` beside the source set). A
   stage is one track: the original track (a source stage), or our audio as an unwarped clip, or a track that
   hears another track of the set, followed by the original devices. A stage's fader is set on its own track (the
   file is then the sound after the fader, and the sound before it is that divided by the fader's gains); a sum
   is the parts playing into the track that hears it. Live exports all tracks at once and each file goes into
   the cache. A trusted plug-in that stands behind a stage of Live's is given to Live too (`merge`): hosting it
   ourselves would cost a second trip. A device of Live's in our own version that stands right before a stage of
   Live's goes along as well: Live has that track anyway, plays its clips itself, and its own EQ there is the
   song's own bits. The set that was in front is opened again once, after the last trip.
5. **Mixing** (faders, balance, groups, sends, returns, Main) is ours when the parts are ours, and exact: Live's
   fader and balance law is measured (below), and so is what it does with sends and returns (its own section).

## A range is cut out of the whole song

`zpkt daw render` makes every job over the whole song and cuts the range that was asked for out of it
(`Render(whole=True)`; Anthony, 27 December 2026: "Whole-song approach, go ahead"). A job's fingerprint then does
not know the range, so what Live made once serves every range until something upstream of it changes. HW002:
bars 1 to 8 after a whole-song check, 2 stages to Live, 31 s; then bars 17 to 24, nothing to make, 0.7 s.

What it means for the sound: a range is that stretch of the song as it plays through, its compressors and
reverbs having heard what came before. Live's own export of the range alone starts them cold, so the two differ
in the range's first moments, and a check against Live compares whole songs (over the whole song the two ways
are the same jobs). `--cold` renders the range alone as before. A set longer than 15 minutes
(`render.WHOLE_MAX_S`: a collage of raw takes, not a song) is always rendered that way.

What else keeps a trip from being made twice: a file in the cache is named by the fingerprint of what made it,
and that does not know the project, so a copy of a set takes what the original made (a hard link out of the other
project's cache on the fast disk, `places.elsewhere`). When the cache runs over its budget, the file not used for
the longest goes first, Live's or ours (`tidy._trim`). And a note beside the cache says which Live and which
version of each plug-in filled it: when one of them is another now, the cache is emptied (`places.current`).

## Live is never opened by itself

No `zpkt daw` command reaches Live unless `--ableton-live` is on its line. `tests/daw/test_wall.py` runs every command
and fails when one tries. A render without it works like this:

- **Stand-ins are used.** The project's `substitutes.json` names them (its own section). `--no-substitutes` leaves them out.
- **Every plug-in is hosted.** A plug-in that no check has compared with Live yet is hosted too, and the render says so.
  One that a person set aside (`zpkt daw trust NAME --ableton-live`) is not.
- **The cache may hold sound that Live made earlier.** It is used, and the render names the tracks and devices
  (`made_by_live_earlier` in the JSON).
- **What is still missing stops the render.** It names each track with its devices, before anything is rendered.

With `--ableton-live` Live's own devices are used in place of the stand-ins, and Live makes what the cache does not
hold. Add `--substitutes` to keep the stand-ins and send only the rest.

## One line for Live (`queue.py`)

Live does one thing at a time, and agents that work side by side would trip over each other in it. So whoever wants
Live to play something for a lab adds a job (`zpkt daw queue add PROJECT JOB.json --who NAME --wait`) and one worker
(`zpkt daw queue work`) feeds Live: it takes every waiting job of one project and rate and plays them in one set, a
track a case, so a trip of about 20 s answers many askers. A job is a lab's cases, and a case can now be one of
the song's own devices as it is set there (`{"track": "Kick bus", "index": 2}`) and can play its own sound file
instead of the probe (`"inputs": {"case": "in.wav"}`). The progress page shows who waits.

## Drum Racks

A Drum Rack whose pads play one-shot samples is the renderer's own (`drumrack.py`): each pad's Simpler, its devices
in our hosts, its fader, and racks inside pads. `zpkt daw plan` shows such a track as ours from its notes on; no
Live is needed to change a note, a velocity, a pad's device or the pattern. What Simpler does to a sample was
measured against Live (level by velocity, the five-tap tone, the start on the whole sample, the fade out, the
reading between samples when transposed); the module's first page has the numbers. HW003's kick track (two layers,
one in a rack inside a pad, with COLDFIRE, a transient shaper and a reverb) comes out at the same level as Live's
print with a difference 49 dB below it. A rack with anything else (Classic or Slice mode, a filter, an LFO, warped
or layered samples, choke groups, returns, another instrument, a pad device only Live has) stays Live's, as
before.

## Substitutes (`substitute.py`)

Some of Live's devices will not be rebuilt exactly, and a song that has them could never render without Live. So a
project folder may hold `substitutes.json`: per device of Live's, the other plug-ins that stand in for it (plug-ins
that also load in Live), or nothing for a device that does nothing in the song. A render uses them by default. The sound
changes: each substitute was fitted to what Live's device does at its settings in the song (through the queue above),
and the reports of the fits say how close each is. A device that is switched off, in the set or by an edit, gets none. An
edit may name either one: Live's device, or the stand-in.

## A song checked by ear: HW002's Short with its original instruments

`contrib/arranger/origshort.py` writes the Short's arrangement into the short template (HW002's instruments and
chains), as a set both Live and the renderer read. Rendered by Live and by the renderer with stand-ins for every device
of Live's on the mix (the two perc Drum Racks and the audio clips were Live's print), Anthony heard the two blind on
the rounds page (27 December 2026): "They sound similar enough that I'm not worried about moving forward with zpkt's
headless daw."

## Audio clips the renderer plays (`render.free_clip`)

Until 27 December 2026 only a "plain" clip was ours (unwarped, at its own pitch, with Live's fades), and every other
audio clip was printed by Live. Now the renderer also plays, checked against Live's prints of eight tracks of
`lab_hw002_orig_short` (difference below Live's own, level within 0.01 dB):

| clip | how | against Live |
|---|---|---|
| unwarped, at another pitch | runs through the file 2^(semitones/12) times as fast | -60 dB at 10 semitones down; at 8 up from a 48 kHz file -8.5 dB, all of it a shift of 1.5 samples above 5 kHz (Live's own filter), same level |
| fades switched off (`Fade` false) | starts at once; fades for 1 ms after its end, unless another clip starts there | -45 to -60 dB |
| warped, Beats or Re-Pitch, markers on one line at the song's tempo, looped or not | nothing is stretched: the file, from where the markers put it | -65 to -78 dB (one clip with much above 12 kHz: -24 dB, all of it up there) |

A warped clip that is really stretched, or warped and moved in pitch, is still Live's own (`stretchable` in the
project). With `--substitutes` it gets a stand-in: Beats mode is cut where its sounds start and each piece plays as
it is on the song's grid (`render._sliced`; a crash at 122 in a song at 160: same decay and level as Live's), every
other mode goes through Rubber Band (`render._stretched`; a beatbox clip in Tones mode, 2.1 times slower and 18
semitones down: bands within 2 dB below 10 kHz).

The renderer in Rust stands in for every other clip by itself, without a table (`zpkt_project::near`): a stretched
clip, one whose markers make it faster and slower on the way, and one with a bent fade, whose fade is then played as
the plain one. Re-Pitch runs the file faster and slower. Beats moves each sound in it to its place. Every other mode
is led along the markers by Rubber Band: a click lands within 1 ms at the file's own speed, and within 10 ms at half of
it. It does so only on a track that would else stop the render, and says which. `--no-substitutes` leaves it out.
Python has none of this. Not played yet: clip envelopes.

**A warped clip can begin before its file does**: its first marker may put the file's beginning on a later beat. Nothing is
heard until then (`clips::waits`). Until 30 December 2026 such a clip lost most of that silence, so all of it came too early.

## Live's devices, played by ours

Without a table, the renderer in Rust also stands in for some of Live's devices (`zpkt_dsp::near`). It reads the
device's settings from the set and follows its automation. It sounds like Live's and is not the same samples: only
what the table of a project says was fitted to Live. Like the clips, a stand-in is used only where the render would
else stop, and the render names it. `--no-substitutes` leaves them all out.

| device | known from Live | a guess |
|---|---|---|
| Saturator | Soft Sine, Sinoid Fold, and Analog Clip up to 0.3 (measured); what each control does (the manual) | how Analog Clip reaches its ceiling, Medium and Hard Curve, the Waveshaper's numbers, where Base's shelf lies |
| Auto Filter | the kinds, slopes, LFO, envelope and sidechain (the manual) | how much Q a resonance is, how far the LFO and the envelope move it; no stand-in for DJ, Comb, Resampling, Notch+LP and Vowel |
| Channel EQ | the frequencies of its low bands (the manual) | the Q of each, where the high shelf lies |
| Drum Buss, Glue Compressor, Limiter | what each control does (the manual) | Drum Buss' curves and levels, the Glue Compressor's knee and times |
| Erosion, Overdrive, Redux | what each control does (the manual) | how strong each is; Redux' Jitter is left out |
| Gate | what each control does (the manual) | how it hears the level, and that it moves along a straight line of dB |
| Reverb | what each control does (the manual) | the room itself, and how loud it is |
| Simpler, Sampler | zones, envelope, loop and filter (the manual) | how round the envelope is; a warped sample plays at its file's own speed, and the LFO is left out |
| Wavetable | what each control does (the manual) | how loud it is and how far Unison spreads; every table plays as Basic Shapes; the matrix, the LFOs, FM, Sync, Warp and Glide are left out |
| Drum Rack, Instrument Rack, Audio Effect Rack | chains, zones, choke groups, return chains | - |

A device whose settings have no stand-in still stops the render. It says which one, and why where it knows: "Kit: Drum Rack
(the pad on note 38: Simpler: it plays slices)". A pad that the song never plays stops nothing.

## Automation

The renderer plays the set's envelopes itself, by rules measured on Live (27 December 2026, Live 12.4, 44.1 kHz: 19
lab tracks with an envelope each, `lab.automate`; the gains Live gave are in `tests/daw/data/live_automation.npz`):

| what has the envelope | how Live plays it | the renderer against Live |
|---|---|---|
| a device's own switch (any device: ours, a plug-in) | device and dry sound cross over in 44 samples (a raised cosine) from the first whole sample at or after the beat; switched off, the device stops and keeps its state, and goes on from there (a Compressor starts anew) | Utility -158 dB, EQ Eight -131 dB, Compressor -130 dB |
| another switch or choice (Utility, EQ Eight, Compressor) | at once, on that sample; an EQ band switched on starts from nothing | -131 dB and exact |
| a number of Utility (gain, width, balance) or EQ Eight (gain, frequency, Q, output) | a straight line between the points on the control's own scale (dB, square root, logarithm), smoothed over 4 ms; EQ Eight runs 5 ms late and gets new filters every 32 samples | -66 to -84 dB over the whole glide, at worst -49 dB in the 50 ms around a point |
| the track's fader, balance and switch (the main's fader too) | the fader in dB down to -18 dB and by Live's own curve below (`native.FADER_DB`), the switch as a fade of 75 samples | -66 to -87 dB, the switch -155 dB |
| a send to a return | the fader's smoothing on the send's own curve: the fader's, 6 dB down (all the way up is 0 dB), ending at -70 dB (`native.send_way`) | -66 dB whole, -49 dB in the 50 ms of a 37 ms glide; with the fader moving too -74 and -59 dB |
| the Compressor's threshold, ratio and output gain | by a rule of its own (`native.eased`, below): the threshold on the fader's curve, the ratio as 1 - 1/ratio, the gain in dB | -70 to -87 dB whole, -56 to -82 dB in the worst 50 ms |
| a Drum Rack pad's switch | as a track's (not measured on a pad) | - |
| a parameter of a hosted plug-in (VST2, VST3) | the plug-in is told a value once in a block of 512 samples, counted from the render's start: the envelope's last value inside the block. A glide is a staircase with a step every 200 samples from its first point | see below |

A plug-in's parameter (28 December 2026, three labs of 31 cases at 44.1 and 48 kHz; Live's staircases are in
`tests/daw/data/live_params.npz`). A set keeps the envelope's target in the device's `ParameterList`: a
`PluginFloatParameter` with the parameter's number (VST2) or id (VST3) as `ParameterId` and the scale of the
envelope's values as `LastUserRange` (`importer._moves` reads both into the move: `param`, `range`). What Live does
with it (`host.param_steps`), read off ValhallaSupermassive, whose dry level follows its Mix at once:

- One value a block of 512 samples, at 44.1 and at 48 kHz, the same for a VST2 and a VST3. A jump is heard from
  the start of the block it lies in, up to 511 samples early.
- A glide is no line. Its value steps 200 samples after its first point, 400 after and so on (to what the line is
  there), and each block gets the last step inside it: every 512 samples the value moves by two or three steps.
- The blocks are counted in the plug-in's own time. Behind a plug-in that delays the sound by 62 samples they
  begin 62 samples earlier in the song (`Hosted.lag`, summed along the chain by `host.run_chain`).
- The value the envelope starts with reaches the plug-in three blocks (1536 samples) before the first sample; until
  then the plug-in has its saved state.
- The line between two points is drawn from 0 to 1. A VST3 parameter's values are stored on the plug-in's own
  scale (kHs Transient Shaper: -1 to 1, Speed 0.2 to 5 as a logarithm), which only its controller can turn into 0
  to 1 (`Vst3.normalized`: the one thing the controller half is made for).

| plug-in, parameter, envelope | the renderer against Live, whole | worst 50 ms |
|---|---|---|
| ValhallaSupermassive VST2, Mix: glides, jumps, a 19 ms glide | -148, -183, -180 dB | -131 dB |
| ValhallaSupermassive VST3, Mix: the same | -148, -290, -290 dB | -131 dB |
| the VST2 behind Decapitator (62 samples late): glide, jumps | -149, -184 dB | -126 dB |
| the VST2 and the VST3 at 48 kHz: glide, jumps | -147, -183 dB | -127 dB |
| SSL FlexVerb VST2: Input Gain glide; Reverb Time jump; Size glide (on noise) | -141, -188, -180 dB | -118 dB |
| kHs Transient Shaper VST3: Attack, Sustain, Speed glides (on noise bursts) | -284, -148, -281 dB | -137 dB |
| Decapitator VST2, Drive glide (the plug-in alone is -98 dB) | -69 dB | -55 dB |

Followed (`host.PARAMS`, `host.follows`): those four plug-ins' parameters that take a new value at once, and
Decapitator's Drive. Not followed, and why:

- SSL FlexVerb's Dry:Wet and Output Gain take a new value only when the plug-in's main run loop turns. Live cannot
  repeat that itself: two tracks of one export are the same, two exports are -2 dB apart.
- Decapitator's Tone and Output Trim: -54 dB or better from 300 ms on, but the first 300 ms after a starting
  value that is not the saved one are not understood (-3 dB there).
- A plug-in's parameters together with its own switch (the plug-in stops while off, and what it is told then is
  not measured), a VST2 parameter on a scale other than 0 to 1, an Audio Unit, any plug-in not in `host.PARAMS`.
  To add one: find the parameters that answer at once (set one in the host, run a block, compare; then let the run
  loop turn and compare again), and null one envelope against a lab case (`{"track": ..., "index": ..., "state":
  hex, "auto": {"ParameterList/PluginFloatParameter[@Id='0']/ParameterValue": points}}`).
- Not measured: a render that starts inside a glide (the steps are counted from the glide's first point here), a
  plug-in on a group whose tracks arrive late (only the delay inside its own chain is counted), and at 48 kHz
  kHs Transient Shaper is -66 dB during a glide (exact before and after) and Decapitator played the envelope's
  last value from the start in Live's own export.

Sends and the Compressor (28 December 2026, three labs of 29 cases at 44.1 and 48 kHz; Live's gains are in
`tests/daw/data/live_glides.npz`).

A send is not the fader's law moved over: it has the fader's smoothing (two averages of 86 and 92 samples) and
the fader's curve, but 6 dB lower, so that the top of its way is 0 dB and each 2.5 % of the way is 1 dB down to
-24 dB. Its last stretch runs out at -70 dB, which the set holds for "off" and Live plays as nothing. The importer
keeps the envelope as `send_moves` on the track (the return's number -> the points) and the render multiplies what
the track sends by it (a `send` job, `native.send_gains`). Left to Live: a send to a return that is set to "Pre"
and a return's own send (neither measured); below -65 dB the curve is read off one glide only.

The Compressor does not smooth its numbers as Utility does. It hears of every point of an envelope 176 samples
(4 ms: 192 at 48 kHz) before the first whole sample at or after it, and takes 352 samples over it:

- a jump is an S of two parabolas from the old value to the new one, its middle on the point;
- a glide begins as a parabola, which meets the line as drawn 176 samples after the point; from there the number
  is on the line (Live steps along it every 4 to 19 samples, the renderer does not);
- at the next point the number is set to that point's value at once, 176 samples early, and the next stretch
  begins from there the same way.

With lookahead the output gain is read as far ahead as the Compressor looks (the sound is held back, the envelope
is not); the threshold and the ratio are not shifted.

| the Compressor's envelope | the renderer against Live, whole | worst 50 ms |
|---|---|---|
| output gain: glide, jump, a 37 ms glide (on a constant signal; on noise bursts) | -70, -71 dB | -56, -66 dB |
| threshold: the same (with makeup; on noise bursts; in peak mode) | -71 dB (-78, -73, -75 dB) | -57 dB (-61, -63, -65 dB) |
| ratio: the same (on noise bursts) | -73 dB (-87 dB) | -59 dB (-82 dB) |
| threshold and ratio together, on noise bursts | -76 dB | -63 dB |
| with lookahead of 1 ms: output gain; threshold (10 ms: the same) | -69, -73 dB | -56, -63 dB |
| at 48 kHz: output gain, threshold, ratio, both together | -72, -72, -77, -77 dB | -59 dB |
| a glide into a glide, a glide into a jump (output gain, constant signal) | -67 dB | -67 dB |

Followed (`native.EASED`, `native.eases`): those three numbers. Not followed, and why:

- A glide that begins at a jump (a sawtooth): Live plays that glide about 90 samples late, by a rule not found
  (-44 dB while it lasts). Points less than 10 ms apart: -26 dB in those 50 ms.
- Dry/Wet (it has other times: 235 samples before a point, steps of 8), the knee, attack and release: seen in the
  lab, no rule made. The threshold or the ratio with lookahead and makeup both on: not measured.

### Tempo and envelopes inside clips: what it would take

Neither is played by the renderer. Looked into on 28 December 2026, in the sets of the twelve projects there are:

**Tempo.** No set of ours has a tempo envelope. The importer flags one on the main (`tempo automation`), which
leaves the song to Live. To play it:

1. Keep the envelope (the main's `Mixer/Tempo`) in the project, and make a clock of it: beats to seconds, where the
   tempo is straight lines between points (inside a line, 60 / slope x ln(tempo at the end / tempo at the start)).
2. Put every place that turns beats into samples through that clock. Today each multiplies by 60 / tempo itself:
   29 places in ten modules (`render` 10, `native` 4, `host` 4, `edits` 3, the rest 8): where clips start and end,
   their fades, the notes, every envelope's points (`frame_of`, `glide`, `eased`, `param_steps`), the range and
   length of a render.
3. Tell the plug-ins: both hosts give a block its tempo and beat from one number (`Vst2.process`, `Vst3.process`);
   a plug-in that follows the clock (LFOTool, a synced delay) needs both from the clock, block by block.
4. Measure first what nobody knows: whether Live moves the tempo on every sample or in steps (it steps a plug-in's
   parameter every 200 samples), and where a step falls. A lab set with a tempo envelope, unwarped clips and notes
   at known beats tells it from one export; `lab.py` has no such case yet, and `livepatch.Builder` would have to
   keep the main's tempo envelope.

Unwarped clips keep their speed and only start elsewhere; warped ones stretch with the tempo, which is Live's
anyway; the smoothing times are in samples and stay. Every exact check rides on (4), so it is days, not hours.

**Envelopes inside clips.** One set has them (the HW003 lanes collage: 17 clips, 8 of them in the arrangement, on
six tracks). Three kinds:

- MIDI controllers in a MIDI clip (pitch bend, channel pressure, a controller: the track's
  `MidiControllers/ControllerTargets.N`): all 8 in the arrangement are these. To play them the hosts must send
  more than notes. A VST2 takes the MIDI bytes as it takes notes. A VST3 has no MIDI controllers: its
  `IMidiMapping` says which parameter a controller is, and the value goes in as a parameter change (the queue is
  there since the plug-in parameters). To measure: how often Live sends a gliding controller, and what a looping
  clip does with an envelope of another length.
- A device's setting or the mixer, moved by the clip on top of the track's own envelope (seen in Session clips
  only). The same `moves` as an envelope of the track, once the rule for the two together is measured.
- An audio clip's own gain or pitch: with warping, and Live's.

Until then a track with such a clip in the arrangement is Live's, as one stem (`clip envelopes`,
`importer.clip_moves`). Before 28 December 2026 the importer did not look, and the renderer played those clips
without their envelopes.

An envelope that never moves only sets the value (`importer._settle`). What the renderer plays is `followed` on the
device, with `switch` and `moves`; `moves` on a track is its mixer, `send_moves` its sends. Still Live's: a
plug-in's parameters and the Compressor's numbers where the lists above say so, a gliding number of any other
device, a send to a "Pre" return, the tempo, a pad's volume, and envelopes inside clips (the section above). A plug-in that follows the song's clock (LFOTool) and is switched off
for a while is given the song without that stretch, so its clock is that much behind afterwards.

## Knobs

`zpkt daw knobs SONG` says how many knobs each plug-in of a song has. `zpkt daw knobs SONG "Kick bus/Decapitator"` lists them:
the name, what it shows now, and what it goes from and to. `--find "attack release"` looks in all plug-ins of the song. Only the
program in Rust does this (`zpkt-host/src/knobs.rs`).

- **It opens the plug-in once more, in a process of its own**, which ends when it has answered. So a plug-in that is open for
  renders never hears of it. For a VST3 that process also makes the controller, the half that knows the names.
- **The scale is found by turning each knob** from one end to the other and reading what it shows (`zpkt-base/src/scale.rs`).
  "40 %" or "1.2 kHz" then has a place, also with the plug-in closed. A volume that shows "75% (-5.0 dB)" takes either unit.
  A pan takes "20 left", however the plug-in writes it.
- **The list is written down** in `<data_dir>/daw/knobs`. It is read again when the plug-in's file or its state is another one.
- **Left out**: parameters that the plug-in hides, that only show something, or that stand for a MIDI controller. An Audio Unit
  is not opened.

Without a song it says how many knobs each plug-in of all songs has. `--sure` also tries whether the scales hit.
Then it turns knobs until three of each are heard, in a plug-in opened for that. A knob that nobody hears proves nothing, so
the next is turned. It names the scales that missed. No song is changed. `--find "serum"` takes only such plug-ins.

**A knob is turned by its name**, for the whole song, in the words that the plug-in shows (`zpkt-project/src/turns.rs`):

    zpkt daw set SONG "Kick bus/Decapitator.Drive=40%"    # or 3, 1.2kHz, Soft: whatever its scale has
    zpkt daw set SONG "Kick bus/Decapitator.Drive+=10%"   # up from where it is; -= is down
    zpkt daw set SONG "Kick bus/Decapitator.Drive=saved"  # back to what the set has

- A percentage of a knob that shows something else is one of its way. So is one of a knob without a scale, or 0 to 1.
- A stand-in's knobs go by the name of the device of Live's that it stands in for, or by its own.
- **What is kept is the edit**: `Kick bus/Decapitator.param4=0.4 (Drive: 40 %)`, with the plug-in's own number for the knob and
  its place from 0 to 1. The saved state stays as the set had it. So versions, variants, a new import and an undo work as for a
  fader, with no plug-in open. `param4=0.4` may be written too.
- **The host tells the plug-in** right after its saved state (`zpkt-host/src/plugin.rs`), whenever it is opened.
- **Some plug-ins take a knob only out of a whole state.** The first time that a knob of a plug-in is turned, it is opened four
  times side by side: told the knob, and given its own new state that has it. If the two do not sound the same, it always gets
  the state. The answer is written down beside the list of knobs.
- **Some hand out a state without the turn** (COLDFIRE as a VST3), so that state would change nothing. Those are told.
- A turn that isn't heard in the test says nothing. That answer is kept for this state and value alone.
- A knob that an envelope moves is refused. Python reads such a song, but does not render it.

## Rounds of our own renders

`zpkt daw round new | take | ready | read` puts versions that `zpkt daw` rendered on the app's `/rounds/` page (hidden
labels, looped bars, a pick and a why): the same files the app's round commands write (`zpkt.app.rounds_cli` runs
it; the app sits above this package, so `zpkt.cli` hands it in). How to run one: `agent/skills/listening-rounds/SKILL.md`.

## Edits and variants

The project is ours to change (`edits.py`): a fader, a balance, a send, a track's switch, a device's switch, one
line each (`Fills 4.volume=-6dB`, `Kick bus/desk Sat.on=false`), a plug-in's knob (Knobs, above). `zpkt daw set` keeps an edit in the project
(importing the set again makes the kept edits again; `--clear` drops them).

Several programs may edit one song at the same time: the chat, an agent's `zpkt daw set`, Python's and the one in Rust. Each
waits until the one before it has saved (`runs.alone`), so no edit is lost.

The arrangement is edited the same way (`edits.arrange`), with beats counted from the song's start: `Hats: cut 16
32`, `Hats: move 16 32 to 48`, `Hats: copy 16 32 to 48` (`... to 48 until 128`: again and
again; `... on Hats 2`: onto another track), `Hats: audio 32 /path/hit.wav gain=-3dB`, `Bass: notes 32
36 36@0+0.5 43@1+0.25v90`; `Hats: clips` lists what a track holds. A clip that a cut goes through is shortened or
split (`edits.part`: an audio clip starts further into its file or its loop, a MIDI clip keeps the notes it played
there) and gets Live's default edge. The renderer plays the edited clips itself; a track whose clips Live has to play
(an instrument of Live's) stops the render with that said, since Live would play the
set's own clips.

An envelope is a line too (`edits.draw`): the target, `@`, and its points as beat:value. `Hats.volume@ 16:-6dB
32:0dB` glides the fader from beat 16 to 32 (`pan`, `on`, `send1` the same way), two points on one beat are a jump,
and `Hats.volume@` with no points takes the envelope away. A device's setting is named by its place in Live's XML:
`Kick bus/EQ Eight.Bands.3/ParameterA/Gain@ 0:0 16:6`, `Kick bus/Compressor.Threshold@ 8:-12dB 16:-30dB`,
`Verb/Supermassive.on@ 0:off 32:on`, and a hosted plug-in's parameter by its number, from 0 to 1:
`Verb/Supermassive.param0@ 0:0 16:1`. A plug-in on a pad of a Drum Rack is named with its pad:
`Drums/Snare/Supermassive.param0@ 0:0.4`. The line writes what the importer would have read from a set (`moves` and
`send_moves` on the track; on the device its `automation`, judged again by `importer._followed`), so the renderer
plays it by the rules of the Automation section. Live does not know of an envelope drawn here, so one the renderer
has no rule for is refused, with that said: a number of a device other than Utility, EQ Eight and the Compressor's
three, a plug-in's parameter that is not in `host.PARAMS`, a switch of a device only Live runs, a send to a "Pre"
return, anything on a track that Live plays as one stem. Not there yet: writing a drawn envelope back into a Live
set (`liveset` lists each as left), and drawing over a part of an envelope (a line replaces the whole of it).

A new track and a new device are a line each as well (`parts.py`): `+track Hats2 audio`, `+track Lead midi
after=Bass out=Drums bus` (as in Live, a track put behind a group's member joins the group; `out=` names the track
it plays into, a group or any other), `Lead/+device from=Bass/2` (a copy of another track's device, by its place or
its name), `Lead/+device utility gain=-6dB width=0.5`, `Lead/+device eq hp=80 bell=1000,-3,2 hs=8000,2`,
`Lead/+device eq bell=300,-4 beats=128-192` (heard in these beats only: it fades in and out in 20 ms just before them,
and outside them the track's sound stays the same to the last bit), `Kick/+device comp threshold=-18dB ratio=4
attack=10 release=80 knee=6 gain=3dB wet=0.5` (a Compressor, its times in ms; `peak=on makeup=on` too), `Kick/+device drive drive=9dB out=-6dB`
(a Saturator; `type=soft` bends the sound, `type=hard` clips it, and the program in Rust plays it); `at=0`
puts a device at a place in the chain instead of its end. Only what the renderer can run itself is added: a hosted
plug-in, an EQ Eight, a Utility, a Compressor, a Saturator, a Drum Rack of ours. Each new device has the XML Live loads it from, as an imported
one has: a copy keeps its own, and a Utility or an EQ Eight is the set's own first one (or Live 12's, which comes
with the package) with the settings written in and read back by the importer, so the renderer and Live are given the
same device. No Compressor and no Saturator comes with the package: a song
that has none refuses the line. A new track has no track of Live's behind it, so its clips cannot be played by Live: an instrument of
Live's on it is refused. On the HW003 drums song a new audio track (a file, a Utility, an EQ Eight, a copy of the
hats bus's transient shaper) and a new MIDI track (a copy of Serum 2 and its reverb, four notes) rendered in 3.7 s,
no Live. Not there yet: taking a device out again (`--clear` drops every edit), a new return.

### Names, groups and tracks that go (`zpkt-project/src/names.rs`)

    zpkt daw set SONG "Fills 4.name=Kick mid"                      # another name
    zpkt daw set SONG '+names {"Kick":"Old kick","Kick 2":"Kick"}'  # several at once, so two can trade theirs
    zpkt daw set SONG "+group Tops" "Hats.group=Tops"              # a new group, and a track into it
    zpkt daw set SONG "Hats.group=none"                            # out of its group
    zpkt daw set -- SONG "-group Tops"                             # the group goes, and its tracks stay
    zpkt daw set -- SONG "-track Noise"                            # a track goes, or a group with all that is in it
    zpkt daw set -- SONG "-empty"                                  # every track, bus and group that holds nothing

- **A new name changes no sound**, and nothing is rendered again. `substitutes.json` keeps the names of the Live set, and
  still fits. So does an older version.
- Two tracks can't have one name, and a name has no `/ = @ : ; "` or `\` in it. Such a line is refused.
- **A new group changes no sound.** It takes the place of its first track, and what that played into. A track that goes into a
  group plays into it, so the group's fader moves it. One with a bus of its own choice goes on playing there.
- **What played into a track that goes** plays where that one did. What was ducked by it is ducked by nothing.
- **Empty** is what has no clip, or only clips without a note, where nothing that isn't empty plays into it, lies in it or is ducked by it. A return is
  never empty. The line that is kept names what went, so it does the same when a set is imported again.
- Only the program in Rust makes these lines (`make rust`). Python asks it.
- `export-set` writes the names into a set. It refuses a song with other groups or fewer tracks, since it can't write those yet.

### Time taken out of the whole song (`zpkt-project/src/time.rs`)

    zpkt daw set -- SONG "-time 32 64"         # beats 32 to 64 go, and what follows closes up
    zpkt daw set -- SONG "-time but 272 304"   # all but beats 272 to 304 goes, and these start at beat 0

- **Every track goes along**, muted tracks and helpers too, so sidechains stay in place.
- **Drawn envelopes close up as well** on tracks, sends, devices, and Drum Rack pads.
- **Held notes over an edge start anew** if at least a beat is left, except on Drum Racks.
- **The song stays as long as what is left**, even when it ends in silence.
- Only the program in Rust makes these lines (`make rust`). Python asks it.

### Versions, exports and old renders (`versions.py`, `renders.py`)

    zpkt daw save SONG "kick up"        # the song as it is, as a version
    zpkt daw versions SONG              # all of them, and which one the song is now
    zpkt daw open SONG "kick up"        # that version into the song
    zpkt daw compare SONG "kick up"     # render it beside the song as it is now
    zpkt daw export SONG [FILE]         # the whole song as a file that stays

**A version holds no sound.** It is the song's settings, packed: well under 0.1 MB for most songs. Its sound is made
again when you open or compare it. What the cache still has is not made twice.

**A version opens as it was**, to the last letter, whatever you changed since. What was in the song is saved first, if it
wasn't yet, so nothing is lost. These parts take care of that:

- Plug-in states are blobs. A blob never changes, and no version loses one.
- The stand-ins for Live's devices belong to the version too.
- A Live set that was saved since doesn't mix into the version. The song stays with the version until the set changes again.
- Sound files are not copied. When one was changed or is gone, `open` names it.

In `zpkt daw chat` it is `save`, `save as kick up`, `saved` and `open 3`.

`zpkt daw render SONG --version 3` renders a version and leaves the song as it is.
`--state FILE` does so with an earlier `project.json` of the song, and may have edits on it (`--variant`).

**Renders** pile up while you work: each edit that you hear leaves a file of the whole song. A render can only be
made again where its song was saved as a version, or hasn't changed since. So save what you may want back.

    zpkt daw renders SONG               # how many there are, and what can go. Deletes nothing
    zpkt daw renders SONG --clear       # delete all but the latest 5
    zpkt daw renders --keep 5           # from now on after every render. "--keep all" ends that

- **It is off** until you say `--keep`. Then only what is rendered from that moment on goes by itself.
- One command is one render, however many files it made. The same sound twice counts once.
- A file stays that a song or a version plays as a clip. So do the songs of the chat's last two messages.
- **An export stays.** It is in `exports/` in the project's folder, or where you say. Nothing is ever written over.
- A set in Live is not looked at. Give Live an export, and not a file from `renders/`.

### Edits in plain words (`say.py`, `words.py`)

    zpkt daw say song_HW003_drums "lower the kick by 3 dB in bars 17 to 24"
    zpkt daw say song_HW003_drums "pan the clap 20% left" --lines     # only say what was understood

A small model on this machine reads the sentence. The edit lines it stands for are printed, and the song is rendered
with them as a variant, the edited place first (`keep`). Nothing is kept: the last line is the `zpkt daw set` that
would. A sentence that leaves something open is turned down, with what to add.

The model only says what kind of edit is meant. Plain code reads the tracks, the numbers and the bars, does every sum,
and refuses an answer that says more or less than the sentence. The model is shown each fader at 0 dB, so it cannot do
the sums. zpkt daw has no edit for a tempo, a compressor or a knob's new value. Those are refused by name.

Bars can be muted or cut. A mute is silent at once. After a cut an echo on the track rings on, and a group has no clips
to cut. "Delete the clips" is a cut, and "mute" is a mute. A loose word is a mute: "drop the hats in bars 17 to 24". A track can be
muted in several places, and come back in some of them.

No model comes with zpkt. It is a GGUF file for llama.cpp (`brew install llama.cpp`). Three settings in `rig.toml` name
it: `edit_model`, `edit_model_prompt` and `edit_model_runner`. A `llama-server` can hold it open instead: name that one
in `edit_model_url`. There are three forms to train a model on:

- **The song spec's (`say.py`).** The commands are edits to the song spec of `zpkt.engine`. `edit_model_prompt` is the
  sentence that the model was trained with. It has levels, pans, the first two sends, a new EQ and fades.
- **zpkt daw's own (`say_daw.py`).** It is used when `edit_model_prompt` is empty. It adds muting, and cutting, moving
  and copying bars. The model can also say that a sentence is unclear, or asks for something there is no edit for.
- **Several edits at once (`say_several.py`).** The model reads a whole message and writes every edit in order, each with
  its own bars. It needs a `llama-server`. See below.

A server at `edit_model_url` can be given another model at any time. So zpkt daw tries each new one on five orders, in
every form, and keeps what it reads in `<data_dir>/daw/edit-model-forms.json`. A model that reads no form gives no
answer. Shadow mode then says so, and writes no answer down as the model's.

`scripts/score_plain_edits.py` tries the model on the sentences of `tests/daw/data/plain_asks.json`. It counts right
answers, refusals and wrong edits. `scripts/time_plain_edits.py` times a sentence from Enter to the sound.

### Several edits from one message (`say_several.py`)

    zpkt daw say SONG "hats down 3 dB, mute the bass in bars 45 to 48, and add a riser"

The other two forms read one sentence with one place in it. In this one the model writes all the edits itself:

    {"edits":[{"do":"level","track":"Hats","by":-3},{"do":"mute","track":"Bass","bars":[45,48]},
              {"do":"cannot","part":"add a riser"}]}

**It is off until a model for it is loaded.** No such model comes with zpkt.

Code holds each edit against the message. A track, number, side or place that the message doesn't say is refused. One wrong
edit is left out with its reason, and the others are made. The model still does no sums: `by` is a change, `to` a new value.

The checks can't catch every mistake. "Hats down 3, clap down 2" with the two tracks swapped is caught. A track that is
named in the message but not meant may pass. So the score of a model counts more than the checks.

Three things are missing before all of it works:

- **Sections.** A project doesn't save where its drop is. So "the drop" is refused until a caller passes the sections.
- **Knobs.** A project doesn't save what a plug-in calls its knobs, or where they stand. A caller can pass the names. Then a
  new value for the whole song works, for the plug-ins in `host.PARAMS`. A change, or a value for some bars, doesn't yet.
- **Tempo.** zpkt daw can't change it.

`python -m scripts.score_several scripts/data/several_asks.json --trained MODEL.gguf` scores a model. It counts messages that
are all right, that miss something, and that have a wrong edit. It does so for the model alone, with the adapters, and with
the checks too. It can also ask an untrained model with examples in its
prompt, and the model for one sentence behind the sentence splitter. The checks were tuned on the messages in that file. So
it shows that a model runs. How good it is needs messages that nobody has seen.

### Say it, and hear it (`chat.py`)

    zpkt daw chat SONG                                  # a conversation. ctrl-D ends it
    zpkt daw chat SONG "hats down 2 dB in bars 17 to 32" # one message. The next one goes on from it
    zpkt daw chat SONG --undo                           # the song as it was before the last message
    zpkt daw chat SONG --keep B                         # one of the versions that a vague message got
    zpkt daw chat SONG --show "make the drop bigger"    # all that would leave this machine. Nothing is sent

You type what to change. A quick model answers with edits. They are made, and the changed bars play.

**It is off**, because it sends words of yours away. `daw_chat = true` in `rig.toml` turns it on. The key for
OpenRouter is read from `~/openrouter.txt` (`daw_chat_key`) at the moment it is needed. No log and no error holds it.

**What leaves this machine** goes to OpenRouter (or to Anthropic, when you ask Claude on the page), and from there to the company that runs the model:

- the rules for the model, which are always the same,
- the song's tempo, its length in bars, and the names of its tracks, returns and master,
- for each track its part (guessed from its name), level, pan, sends, group, whether it is muted or automated, and the
  bars where it is heard,
- for bars that you name, which tracks are heard there,
- your message, and up to 8 earlier ones of the same conversation with the edits that they became.

Paths, devices, notes, sound and transcripts stay here (names of plug-ins and knobs too, until you say otherwise: below). So does the project's own name, but a track's name can hold a
song's name, and then that goes. A test spells the whole request out.

**Each edit can be heard against the song before it.** `a` plays the bars as they were, `b` as they are now. Both are
the same bars at the same moment, and it says which is louder. `undo` puts the old song back, to the last letter.

**A vague message gets up to three versions**, as in "make the drop bigger". `now` is the song as it is. `a`, `b` and
`c` are the versions. The song stays as it is until you say `keep b`. "versions: ..." asks for them with any message.

**A kick gets a round** (`chat_punch.py`). "Seven ideas to make the kick hit harder" gives seven versions, `a` to `g`. Without
a number there are five. Each goes another way: drive, clipping, compression, EQ, room from the bass. They play 8 bars.

- "Compress the kick by 6 dB" works on any track, and so do "drive" and "clip". zpkt adds a device of its own for it.
- The model says how strong, and zpkt finds the threshold or the drive. For that it plays the track by itself. What it
  measures stays here, and the model hears no plug-in's name.
- "I like C, four more like it" makes the next round.

**You can change your mind.** `keep a`, `keep now`, `keep before` and `keep after` put another version into the song, as
often as you like, until a later message changes it.

**It says what is doubtful** (`chat_checks.py`). The edits are held against your words by the checks of
`say_several.py`. Where they don't fit, the edit is made, and "LOOK AT THIS" says why. On 75 test messages it never
doubted a right edit. It found 99 of 112 edits that had lost their bars, which is the quick model's usual mistake.

**It says what you won't hear** (`chat_ears.py`). When the changed bars are silent, or sound the same as before, it says so
and why: "Hats: Tops is muted". The first listen starts at the first changed bar that is heard. A version that nobody
would hear is not offered.

**The answer plays where you listen.** The page tells the chat which bars go round, and an edit that is heard there plays there,
up to eight bars. If it isn't heard there, the chat says so and names the bar that it plays from. This stays on your machine.

**It plays tracks alone** (`chat_solo.py`). "Solo each track on its own key" gives each track that sounds in the bars you
hear a key of its own. No model is asked, and nothing goes into the song. You hear a track as it leaves its own fader, before its
bus. "Write its name" on the page puts the track into your next message.

**It counts in its own lists** (`chat_order.py`). The keys of tracks alone have numbers, and "one at a time, in order" plays them one
after another. "Mute the first two" then means the tracks with these numbers. This is worked out by code, before a model
reads the message. While a track plays alone, "mute this one" means that track.

**It says who is heard** (`chat_heard.py`). "Which tracks are audible?" is answered with names and bars, and "which are muted?" too.
Buses don't count, and a track into a muted bus isn't heard. No model is asked. A track with a gate is rendered alone for this:
only its sound tells whether the gate is open in these bars.

**A bare word means all of its kind** (`chat_checks.py`). "Mute vocals and kick" mutes each voice and each kick that is heard, and
"mute fills" mutes each fill. "Mute the kick" may mean one of them, so the model decides that. "Mute Vocals" is a name.

**It plays what you ask to hear** (`chat_play.py`). "Play from bar 9", "loop 1 to 8" and "play the drop" play these bars, with
no model and no edit. On the page the open card plays them, with its versions. An edit that would change nothing isn't written.

**Options are offered, and none is made.** "Two options for the hats" gives two versions, and "each on its own button" too.

**A track that can't be played yet doesn't silence the song.** The others are heard, before and after, and the chat names
what is left out. A bus is heard without the effect that is missing. `zpkt daw render --rest` does the same.

**"All tracks" are those of the music.** A click, a monitor track and an empty track stay as they are, unless the message
names them. The chat says which. "Unmute all tracks" also opens those that are muted in some bars only.

**It says what is not done.** A part for a track that the song doesn't have is named. The other parts are made.

**A message is one step.** When an answer breaks off, or `zpkt daw set` refuses an edit, nothing is changed. An edit
that can't be made is named, with why, and the others are made.

**Who answers** (`openrouter.py`): DeepSeek V4.1 Flash, at three hosts one after the other. When none of them answers, or an
answer can't be read, Claude Sonnet 5.6 is asked once. "careful: ..." asks it at once. It says who answered and what
it cost. After $2 in a day it stops (`daw_chat_dollars`).

**Without internet** (`offline.py`) a small model on this machine can take the simple messages. It is off until
`daw_chat_offline` in `rig.toml` names its file, a GGUF that knows the form of `say_several.py`. `llama-server` has to be there.

- It is asked only when OpenRouter can't be reached. A busy host or a refused key is no such case.
- It takes a message that names each track and its amount: "bass down 2 dB, and mute the clap in bars 9 to 12".
- It takes nothing that compares tracks, takes something back, moves a knob or leaves something open. It says which.
- If the checks doubt any of its edits, nothing is changed.
- It starts with the first such message, if 3 GB of memory are free. It ends after 10 minutes, or when the internet is back.
  When you ask it by its own button, it stays for the 10 minutes.
- On 66 made-up messages of this kind 54 were right and 1 to 3 wrong. The word check was written on 38 of them.

**It measures what only the sound can answer** (`chat_hears.py`, and `zpkt daw hear` in Rust). No model is asked, the song
isn't changed, and no render of yours goes.

- "How loud is the drop?", "is the kick louder than in the intro?", "what's the loudest track in bars 33 to 48?"
- "Does the bass mask the kick?", "how strong is the kick's low end in the drop?" It compares them while the kick hits.
- "What's harsh in bars 40 to 48?", "why is the drop so muddy?", "how wide is the drop?"
- "Bring the drop to -8 LUFS" is measured, made and measured again. It says when the peaks then clip.
- Say once where a part is: "the drop is bars 33 to 64". "And in the intro?" goes on from the last question.
- Where an edit follows, it is offered: "yes" makes it, and the same is measured again.
- A track is measured alone, after its fader and before its group and the master.
- A track counts only where it can be heard: every track, group and bus on its way to the master is on.
- When nobody can hear what you ask about, it says what is muted. It goes on with the tracks that play that part there.
- It says where a sound is strongest, not whether that's too much. A hit shorter than 0.1 s reads up to 2 dB weaker.
- The numbers stay on this machine. The model hears of such a message later without them.
- `zpkt daw render SONG --track Kick --into FOLDER` makes files for a measurement: they count for no render of the song's.

**More kinds of edits** (`chat_kinds.py`) join as modules of their own, one for each kind. The model hears of a kind only
when a message needs it. So a plain message is asked as ever, to the letter.

- Some kinds have to tell the model more of the song than its track list, such as notes. Those wait for your word.
- `daw_chat_tells = "notes"` in `rig.toml` names the kinds that may tell. Until then the chat says what would leave.
- To see it all without sending anything: `ZPKT_DAW_CHAT_TELLS=notes zpkt daw chat SONG --show "..."`.
- **A plug-in's knob** (`chat_knobs.py`): "Decapitator's drive to 40%", then "a bit less". It turns for the whole song.
  - With `daw_chat_tells = "knobs"` the model reads the names of the plug-ins on the tracks that the message is about. It reads up
    to 16 knobs of each: the name, the value now, and what the knob goes from and to.
  - A knob that shows presets, samples or wavetables is left out. No path, no saved state and no sound goes out.
  - Without the switch no name of a plug-in or a knob leaves, also not of earlier messages.
  - "Pan osc A a bit left" turns the plug-in's own pan. "Pan the lead left" moves the track, as ever.
  - "Turn the drive down" is a knob that is there. "Drive the kick" and "more drive" add a device (`chat_punch.py`).
- **The tracks themselves** (`chat_tracks.py`): "rename Fills 4 to Kick mid", "delete the empty tracks and buses", "put the hats and
  the clap in a group called Tops", "take the pad out of its group", "ungroup Tops".
  - The answer names everything that went, and the plug-ins that no other track has. `undo` brings all of it back.
  - A track that is heard, or that ducks one, isn't deleted at once. The chat says so and asks. "Yes" deletes it.
  - A renamed track still answers to its old name, where that can mean nothing else: "Fills 4", and not "kick".
  - The model hears nothing new for it but which track lies in which group.
- **More of the song** (`chat_sees.py`). These names in `daw_chat_tells` each let the model have one part. All are off at first.
  - `here`: the bars and the version you hear, what plays there, and what the last edit did there. So "this" has a meaning.
    An edit is still for the whole song, unless you name bars or a part, or say "here".
  - `sounds`: what each track plays, measured on this machine: "kick on every beat". It finds a kick that isn't called one.
  - `names`: what clips and samples are called. A sample goes by its file's name, never by its path.
  - `all`: the knobs of every plug-in, and the notes.
  - `looks`: the model may look any of this up by itself before it answers, or have something measured. A clear message needs no look.
  - No sound, no path, no key and nothing of another song goes. `scripts/chat_session.py` compares how right the model is with each.
- To write a kind, read the top of `chat_kinds.py`. `tests/daw/test_chat_kinds.py` has a whole example.

What to know:

- `zpkt daw chat SONG` begins a new conversation. One message on the line goes on from the last one, for 6 hours.
- "Down 2 dB" is 2 dB from now, whatever was said before.
- A project doesn't know its sections. Say once which bars they have ("the drop is bars 33 to 64"), then use the name.
  It holds for this song from then on, also in a new conversation, until you say other bars.
- "Repeat the kick of bars 69 to 76 through the whole song" and "loop bars 17 to 24 of everything until bar 96" work
  (`chat_arrange.py`). So does "let Kick 2 play what Kick plays", for two tracks of the same kind.
- Clips go to any beat (`chat_beats.py`): "start the vocals on beat 3", "the hats half a beat later".
  - "Try beats 2, 3 and 4" gives you A, B and C beside the song as it is.
  - "The clips" are those that your last edits put there. "The vocal clips" are all of that track.
  - "The first measure" is bar 1 of the song. For clips that begin after bar 8 it can be their own bar, and the answer says so.
  - "Shift them back" takes back the last move alone. What you edited since stays.
  - A clip that lands on another one covers a piece of it, and the answer says so.
  - For such a message the model hears where the clips of those tracks begin and end. It hears no names of clips.
- When the model makes half of a message and says nothing of the rest, the stronger one gets the rest. What is still not done
  is named (`chat_checks.undone`).
- A track that was renamed since goes to the model by its new name, also in your earlier messages.
- An EQ can be for some bars, as in "cut the mud on the bass in bars 33 to 48". Tempo can't be changed here yet.
- An EQ and a copied clip are taken back by `undo`, and not by words.
- `daw_chat_program` names another `zpkt` that makes the edits and the sound. Without it that is the program in Rust, if you have built it.
- The conversation, the sounds of the last 20 steps and the cost are in `<data_dir>/daw/chat`, for you alone.
- In shadow mode your own message is the prompt, so nothing changes there.
- `scripts/chat_without_python.sh SONG` checks that the chat and its page in Rust work with no Python. It leaves the song as it is.

**The same on a page**, for the phone and the Mac: `/daw/chat` in the app (`zpkt.app.chat_page`). It is off with the same
switch.

- The changed bars play as soon as they are there. Music that plays goes on, and the new sound comes in at the same place.
- Before and After are named, because you asked for the edit. What A, B and C do shows only after your pick.
- A, B and C play equally loud, since the louder one always seems better.
- Only a tap on the page sends a message. No token does, so no agent can.
- **Versions** at the top saves the song and opens an earlier version. What was there is saved first.
- **Song**, the tab beside Chat, shows the whole song: every track with clips, and what plays in each clip. It is the view
  of `/line/` (`static/shell/timeline.js`), and here it draws the project (`timeline.py`). Live has no part in it.
  - What nobody hears is pale, also when the group that it plays into is muted. A tap on a clip opens it and says why.
  - It follows every edit, undo and version within two seconds, also those that were made elsewhere.
  - The sound goes on when you change tabs, and what you typed stays.
  - A tap beside the clips goes to that place. A drag moves the song, and a pinch zooms.
- Your picks and why are in `<data_dir>/daw/chat/picks.jsonl`, for you alone. Nothing learns from them yet.

**The same in Rust** (`zpkt-daw/crates/zpkt-chat`) does what Python's did at the commit that its `ported.json` names. New
kinds of edits come to Python first, and are ported in one go.

- `zpkt pages 8985 8988` serves its page with no Python (src/zpkt/app/README.md).
- `zpkt daw chat` starts Python's chat wherever a Python can be started. With `daw_chat_rust = true` in `rig.toml`, or with
  `ZPKT_PYTHON=off`, the one in Rust answers.
- Both read and write the same conversations and settings, and tell the model the same. So you can go back at any time.
- It keeps the rules that you give in a conversation (`standing.rs`). Python's forgets them after eight messages.
  - A rule is "from now on don't touch the vocals", "no fader ever goes above -6 dB", or "leave the kick alone".
  - Each goes along with every later message, in your own words. The model does the rest and says what it left out.
  - "You may touch the vocals again" ends that rule. "Forget that rule" ends the last one, and "forget all rules" each of them.
  - An edit of a track that you put out of reach is marked with your words. LFM3 reads no earlier message, so there it isn't made.
  - A new conversation has no rules, and an opened version begins one.
- One part isn't ported: the wider view of the song (`chat_sees.py`). It is off unless `daw_chat_tells` names a part of it.

**Several models answer one message** (`zpkt-chat/src/chat/pool.rs`). Only the page in Rust can do this. `ChatApi.send` names
the model: `lfm3`, `deepseek` or `claude`. A second model can be asked for the same message at any time.

- All their versions stand in one list. Each has the name that its model gave it, and the page says who made it.
- One model's clear edit goes into the song at once, as ever. With a second model, or a newer message, all are options.
- A model that gives up passes the message on by itself: LFM3 to DeepSeek, and DeepSeek to Claude. Its area says so.
  - It gives up when it isn't sure, when nothing in its answer can be used, or when it fails or takes too long.
  - An answer in words ends it. So does a question back, and a clear word on why it can't be done.
  - No model gets a message twice by this. Stop ends all of it, and so does the day's limit for DeepSeek.
  - `daw_chat_passes_on = false` in `rig.toml` switches it off.
- Every version is made from the song as it was before the message. So a pick puts one in place of another.
- When the song changed since, a pick makes the versions anew first. It says so, and you listen again before you pick.
  A tap that comes from before that puts nothing in.
- A late answer changes only its own card. An answer to a conversation that ended is put aside.
- One change at a time touches the song. The plan of it is written down first, so a crash leaves song and log in agreement.
- Each model hears what the others said and made, by name, as a report. It never reads that as its own words.
- `tests/app/test_several_models_in_rust.py` has the rules, and a test that taps at random.
- `tests/app/fuzz_several_models_in_rust.py` taps for much longer, with invented models. Run it by hand after a change here.
- `scripts/chat_models.sh SONG` asks each model about the first track that is heard, on a Mac. It says which of them answers, and it leaves the song as it is.

**Claude** (`zpkt-chat/src/claude.rs`) is Claude Code on this machine, with your plan. It is off until `daw_chat_claude` in
`rig.toml` names a model, such as `"sonnet"`. No key is used, and no dollars of the day's limit.

- It gets the rules, the song's track list, the conversation and your message. These go to Anthropic, not to OpenRouter.
- It gets no tools, none of your settings and an empty folder. So it can read no file and run nothing.
- Claude Code adds the date, the kind of machine and the name of your account by itself.
- `CLAUDE_BIN` names the program. Without it that is `~/.local/bin/claude`, or `claude` on the path.

- `tests/daw/test_chat_in_rust.py` holds the two against each other: every sentence of the tests, the edits, and whole
  conversations with a made-up model. It steps aside while Python's files are newer than the ported ones.
- `uv run python -m tests.daw.chat_ported COMMIT` writes their marks down anew, after a port.

### Whole sessions with the chat, tested (`scripts/sessions.py`)

A single message on a tidy song can pass where a conversation fails. So after a change to the chat, run whole conversations:

```
uv run python -m scripts.sessions replay                                         # a made-up song, recorded answers. Free
uv run python -m scripts.sessions replay --file scripts/data/hw003-dec29.json    # a real session of 34 messages. Also free
uv run python -m scripts.sessions replay --file FILE --project NAME --ask        # on a copy of the song itself, with the real model
uv run python -m scripts.sessions goals --file FILE --project NAME --ask         # a second model chats until it has what it wants
uv run python -m scripts.session_sizes --file FILE --project NAME --ask --most 1  # the same with more and more of the song in each question
uv run python scripts/daw_monkey.py --walk 300                                   # random edits, undo and versions, by the chat
```

- **Code judges each answer** (`scripts/session_judge.py`). A track is silent when Main stays the same without it.
- **A sidechain is no sound.** A kick behind a muted bus may still duck the bass. That doesn't count as heard.
- **A wrong answer counts once.** The song is put right before the next message.
- **Some messages are left out.** A person typed them only because the chat went wrong before.
- **`--right` stands in for a model that is always right.** What fails then is the chat's own fault.
- **`--project` works on a copy** without the renders. It has its own plug-ins and its own costs, and stops at `--most` dollars.

The session of December 29, 2026, with the answers that DeepSeek gave then (HW003's names and bars, played by tones):

| Chat | Messages right | With a model that is always right |
|---|---|---|
| df3288fe, of that noon | 15 of 33 | 23 of 32 |
| 36c43239, two hours later | 22 of 29 | 27 of 28 |

None of this can tell whether a song sounds good.

### Post hoc model adapters (`adapters.py`)

A post hoc model adapter is a small rule in plain code that runs after the model. The trained model stays as it is. The
rule puts right one mistake that the model makes again and again. It is not a LoRA adapter: nothing is trained.

There are four. The first two are for the model for one sentence:

- **`muted_or_cut`.** The model cut the clips for "drop the hats in bars 17 to 24". The rule makes that a mute. On 75
  real edits that the model had never seen, wrong edits went from 4 to 1, and right ones from 62 to 65.
- **`right_end`.** The model took the number after "from" for the end of a fade. The rule turns that answer down, and
  asks for both ends.

The other two are for the model for several edits. Its training left out two things:

- **`masters_name`.** It never saw a song with a master. When a message speaks of the master, the song is shown with a last
  track called "Master". The answer then gets the project's own name for it.
- **`mute_or_cut_beside`.** It wasn't told which words are a mute. "Lose the hats" is a mute, and "delete the clips" is a cut.
  The words of that track's own clause decide. For "remove" alone the model's answer stands.

**Use one when** the mistake repeats and the words alone can settle it. It works at once, and it can be read and tested.
**Train instead when** the right answer hangs on the meaning of the whole order, or when a rule needs exceptions. Add no
rule for a single miss that no word explains.

To add one:

1. Find a mistake that repeats in a test, and the words that go with it.
2. Ask the person what those words should do, if they can mean two things.
3. Write the rule about words in general, never about one sentence.
4. Put it in `adapters.py`, and call it where `say_daw.py` takes the answer.
5. Test that it breaks no right answer. Try the orders of `tests/daw/data/plain_asks.json` and the training examples.
6. Make the examples page follow it (`examples.py`), so that the next model learns the same.

A rule written after a test has seen that test. So the better score needs new sentences to prove it.

Try each rule again with every newly trained model. Score the model with the rule and without it. **A rule that no
longer changes an answer goes.**

### Shadow mode (`shadow.py`)

    zpkt daw set song_HW003_drums "Hats.volume=-9dB" --prompt "drop the hats 3 dB"

In shadow mode every edit of an agent goes to the small edit model too. The agent's own edit is made as always. The
model reads the `--prompt`, and its edit is shown under the answer as an option. **An option is never applied by itself.**

    song_HW003_drums: 1 edit(s)
      Hats.volume=-9dB
    the edit model's options (not applied):
      1. "drop the hats 3 dB"
         Hats.volume=-9dB
         the same as yours

- **It is off by default**, because no model comes with zpkt. `edit_model_shadow = true` in `rig.toml` turns it on.
- **What needs a prompt:** `set` with an edit, and `render` with `--variant` or `--vary`. In the app it is an agent's
  `daw_edit`, and `daw_render` with `edits`: there it is `prompts`. Without one the edit is refused, and the refusal shows
  how to add it. A command that only looks needs none, and nor does a render of the song as it is.
- **Several things at once** take a `--prompt` each. The model does one edit at a time best.
- **The daw does not wait for the model.** The two work at the same time. The options get 4 more seconds once the daw is
  done. Without a model the edit is made all the same, and the output says that there are no options.
- **With `--json`** the options are in the answer, as `edit_model`. So they are in the app's reply.
- **Each call is written down** in `<data_dir>/daw/shadow.jsonl`, on this machine only: the prompts, the project as it
  was with its real mix, which model answered, its answers and what the agent did. It can show how good the model is on
  real work. What the model `read` has stand-ins: it is shown 120 BPM, and each fader at 0 dB.

A script that times the daw alone sets `ZPKT_EDIT_MODEL_SHADOW=false`.

### The log of plans (`planlog.py`, `asked.py`)

"The drop doesn't hit" asks for several edits, and names none of them. Somebody has to plan. Today that is the agent.
Later it can be a small model, once it has learned from what happened here. This log is what it will learn from.

There is one record for each message a person typed.

| In it | What |
|---|---|
| the message | the person's words, and up to three messages before it |
| the song | tempo, bars and tracks: each one's part, level, pan, sends, and the bars where it plays |
| the last three edits | because "less than that" is about one of them |
| the plans | their steps, who made them, whether the person saw them. One that was turned down stays |
| the changes | what the person did to the steps, with what was there before |
| the calls | each command that came of it, with its prompts and edits |
| the picks | versions compared by ear, and the gain that matched their loudness |
| the fate | kept, undone or replaced, by whom, and how that is known |
| the unknown | what nobody knows. It is never guessed |

- **Nobody retypes a message.** The agent's program writes down what is said to it. `asked.py` finds the message there,
  for Claude Code, Gemini CLI and the app's own chat. A message that a program sent is marked, and its words are left out.
- **An agent's prompts are the steps of its plan.** Shadow mode asks for them already. All that came from one message
  shares that message's id.
- **What became of an edit** is read from the song. A later command may set the same thing again, or drop it. That is no
  word from the person, so the record says so. A tap on a page counts for more.
- **A message that led to no edit counts too.** "Nothing to do" and "zpkt can't do this" are answers that a model has to
  learn. Such a message is written down when it came after one that led to an edit, in the same session, and is about
  music. Why there was no edit, only the person can say. Until then nothing learns from it.
- **What it can't see:** a session without any edit in zpkt daw, and an edit that was made while shadow mode was off.
- **Where it is:** `<data_dir>/daw/plans/log.jsonl`, on this machine only, readable by its owner alone. Lines are only ever
  added. Each has the format's version.

`python -m zpkt.daw.planlog` prints how much there is, in numbers alone.

### The page of plans (`plans.py`)

`/daw/plans` in the app shows a message and the steps that were made of it. It is there to be tried: **its messages are
invented, and nothing learns from the answers.** They have the log's form, in a file of their own, `tryout.jsonl`.

- **A step** is one plain sentence. A tap on − or + changes its number, and the sentence follows. Tap the step to say it in
  other words, to change its bars, to move it or to remove it.
- **Who can make it** is on the step where it isn't the small model. Only an agent can write notes, make a track, add a
  device, turn a knob or draw a move (`by_agent.py`). These are right steps all the same. A step without an
  amount asks for one, and offers 2 dB.
- **Listen** plays a few bars before and with the plan, and with what the agent did. They loop together and are equally loud,
  because the louder one always seems better. An invented song has a simple stand-in sound, made in the browser
  (`static/hear.js`). It leaves out what it can't play, and says so. Real renders can take its place as files.
- **Keep**, **Wrong idea** and **Nothing to do** are the answers. There is one box for the person's own words. Undo brings
  the last answer back, with its changes.
- **One answer teaches two things** (`plans.teaches`): the message with its right steps, and each step with its edit. It also
  says which steps were not right.

The blind page `/daw/sheet` looks and works the same way (`static/judge.css`).

### The locked songs (`locked.py`)

A model that has seen a song knows it. So a fair test needs whole songs that nothing has learned from.

- `python -m zpkt.daw.locked --pick` chooses them once. It locks songs until 50 asks are behind the lock. The song with the
  most asks stays open, and so does at least half of all asks.
- A song that comes up later is locked when a hash of its name says so. That is one song in five.
- **Whatever learns has to go through it.** `planlog.to_learn_from()` leaves locked songs out. `locked.guard(rows, by)` raises
  when a row is about one, and writes down that something learned. The examples page keeps them out of `train.jsonl`, also
  those that were approved before.
- `--pick --again` chooses anew, as when the songs of more asks are known. It refuses once anything has learned.
- "HW003 drums", "song_HW003_drums" and "hw003 v2.als" are one song.
- **Many small songs, and never the biggest.** A test on many songs says more than one on many asks of a single song. New
  songs mostly go to learning, so that side grows by itself.
- **An ask whose song nobody knows is for neither.** It may be about a locked one, so nothing learns from it.

A person rarely names the song. `scripts/compile_transcripts.py` finds it in three places, and says which it was:

1. A command of the same session names a set or a project.
2. It is the only song of that session.
3. The machine's own files show only one song around that time (`songs_at.py`): changes in the mix, saves in Live and their
   backups, measurements, renders, and Live's log.

Where these disagree, nobody knows.

### Which small model can plan? (`scripts/try_planners.py`, `sheet.py`)

A planner turns "the drop feels weak" into steps. The edit model turns each step into an edit. This test asks how big the
planner has to be. It asks four ways the same 30 invented messages, about three invented songs.

| Way | What |
|---|---|
| small | a model of about 1B plans, the edit model follows |
| large | one of 3B to 4B plans, the edit model follows |
| large alone | the large one writes all edits itself |
| no stats | as large, but nobody tells it how loud, sharp and bright each track is |

- **What the program counts:** plans whose edits this song can take, changes that are too big, seconds, and memory.
- **What a person says:** which plans they would want to hear. The page `/daw/sheet` shows them side by side, in a
  shuffled order. It never says whose they are. It asks 12 messages at a time, those with the most different plans first.
- **What it does to zpkt daw:** `edits` times the same edits of a real song three times. First without a planner, then
  with one in memory, then with one that is asked all the time.
- **What it can't say:** how good a model is once it has learned from a person. The stats are invented too, so that way is
  only a hint.

It downloads nothing and trains nothing. It needs two GGUF files that are on the machine already. It starts a
`llama-server` of its own and ends it, and only asks the one that has the edit model.

### Which agent is quick enough? (`scripts/time_agents.py`, `scripts/agent_doors.py`)

An edit is heard in under a second, so the agent is most of the wait. This times agents that are asked by API: the
seconds from a message to the right edit, and where they go. The messages are about invented songs of 12 to 400 tracks.
Some ask for one edit, some for eight. Some are loose, some are sums, some are questions. Ten are vague goals, and
sixteen go on from the message before, like "a bit less".

- **The loop.** The model gets short rules, the song and the message. It has one tool, which takes all edits in one call.
  Each edit is made as soon as it has arrived. The model is only asked again when an edit could not be made.
- **Other ways, for comparison.** Edits written as plain lines, a model that has to ask for the song, and nothing cached.
- **A rule in place of names.** An edit may say "every clap that plays in the drop". The program then finds the tracks.
  A quick model makes mistakes when it has to go through a long song itself.
- **All sentences at once.** Each sentence of a long message is a request of its own. That halves the wait, and makes a
  few more mistakes.
- **A pair.** A quick agent answers, and may hand a vague message to a smarter one.
- **Right or wrong** is checked on the song by code. Edits that sound the same count as the same. A vague message has no
  one right answer. The program checks that its edits are possible, not too big, and go in a direction that makes sense.
  A person judges the rest on `/daw/sheet`.
- **Hosts.** One model can run at ten companies. `--size hosts` gives each the same messages. Some are too busy, and one
  broke the names of fields. So the program mends such a name, counts it, and goes to the next host when one is busy.
- **It costs money.** `plan` shows what a run would cost and asks nobody. `run` needs a limit for itself and one for all
  runs together. It sends nothing that could go over either.
- **What leaves the machine** is invented: the songs, the messages and the rules. It reads no song and no log of yours.

The key for OpenRouter is read from `~/openrouter.txt`. `--stand-in` runs it all with a pretend model, for free.

### Examples you approve (`examples.py`)

A model learns from pairs: an order in plain words, and the edit that it means. Shadow mode's log has real orders in it.
So do your old transcripts, once `scripts/compile_transcripts.py` has compiled them. But an agent's edit can be wrong, and
so can the model's. **Nothing goes into the data until you approve it**, on the page `/daw/examples` of the app.

The page shows one message at a time, as a whole. Under it is a list of all the edits that it asks for.

- **The list.** Tap an edit to change it, tap × to remove it, or add one. What has no edit yet is named below the list.
- **Your own words.** Write what should have happened, and tap **Read my words**. The list then shows what was read.
  What zpkt can't read stays in the list as your words. They are always kept, and never stop you from going on.
- **Approve** takes the list as the answer. **Not an edit** is for a message that asks for none. **Undo** takes your last
  answer back. **Later** shows it again another time.
- **None of this fits?** has three more answers. zpkt should ask how much, or what is meant, or it can't do this yet.

`orders.py` takes a message apart. "Drop the hats 3 dB and mute the clap in bars 9 to 16" is two edits, and only one of
them has bars. The model reads one sentence with one place in it. So an approved message makes one training example for
each piece whose words say its edit in full. What you wrote makes examples of its own.

Some answers make none, and are kept all the same. For "make it quieter", answered with 3 dB, there is no example: the
model copies numbers and never makes one up. The page counts these.

**What the agent did.** Where your words leave an edit open, the page offers the agent's own. `from_live.py` reads those
that were made in Live: faders, pans, mutes and the tempo. The code is never run. What else it changed is named.

**What comes first.** The one where a single tap teaches the most.

1. All its edits are read, and the model got them wrong or gave none.
2. A few words of yours make it whole.
3. Only the agent's edit is there.
4. The model has it right already.
5. Nothing is read, so it takes your own words.

In each group, wording unlike what you approved comes first. The page says why it shows each one. Messages that ask for a
new part, other notes or an effect are **set aside**, since only an agent can make these. The page counts them, and has
a button to go through them. `examples.shape()` prints counts about all of this, and nothing that anybody wrote.

**What is held out.** One session in five is only for testing, and so are the locked songs (`locked.py`). Its examples come up at random, one in five, because the
hardest ones would make an unfair test. What is worded like one of them is not trained on either.

**Where it is.** `<data_dir>/daw/examples`, on this machine only. `decisions.jsonl` has every answer. `train.jsonl`,
`test_yours.jsonl` and `test_agents.jsonl` are made from it, in the form of `say_daw.py`. Nothing here starts a training.

**Who can approve.** Only a tap on the page itself. No token will do, so an agent can't. It cannot stop a program that
runs as you and writes the files itself.

The choices are at the top of `examples.py`: how much is held out, how many come up at random, when there is enough to
train on, whose words count, and how many right edits in a row a kind of edit needs before it could do without an agent.

### Back into a Live set (`liveset.py`)

`zpkt daw export-set PROJECT OUT.als` writes the project back into a Live set, so that what was built here can be
taken up in Live by hand (Anthony, 27 December 2026: substitutes "that we can bring back to Live as needed, that way
I can use them when I put my hands on the DAW, for example when working with a teacher"). The file is always a new
one: a copy of the set the project came from with the project's edits in it, never the source set and never a file
that is there already. What goes over: faders, balances, sends and switches that an edit changed; the clips of
every track whose clips were edited (a clip that is as the set has it stays the set's own element, a changed one is
written onto a clip of the same file from the same track, so its warp markers go along, and notes are written
anew); the devices the project added; new tracks, each made from a track of the set's own kind and placed, grouped
and routed as the project says. With `--substitutes` each device of Live's that `substitutes.json` names gives
way to its stand-ins: a VST3 plug-in as a plug-in device of Live's with its class and its fitted state, an EQ Eight
or a Utility with the fitted settings, and a device that does nothing in the song is switched off. Left as Live's,
and said by the command: chains side by side (the Roar on HW003's kick group), a Compressor or Saturator of the
renderer's as a stand-in, and stretched clips (the renderer's stretcher is no clip of Live's).

It is checked without Live, every time: the written set is imported into a folder of its own and held against
the project, track by track (order, group, routing, mixer), clip by clip (every setting the importer reads) and
device by device (what it is, its switch, its settings, its saved state). `--null` also renders both in the
renderer, each from its own data into its own cache, and compares the audio: Main when the renderer can make it
without Live, else every track it can. On a copy of the HW003 drums project with 27 edits (clips cut, moved and
copied on five tracks, notes written, a fader, a balance, a send, switches, three new tracks, six new devices):
59 tracks, 142 clips and 218 devices read back as the project, and all 10 tracks the renderer makes without Live
came out as the same samples. With `--substitutes` (13 stand-in plug-ins written, 2 devices switched off, the Roar
left), 222 devices read back as the project with its substitutes, and Main over the whole song, 28 jobs made from
the written set alone, is the same samples as the project rendered with `--substitutes`.

A copied part leaves behind what it says about its old place: an envelope that moves another track's settings, the
settings kept for another plug-in, a rack's routes by its old place in the chain, the number Live gave the original
for scripts. The written set is then searched for what Live never saves (`zpkt.ableton_live.als.faults`: clips that
lie over each other, a track that plays into a group it is not in, a route to a device that is not there). A fault
that the source has not stops the write, and the file is not kept.

Not settled: Live itself. On 28 December 2026 Live quit after it had opened an edited set written back this way, and
the cause is not known yet. `zpkt ableton_live als crash` prints the start of Live's latest crash report, and
`zpkt ableton_live als check FILE --against SOURCE` says what a written set changed and which faults it brought in.
`scripts/open_sets.py` opens test copies in Live one after the other and says which of them make it quit.
The parts Live has never been handed in this form are the least sure: a plug-in device made for a plug-in the set did
not hold (its parameter list is left empty for Live to fill), a new MIDI track, and notes written anew. Open the
file in Live once before relying on it. Also not there: a set with no MIDI track cannot get a new one (the
package's model is an audio track), a track whose fader has an envelope gets the edit as its fader's value (Live
plays the envelope), and clips that are switched off in the set stay only where no clip of the project lies.

A render can make several states of the project at once: each `--variant "edit; edit"` is one, `--vary
"a.volume=-6dB,-3dB,0dB"` is one per value, `"as is"` is the project unchanged. The variants share their jobs: what
they have in common is made once, and all that Live has to do for all of them goes into one patch set, one trip.
Five variants of the whole HW003 drums song took 105 s (61 jobs, 19 Live stages, one trip); Live alone needs five
exports of 28 s and somebody to make each edit. Checked against Live: with Collage switched off in both, our Main
is -75.9 dB from Live's.

### From the app (`zpkt.app.daw_commands`)

The app's agent renders and edits here by default (Anthony, 27 December 2026: "we don't go to Live by default"). It
has two tools, both commands on the app's bus and both makes, so it needs no tap: `daw_render` (`daw.render`)
renders the mix or up to four tracks of a project over a range of bars with the renderer and never sends a stage to
Live (what the song lacks comes back as `missing`, status 409), with `edits`
tried for that render only; `daw_edit` (`daw.edit`) keeps edit lines in the project, the whole batch or none. Each
file a render makes is measured into the audio log (`logbook.rendered`), so `audio_known` answers for it. The
project is the one named, or the one that came from the set the desk is on. In an app that runs without Live
(`zpkt app --without-live`) these are the agent's only tools for sound.

Still to do there: the song build (`zpkt build run`) has no path through this renderer; `daw_render`
has no "loop" or "clips" range and no way to let Live make the stages only it can (`zpkt daw render
--ableton-live` does); an edit cannot be taken back one at a time from the app (`zpkt daw set PROJECT --clear`
drops them all); and the agent cannot import a set or write one back (`zpkt daw import`, `zpkt daw export-set`).

## How fast, how close (HW003 drums, the whole song: 132 s of audio, 13 Live stages)

| | Time | Against Live's own export of Main |
|---|---|---|
| Live's own export | 28 s | (two exports of one load differ by -96 dB) |
| First version: a trip per chain level | 151 s for 32 beats | -66.8 dB |
| One trip, a track per job | 121 s | -53 dB |
| One trip, a track per stage, Live's clip and fader rules | 66 to 82 s | **-81.9 dB**, every stem exact but one bus |
| Live plays the tracks' own clips; its files are renamed into the cache | 62 s | -81.9 dB |
| Our own audio is written behind the render's back; only what a goal needs is made | 50 to 54 s | -81.9 dB |
| The same with `--stay` (the patch set stays in front) | 36 to 41 s | -81.9 dB |
| One fader changed, warm cache (4 stages back to Live: the song's bus and master chains are Live's) | 40 to 43 s | |
| The same again, nothing changed | 0.6 s (all from the cache) | |
| EQ Eight and Utility of our own: 7 Live stages, not 10 (`--stay`) | 36 to 39 s, as before | -80.6 dB |
| The quick export and a patch set that Live need not ask about (below): one fader changed, `--stay` | 23 to 28 s | |
| The same with the cache and the trip's files on a fast disk (`zpkt daw fast`, below) | **8.8 s** | |
| One stem whose chain is an EQ Eight (Atmosphere 1), cold | **2.5 s**, no Live (33 s when Live did the EQ) | exact (-127 dB) |

A cold render is still slower than Live's own, and all of what is left is Live. A render says where its time went
(`of that: Live 35.3 s, the song back in front 13.4 s, our own jobs 0.1 s, writing files 1.1 s`). Inside a trip
(measured before the quick export, below): 3 to 4 s to build the patch set, 6 to 14 s for Live to open it, 22 to
24 s to export ten stages (13 to 15 s of export dialog before the first file, then about half a second a track),
and 13 to 15 s to open the song again. `--stay` leaves that last part out: the patch set stays in front and the next render without `--stay`
brings the song back, also when it takes everything from the cache and makes no trip of its own (the rig keeps a
note of the song, `stayed.json` beside the trust file). Stages in a row on one track that all go to Live are one stage, one track.

What the renderer does itself costs a tenth of a second for this song. It used to cost ten: the project folders are
on an external disk that takes half a second to write a song-length array (46 MB) that a millisecond of arithmetic
made. So audio made in a run is read from memory and written to the cache in the background, once Live is busy
with the patch set; the sound before a fader, known from the sound after it, is kept as a note (`<print>.link`,
a division) instead of a file; a sum that Live did inside a patch set is not made again by us; and the export no
longer reads every file through to check it (1 to 2 s a trip, 8 s for 15 files the disk has to fetch): `adopt`
checks each file's length from its header, and the file a render gives out is checked for NaN and infinity.

To get under Live's own time the trip itself has to go, and that means stages the renderer does itself: this song
has no hosted plug-in at all (its stages are Live's own devices), so the next step for speed is the same as
for independence, native versions of Live's devices, checked the way plug-ins are. The gain is after an
edit, and with variants: only the stages behind an edit are rendered, and many states share one trip.

What the first native devices (EQ Eight, Utility) bought, measured: whatever reaches its goal without a device
of Live's needs no trip at all (the stem above: 2.5 s, not 33 s). The whole song is no faster yet, because its bus
and master chains hold Live's dynamics (Glue Compressor, Multiband Dynamics, Limiter, an oversampled Saturator):
the trip is made anyway, and inside a trip Live's own EQ costs about a second a track, which is what Live needs
to read a file of ours instead. A trip's floor was 18 s for one stage (1.3 s to build, 4 s to open, 12.5 s to
export) plus 10 to 13 s to bring the song back. So the song gets faster when the master chain is ours, not before.

What a shorter trip bought (27 December 2026). Two things in a trip were waiting, not work:

- **The export dialog.** The script that drives it waited a fixed time after each step, 7 s an export in all.
  At the quick pace (`pace="quick"` of `zpkt.ableton_live.render.export`) it asks the interface instead: is the dialog
  drawn, does the Go-to-folder field have the keys, has the Save panel arrived in the folder (its "Where" shows
  the folder's name), does the name field hold the name. One export of a one-stage patch set: 12.6 s before,
  6.2 to 6.9 s now (of the script's 5.3 s, 1.6 s is Live bringing up the Save panel, 1.3 s the folder sheet
  opening and closing, 1.5 s the render). 48 quick exports in a row, none gave up; one that is unsure gives up
  without saving and the export is tried again at the steady pace. The door, the checks and the labs use it.
- **Live asking whether to save the patch set.** Setting the render's range (the loop brace, then Edit > Select
  Loop) left the patch set with changes, so Live asked about them before it opened the next set: 3 to 5 s of
  prompt, each trip after the first. It need not be set by hand: a set just opened offers its export dialog
  the time selection its file stores. Not the loop brace, and not the end of its last clip: four copies of one
  patch set, each with another selection and loop written into its file, offered exactly the selection (also
  one that reaches a bar past the last clip, and one written backwards). So the builder writes the render's
  range into the patch set's file as its time selection, the door selects nothing, the patch set stays as it
  was written, and Live opens the next one without a word (that also saves the second the selecting took). It
  holds for a part of the song and for a range that ends after the song as well.
  The export script does not take this on trust: it reads the range the dialog offers and exports nothing if
  that is not the range asked for (1.2 s to say no); the next try selects by hand as before, and
  `export_stored_range_differs` goes to the rig's `bench.jsonl`. A range the dialog's fields cannot say (off the
  sixteenth grid, a bar not counted in quarters) is selected by hand from the start.
  (A first reading of this, the same day, was wrong: "nothing selected exports the whole arrangement". The
  songs' files happened to store the whole song as their selection, and the lab sets that should have shown
  otherwise had the wrong element edited. A render that ended a bar after the song's last clip came back a bar
  short, the length check stopped it, and that is how it was found.)

| The same trip, `--stay` | Before | Now |
|---|---|---|
| One stage (a return's fader on a lab copy of HW002) | 29.7 s (0.8 build, 13.3 open, 12.8 export) | **14.2 to 15.4 s** (0.8, 4.6 to 5.1, 6.0 to 7.0) |
| HW002, one fader changed (3 stages) | 27 to 35 s | **16.1 s** (0.9, 5.9, 9.3) |
| HW002, the whole song from an empty cache (9 stages) | trip 29 s (2.6, 7.5, 18.6) | trip 24.2 s (2.6, 8.9, 12.7) |
| HW003 drums, one fader changed (4 stages, 132 s of audio) | 40 to 43 s | **23.1 to 28.1 s** (2.1 to 3.5, 5.0 to 9.2, 13.7 to 14.3) |

HW002 from an empty cache is still exact after the change (Main and all stems, Premaster -132.9 dB). What is left
of a one-stage trip: 3 s for Live to load a set with files it has not seen, 1.5 s for the app to hear of it,
1.6 s for Live's Save panel, 1.3 s for its folder sheet, the render itself, and 2.5 s of our own reading and
writing on the external disk.

What a fast disk bought (`places.py`, 27 December 2026). Most of that rest was the disk. This rig's projects are
on a USB disk that reads and writes 80 MB a second; its internal disk does 400 and more. In a trip Live reads
every stage's input from the cache and writes a file a track (25 MB each for HW002, 46 MB for HW003), the renderer
reads the inputs of its own sums (2.5 s for eight of them, cold every time: files of that size do not stay in
memory between two runs) and Live loads the set faster when its files are quick to open. So a rig can name a
folder on a fast disk, `zpkt daw fast DIR [--gb N]`: each project's cache and the files of its trips then live
there (a folder a project), and the project's own folder keeps the project, its blobs, the renders somebody asked
for, Live's reference exports and the run records. A project's cache is moved there once, at its next render. All
of the fast folder can be made again, so it has one budget for all projects (10 GB if none is named; here 8) and
gives up the file not used for the longest, whichever project it is from. `zpkt daw fast` says what is set and
how full it is, `--off` goes back (and deletes the fast caches). The setting is the rig's
(`<data_dir>/daw/settings.json`), and the progress page shows it.

| One fader changed, `--stay` | Before today | Quick export | And the fast disk |
|---|---|---|---|
| A return's fader on a lab copy of HW002 (1 stage) | 29.7 s | 14.2 to 15.4 s | **8.5 s** (0.5 build, 2.9 open, 5.0 export) |
| HW002 (3 stages) | 27 to 35 s | 16.1 s | **8.9 to 10.8 s** (0.5, 2.2 to 4.0, 6.0 to 6.3) |
| HW003 drums (4 stages, 132 s of audio) | 40 to 43 s | 23.1 to 28.1 s | **8.8 s** (1.2, 1.2, 6.2) |

Live's own export of HW003 takes 28 s and somebody to move the fader first.

A command that only reads a project (`plan`, `list`, `status`, `fast`) took 0.38 s, nearly all of it loading
scipy's filters for the native devices; they now load when a device first runs, and such a command takes 0.07 s.
A render still loads them, to measure what it made for the audio log.

What drawn fades bought (HW002, nine tracks with them): Live is asked for 9 stages, not 18, and the trip of a cold
whole-song check went from 34 s (3.2 to build, 6.9 to open, 24.0 to export) to 29 s (2.6, 7.5, 18.6). Three buses
are now ours end to end, so their stems need no Live at all, fresh: a riser 0.6 s, the transitions bus 4.5 s, the
hats bus 7.1 s, where each was a trip of about 30 s.

### Plug-in chains: where their time goes (HW003 drums with its substitutes, no Live at all)

With its substitutes the whole song (132 s of audio) is 28 jobs, 5 of them plug-in chains with 12 plug-ins
between them, and none goes to Live. Measured on this Mac (12 cores), an empty cache each time, 3 runs each
(28 December 2026):

| | Whole song, cold | |
|---|---|---|
| Before | 21.0 to 21.7 s | kick 9.9 s, kick group 6.7 s, Kick bus 1.9 s, Premaster 1.3 s, HW003 kick 0.6 s; all else 0.6 s |
| A chain's plug-ins loaded together, a rack's pads and side-by-side chains in a thread each | 17.1 s | |
| And every chain's plug-ins opened when the render starts | **13.8 to 14.0 s** | kick 5.5 s, kick group 5.4 s, the other three 0.6 s together |

The sound is the same to the last bit: all 28 files of the cache, before and after.

- **The chains were already a process each, and it did not help here.** The five chains hang on each other in one
  line (kick, kick group, HW003 kick, Kick bus, Premaster), so no two were ever ready at the same time. A song with
  plug-ins on tracks that do not feed each other does run them side by side, as many as there are cores less two.
- **A third of the time was opening plug-ins**, not running them: 0.55 to 0.8 s each, 12 of them, most of it half
  a second of main run loop that a plug-in is given to take its state in (`host.SETTLE_S`). Now a chain's plug-ins
  are all loaded first and the run loop turns once for all of them (`host.open_chain`), and each chain's process
  starts when the render does and has its plug-ins open by the time the chain before it is done
  (`workers.Crew`). A render's log says for each chain how long opening took and which device ran longest.
- **A rack's pads and a substitute's side-by-side chains run at once**, a thread each (a plug-in's work holds no
  lock of Python's). The kick rack's two pads: 9.9 s to 7.9 s before the opening was moved out.
- **What is left is plug-ins running**, one after the other on the same sound: FlexVerb 4.2 s for the song (31
  times as fast as it plays), Dist COLDFIRE 1.0 to 3.1 s each of four. Not built: handing the sound from one
  plug-in to the next a piece at a time, so that the plug-ins of a chain run at once. Here it would save about
  2 s (the kick group's two COLDFIREs), and nothing where a device of Live's in our version stands between two
  plug-ins: those work on the whole sound at once.

### Only the changed bars (`ranges.py`)

After an edit `zpkt daw render` runs a plug-in chain again only over the stretch that changed, and sets that piece
into the sound the chain made before (Anthony, 28 December 2026: "start the render slightly early so that it's
warm"). `--exact` (or `--whole-chains`) runs every chain over the whole song as before; a check against Live, a lab
and a trip to Live always do. What was joined like this is in the cache under a name of its own, and an exact render
never takes it (see "Plug-ins kept open between edits").

How a piece is made:

- **What changed is measured, not worked out.** The chain's input now and its input last time are both in the
  cache; the stretch where they differ sample by sample is the change (for an instrument: the notes only one of
  the two has). A chain remembers its last four runs (`<cache>/<slot>.slot`) and starts from the nearest.
- **The run-in.** The piece starts before the change, on the real sound of those earlier bars, with the plug-ins
  told the beat and the sample they are at. Its output up to the change is thrown away.
- **The tail.** It runs on after the change until the new sound is the old sound again.
- **The join is on exact samples**, no crossfade: the piece replaces the old sound from 0.1 s before the change
  to its own end. A crossfade has nothing to do where the two already agree to -100 dB.
- **A piece has to prove itself.** In the last 0.1 s of the run-in the chain hears what it heard last time, so
  it must make the old sound again; in the last 0.1 s of the tail too. Both to -100 dB of full scale (Live's own
  line for silence), or the piece is not used: the run-in gets longer (the run-in that held when the chain was
  asked, four times that, the last pause before the change, the song's start), the tail doubles, and a piece that
  would be more than 0.4 of the song gives way to the whole run.
- **A chain is asked once whether it can start mid-song** (`ranges.steady`), on its own old sound: the second
  around its loudest moment is run again from 2 s before (then 8 s) and compared. If that fails, a stretch that
  follows a pause is run again from inside the pause. The answer is kept with the chain. A chain that fails both
  is only ever run from the song's start: that is the whole run stopped early, right for any plug-in, and worth
  it when the edit is in the first 0.4 of the song.

How much run-in, measured (an edit in the middle of the kick pattern, `kick: cut 20 24`; each chain alone against
its own whole run, over the changed stretch and four bars after it; dB below the whole run's level there):

| Run-in | 0 | 0.2 s | 0.4 s | 0.8 s | 1.6 s (a bar) | 3.1 s | 6.3 s |
|---|---|---|---|---|---|---|---|
| Premaster (EQ Eight, kHs Clipper, kHs Limiter) | -52 | -163 | -192 | -192 | -192 | -192 | -192 |
| Kick bus (EQ Eight, kHs 3-Band EQ, Clipper, Transient Shaper) | -32 | -39 | -51 | -84 | -217 | -207 | -201 |
| kick group (Dist COLDFIRE twice, four EQ Eights, two Compressors) | -48 | -50 | -59 | -73 | -91 | -85 | -106 |
| kick (a Drum Rack: COLDFIRE, Transient Shaper, SSL FlexVerb) | -21 | -32 | -25 | -21 | -21 | -21 | -28 |

One device at a time, started in the middle of sound with 2 s of run-in: Dist COLDFIRE, the five kHs plug-ins and
our Compressor and Utility make the same samples; an EQ Eight is -87 to -270 dB of full scale (-150 dB or better
with 6 s: a low filter rings on). So there is no one run-in for all: 2 s serves clippers, limiters and most EQs,
a chain of distortion and compression wants 6 s and more, and the default is 2 s, then 8 s, each tried against
the chain's own sound. **FlexVerb never agrees**, whatever the run-in, also when the piece starts in silence
(-20 to -23 dB): its motion began when it was reset, and a piece resets it somewhere else in the song. Where the
change follows silence (the same kicks copied to beat 160), the other three chains need no run-in at all (the
same samples, or -173 dB).

What it buys (the whole song, 5 chains behind the edit, cache warm, 3 runs each):

| Edit | Whole chains | Only the changed stretch | Against a render from nothing |
|---|---|---|---|
| `kick: cut 4 32` | 13.7 to 14.1 s | **6.4 to 6.5 s** | -170.5 dB; no sample further off than -143 dB of full scale |
| `kick: cut 20 24` | 13.8 to 14.4 s | **6.1 s** | -115.7 dB; -97.8 dB |
| `kick: cut 8 12` | | 7.6 s (one run) | -89.5 dB; -71.4 dB |
| `kick: cut 12 16` | | (a first edit) | -91.0 dB; -65.1 dB |
| `kick: copy 0 16 to 160` | 13.7 to 14.5 s | 13.2 to 14.1 s | -175.9 dB; -147.4 dB |
| the same, then `kick: cut 164 168` | | 11.6 s | -184.6 dB; -150.5 dB |
| `Kick bus.volume=-3dB` | | 1.7 s | the same samples |

The first edit after a cold render is slower by 4 s (10.5 to 10.8 s; 17.5 to 18.3 s for the copy), because each
chain is asked then whether it can start mid-song, and gets fresh plug-ins afterwards.

What is exact and what is not:

- **Exact**: a piece that starts at the song's start is the whole run up to its end. A chain that passed the
  question and whose joins hold on the same samples (Kick bus and Premaster here, most times) is the whole run.
- **To -100 dB at the joins, not further.** A tail is cut off where it is within -100 dB of the old sound, and what
  is left of the difference stays out. Mostly that is all (-113 to -185 dB over the song). It can grow behind the
  chain: the rack's reverb tail hovers around Live's silence line (`host.live_silence`), a difference of -135 dB
  moves a block across it, and the kick group's distortion and compression lift that by 30 dB. That is the
  -71.4 dB sample of `kick: cut 8 12` and the -65.1 dB one of `kick: cut 12 16` (-89.5 and -91.0 dB over the
  song; two of the seven edits measured). A render for keeps: `--exact`.
- **Not proved**: that a chain which passed on its loudest second forgets everywhere within its run-in (a
  compressor with a release of many seconds behind a much louder passage). A join in a pause proves nothing
  about what the plug-ins still hold, so where sound comes back within 4 s the tail goes on into it; after a
  longer pause the join is taken as it is.
- **Not gained**: a chain that cannot start mid-song with an edit past the first 0.4 of the song (the copy to
  beat 160: the rack with FlexVerb and the kick group run whole, 11 of the 13.7 s).
- **Plug-ins that follow the song clock** get the beat and the sample position of the piece's first frame (and
  of its nine blocks of silence before). A plug-in that answers late (look-ahead) is run that much past the
  piece's end on the song itself: with silence there, the last samples of a piece through COLDFIRE were -34 dB off.
- **Light jobs** (clips, sums, faders, Live's devices in our version) are still made over the whole song; they
  are about a second of the 6.4 s; 2 s more is the first chain opening its plug-ins.

### Plug-ins kept open between renders

What was measured and planned here first is built now: see "Plug-ins kept open between edits". Where a chain's
plug-ins are kept open, each one finds what changed in its own input, and `ranges.py` is left out. Every other
render uses `ranges.py` as above: a plain `zpkt daw render`, and the chains that cannot be kept.

## How fast a plug-in renders (`speed.py`)

`zpkt daw speed` times every hosted plug-in of every project, one at a time, each in its own process. Name a project
to time only its plug-ins, or a bundle with `--plugin PATH`. A line gives the render speed as a multiple of real
time: on a beat, and on the silence after it. A much lower number on silence means the plug-in's tail runs into
numbers so small that the processor slows down. The hosts round those to zero while a plug-in runs (`fpu.py`), as a
DAW's audio thread does, and the line says what the speed was without that. Opening and warming up are timed apart. On a Mac it also asks
`sample` which functions the time goes to (`hot` in `<data_dir>/daw/speed.json`). A hot function in a system
library, such as a lock or a sleep, is the host's to fix. One inside the plug-in is not.

It also times a song of a minute and edits of it, through a plug-in that is kept open (next section). It says how far
that sound is from the sound of a plug-in opened for each render. `repeat_db` is how far two such renders are from
each other: some plug-ins never sound the same twice.

The hosts also load plug-ins on Linux (`.so`, and `.vst3` bundles with a Linux build). Tests and timings use that;
songs are still rendered on the Mac.

## Plug-ins kept open between edits (`keep.py`, `kept.py`)

`zpkt daw keep` is a process that stays: the keeper. `zpkt daw render` starts it by itself, hands its work to it and
prints what it says. Every plug-in stays open there, up to 64 of them and as far as memory goes. A plug-in then
renders only the part of the song that an edit changed. The jobs, the cache and the files are the same as without it.
The keeper ends after 20 minutes without a render, or with `zpkt daw keep --stop`. It writes what it does to
`keep.log` in zpkt's data folder. After a pull the next render starts a new one, and the log of the one before is `keep-before.log`. `zpkt daw keep` in a terminal does
the same in sight, until ctrl-C.

A render goes on without it in three cases. It may go to Live (`--ableton-live`). It was asked to stay here
(`--on-its-own`, `--fresh`, `--exact`, or `ZPKT_DAW_KEEP=off` for every render). Or a keeper with other code runs in a
terminal. A chain with an Audio Unit, or with an envelope on a plug-in's own switch, is rendered by a process of its
own as before.

**`zpkt` is a program in Rust once you have built it** (`zpkt-daw/`): `make rust`, which needs
[cargo](https://rustup.rs). It then does `zpkt daw` itself: projects, edits, renders, the keeper, `say`, listening rounds
and shadow mode. Songs come out as Python makes them, within -130 dB, and one cache serves both. Without it `zpkt` is
Python, and does the same more slowly.

- **`zpkt-python` is the old command**, all in Python. One keeper at a time holds the plug-ins. So a render by the other
  command closes them and opens its own. The sound stays right, but the next edit takes longer.
- **Some commands still start Python**: `export-set`, `check`, `lab`, `queue`, `speed`, all that goes to Live, and each
  command that the program doesn't know. `ZPKT_PYTHON=off` makes those an error, so you see what is left.
- **The app stays in Python, and its renders are the program's.** So a plug-in is open once and not twice
  (`src/zpkt/app/daw_program.py`).
- **`uv sync` doesn't undo it.** It may put Python's command in the place of `zpkt`. That one starts the program, which
  is still there as `zpkt-rust` (`src/zpkt/start.py`). After a pull, `make rust` builds the new one.
- **`ZPKT_DAW_RUST=off` leaves `zpkt daw` to Python.** `zpkt daw render` still asks the keeper without a Python of its
  own then. That is how the program began.

`scripts/daw_monkey.py` makes random edits and compares the two. A stretched clip needs Rubber Band, which the build
fetches ([its licence](../../../README.md#more)).

An app without the program does this for its own renders (`daw_render`), without `zpkt daw keep`. It closes a plug-in that nothing has
asked for in 20 minutes.

How one plug-in works:

- **It is never run itself.** A copy of its whole process is (`fork`), made in milliseconds. So each render starts
  from the plug-in as it was opened, and nothing is opened twice.
- **It leaves marks.** Every 8 seconds of song a copy stops and waits. It holds the plug-in as it stands there, with
  its tails and envelopes. Slow plug-ins get twice as many marks, fast ones half as many.
- **Marks go by the memory that is there.** Each is a process of 2 to 25 MB. Half of what nobody uses is for them,
  and a sixteenth of the machine's memory is left alone. Where memory is short, every second mark goes.
- **There are 300 marks at most, of all plug-ins together**, and 204 on a machine with 16 GB. They take a tenth of its memory
  at most. A render may leave more for a moment. Then the plug-ins that nothing
  has asked for the longest let go of theirs. So 250 processes called `zpkt --seat` can be right, and 500 are not.
- **A plug-in that the song has no more is closed.** That is when nothing asked for it in the 10 minutes before the last render.
- **It holds the song twice.** Once as it goes in, once as it comes out. Room to play into is there only meanwhile.
- **An edit starts at the last mark before it.** It ends where the new sound has been the old one again for a second.
- **A change of everything is cut into one stretch a core.** The first render and a fader before the plug-in are
  such changes. Each stretch plays on into the next one until both are the same for a second.
- **Or both have been silent for four seconds.** A drum pad that is not hit any more never sounds the same again.
- **The same means below -100 dB**, and it waits up to two seconds more for -130 dB. Where two stretches do not
  meet, the earlier one plays on through the other's place and tries the next.
- **Stretches start in a pause of the music where there is one.** Some plug-ins, such as Dist COLDFIRE, only forget
  what they heard in a pause.
- **A rounding is not a change.** Input within -140 dB of the last one counts as the last one. Output within -120 dB
  of the old one keeps the old samples. Else the last bit of one plug-in would make every plug-in after it start over.
- **Before some distortions nothing is rounded.** Dist COLDFIRE can turn a change of the last bit into one of -50 dB.
  The first proof finds such a plug-in, and `plugins.json` keeps its name. In its chain and before it, only sound that
  matches to -200 dB is joined.
- **What it holds is made exact while nobody waits.** After a render made of stretches it hears the song once more in
  one piece. The next edit starts from there.
- **Its first render is checked.** The plug-in itself plays the first ten seconds of sound once more. If its copy
  sounds different, it is rendered in one piece from then on.
- **An instrument is not cut.** Which voice plays a note can hang on every note before it. After an edit it plays
  from the mark to the end of the song. Each time it looks whether it could have stopped sooner. After three times
  yes and never no, it does. What was learned is in `<data_dir>/daw/plugins.json`.

**A quick render is proved afterwards.** A join is only looked at where it is made. A plug-in can keep something to
itself there that comes out later in the song. A difference far below hearing can also grow: at Live's silence line
it turns a block on or off, and a distortion behind that starts from another state. On HW003 a quick render was 65 dB
off a whole one, with every join below -130 dB (28 December 2026). So three things hold:

- **It is kept apart.** What a quick render makes is in the cache as `<fingerprint>.near.npy`, and so is all that is
  made of it. Only quick renders take it: those of the keeper and the app, and a plain `zpkt daw render`, which joins
  stretches too (`ranges.py`) and says so. `--exact`, `--fresh`, a trip to Live and every check make it anew.
- **It is rendered again whole.** That starts a second after the answer, by new plug-ins, and makes way for the next
  render. The exact sound takes the place of the quick one, in the cache and in the file. The keeper says
  `proved` or `corrected`, and the run's record holds the numbers (`proven`).
- **The plug-in at fault is found.** Each one of a chain that was off plays its song in one piece. One that differs is
  never cut or joined again: it plays from an edit to the song's end. `plugins.json` keeps that (`"proofs": -1`).
- **Some plug-ins are not at fault and still off.** One Dist COLDFIRE in HW003 turns a change in its input's last bit
  into -50 dB of its output. No join before it can be exact enough. The keeper then says `no fault`, and goes on as before.

In the app `daw_render` is quick too, and `exact: true` waits for the whole render.

**The edited place comes first** (`first.py`). While `zpkt daw keep` runs, a render first says `first, beats 156 to 168
of Main` with a file of that place, and then makes the song. Nobody has to wait for bars they do not listen to.

- **The place** is where the project differs from the last one that was rendered. It starts one to two bars before the
  edit and ends a bar after it. An edit that is heard everywhere, like a fader, is listened to where the last one was.
  `--hear BEAT` names another place, and `--play` plays the file at once (on a Mac).
- **It sounds as it will in the song.** Each plug-in goes on from the last mark before the edit. Everything else is
  worked out over those bars alone. Only a plug-in that has not heard the song yet starts four seconds earlier instead,
  so a slow motion in it can stand elsewhere.
- **It leaves a mark where the edit began.** So the next thing that is tried there starts right there.
- **The song is there with it where it goes on as before.** After a cut, a note or a knob in one bar the place is played
  on, for up to 16 seconds of song. It ends once the track and every plug-in have been the same as before for two
  seconds. Then the finished song is the one of before with that stretch in it. The plug-ins hear the edit after the
  answer, and the song is proved like every quick one. If such a song is ever off, that project gets no more of them
  until the keeper starts again.
- **Else it is only for listening.** Nothing of it goes into the cache or into the finished render.
- **In the app** the chat shows a player with those bars as soon as `daw_edit` has kept an edit. For a project's first
  render since the app started, and for edits that are only tried, it comes while `daw_render` still runs. Each edit has
  a file of its own there, so an older player keeps its sound.

On the stand-in song (132 s, 4 cores) the place is made in 0.03 to 0.3 s, and the song in 0.3 to 2.5 s.
`scripts/time_edits.py --kept` takes both times. `scripts/plugin_takes.py` plays a track's plug-ins in each way that a
quick render does, and says which way sounds different.

**The plug-ins hear the song ahead of the first edit.** Once a render is proved and nobody waits, every chain that was
not open yet is opened and plays the song (`House.warm`). `zpkt daw keep` in a terminal does so with the last render,
so a day's first edit is like the next one. A render that is asked for meanwhile goes first.

**A plug-in's own knob** can be turned in two ways:

- **With an edit** (`Verb/Supermassive.param0@ 0:0.4`), on the plug-ins in `host.PARAMS`. The open plug-in is told the
  new value, and only the part of the song where the value changed is rendered. A knob that holds still all song
  changes all of it, so that is one stretch a core.
- **In Live.** The set then holds a new saved state, and only a plug-in that is opened with it is sure to sound like
  it. So it is opened, and plays the whole song once, a stretch a core. One of each such plug-in waits loaded, so half a
  second of settling is most of what opening costs. A plug-in with a motion that runs from the start (FlexVerb) has
  no marks yet with that state, so it plays the song in one piece.

**An instrument whose sound hangs on every note before** plays to the song's end after each edit. That is no fault of
the host: a whole render is another sound from there on too. `zpkt daw speed` says after which change of a note an
instrument sounds as before (`forgets`).

**Is it exact?** `zpkt daw keep --check`, while the keeper runs, has every open plug-in play its song once more in one
piece. A line says how far what it holds is from that. It also says how much the plug-in makes of a change of its
input's last bit. Some compressors turn that into -80 dB. Then the finished song differs by as much, with no join at
fault.

A plug-in that cannot be copied is rendered in one piece, and stays open all the same.

## Plug-in hosting

| Kind | Host | Notes |
|---|---|---|
| VST2 | `vst2.py`, our own (ctypes) | state from the set's chunk or parameter list; tempo and position answered |
| VST3 | `vst3.py`, our own (ctypes) | the processor; state from the set; notes, tempo and parameter changes given per block; the controller only to put a value on a parameter's scale |
| Audio Unit | pedalboard | no transport; none of our sets use one yet |

`host.py` runs a chain the way Live does. What we measured Live doing, and now do too:

- Clips and notes start on the next whole sample (`ceil`), never the nearest.
- An unfaded clip edge is not a hard cut: Live fades it over 4 ms with a smoothstep curve, evaluated every 32
  samples (measured at 44.1 and 48 kHz). The fade in starts on the clip's first sample. The fade out starts on the
  first sample at or after (the clip's exact end - 4 ms), so it can end a sample before the clip does.
- A fade drawn on a clip is the same curve, longer. Its length is stored in seconds (HW002's are 13.333 ms, not the
  5 ms a reading in beats would give) and it lasts the whole samples in that: 587 of 587.99. The fade in starts on
  the clip's first sample; the fade out starts on the first sample at or after (the clip's exact end - its
  length), and what is left of the clip after it is silent. Measured on 36 lab cases at 44.1 kHz and again at
  48 kHz, each exact to one step of a 32-bit float (-151 to -173 dB); 13 of them are a test
  (`tests/daw/data/live_fades.npz`).
- A drawn fade on either side of a seam keeps the two clips apart: no crossfade, the earlier clip is at nothing on
  the seam and the later one starts from nothing there (with its own fade, drawn or default).
- A fade out belongs to the clip's end, not the file's. A clip drawn to the end of its file often ends a hair after
  it (HW002's risers: 0.002 samples), so the file gives one sample less than the clip holds; Live fades it out all
  the same. Before this was known such a clip played to its file's end unfaded (a riser was -57 dB from Live's).
- Not ours, and left to Live (`plain` is false): a drawn fade a whole number of samples long (Live makes 4409
  samples of 0.1 s but 882 of 0.02 s, and the rule behind that is not found), a fade with its curve bent, fades
  longer than the clip (Live shortens them).
- Two clips that touch are crossfaded in the 4 ms before the seam: the earlier fades out, and the later one's file
  fades in from what it holds before the clip's first sample, with the same curve. A clip cut in two therefore
  plays through the cut untouched. Where the later clip's file begins inside those 4 ms, a straight ramp from
  nothing (at the fade's start) up to the file's first sample stands for what is missing. After the seam the
  later clip plays at full level. Clips with a gap between them, however small, fade on their own. Measured on
  a lab set of 31 seams (two exports of Live's): exact to -140 dB. Before, a seam was a 4 ms dip: the HW002
  song's ride and chord loops were only -34 to -46 dB from Live's.
- A clip's end between two samples plays the sample before it; the file is read that far.
- A clip whose default fade was dragged to nothing is another case again (Live plays 1 ms of the file past the
  clip's end, and puts the crossfade after the seam instead of before it), and so is a clip shorter than its two
  fades (8 ms): Live shortens the fades. Neither is ours; such clips are Live's (`plain` is false).
- A clip edge whose beat lands within a rounding error of a whole sample can be one sample later in Live than
  here (seen only with made-up beat values: a clip at beat 5.333 at 48 kHz, which is sample 95994 exactly, starts
  on 95995 in Live; a tolerance of a millionth of a sample is ours).
- The fader is a plain gain up to +6 dB; at its bottom (-70 dB, shown as -inf) it is silence. The balance is
  sine-shaped: 0 dB in the middle, +3 dB on one side and nothing on the other at either end. Both measured to
  -140 dB.
- A track hears another track's output after the fader as `AudioIn/Track.N/TrackOut` and before it as
  `.../PostFxOut`. A name Live does not know is not an error: the track is silent.
- An instrument or a MIDI effect on an audio track makes Live quit when it loads the set. The builder refuses to
  make such a set.
- A track names itself by its number inside its own devices (a drum rack's chains play into the rack's return
  chain as `AudioOut/Track.<id>/DeviceIn.0.R0,ChainIn`). A copy with a new number must carry those along, or the
  chains play past the return chain.
- Saving a set changes its file without changing its sound: Live gives presets and file references new numbers,
  counts takes, notes what was last selected, and a plug-in that zips its state (Kilohearts) zips it with the time
  of day. Fingerprints are made of a print without all that (`importer.stable`), and a track's print leaves its
  devices out. Before, every trip to Live (which saves the song first) emptied the cache for the next render.
- Live opens a set by name, and the rig looks a name up in every project's folder: patch sets are named after
  their folder (`lab_dawpatch_<tag>_a`), or Live opens another project's old one.
- Live analyses every audio file it has not seen (it writes an .asd beside it), about 2 s for two minutes of
  audio, and the export waits for it. Audio of ours that Live has to hear is written into the cache once, so its
  .asd is there the next time; a track's own clips are played by Live itself.
- An export runs plug-ins in offline mode, and they have already run in the open set, so their smoothed settings
  have arrived. We run each plug-in on 2.07 s of silence first (`host.WARM_S`). The exact length is not a thing
  to get right: Supermassive keeps a motion that runs from when it was loaded, and each load of Live's stands
  somewhere else in it. Two fresh takes of the VST3 on one track, whose motion there takes 2 s, lay 0.65 s apart
  in it: ours matches the one to -25 dB with 0.25 s or 2.25 s of silence, the other to -14 dB with 0.9 s or
  2.9 s. The level of a third-octave band moves by up to 1.5 dB with where the motion stands.
- A VST2 is given its state twice. Supermassive as a VST2 starts out from memory it never wrote: the first one a
  process loads and a later one, which finds there what the one before it left, differed for their first three
  seconds (-5.7 dB in the first second, the same after ten), and so the same render came out in two ways from
  one run to the next (of 12 renders made at once in used processes 5 came out one way and 7 the other; of 18
  in new processes, one). Checks of it failed now and then for that alone. Given its state a second time it starts the same way every time: 72 renders of
  three of them, 8 and 10 at once, all the same. Live's own fresh takes differ in those first seconds too.
- Between a plug-in's reset and the first sample of an export Live runs it on 4608 samples of silence, nine
  blocks of 512 (`host.lead_in`). Found on SSL FlexVerb, a reverb whose motion starts at the reset: Live exports
  the same samples every time, and ours were -19.6 dB from them. With 4096 samples of silence first -32.6 dB,
  with 4352 or 4864 -38.4 dB, with 4608 the same samples, on two tracks. The block size we run a plug-in with
  (64 to 2048) changes nothing in it or in Supermassive.
- Plug-in delay is compensated by what the plug-in reports at Live's device rate (48 kHz), not the export rate.
- Some plug-ins apply their state only on the main run loop: we turn it after setting state.
- Behind a plug-in Live plays nothing where the sound stays under -100 dB (`host.live_silence`). Live looks at
  the plug-in's own output (not its input, not the end of the chain) in blocks of 512 samples from where the render
  starts, in the plug-in's own time, before its delay is taken out. A block whose peak is under 0.00001 on both
  sides is quiet; a quiet block with two quiet blocks before it becomes silence, and what came before the start
  counts as quiet. One loud block and the plug-in is heard again at once. Live's own devices and a track without
  devices do none of this. Measured in a lab of 287 blocks at set levels through a VST3 and a VST2 plug-in
  (`tests/daw/data/live_silence.json`): the rule agrees with Live on every block and the files are then the same
  to the last bit. It was found on HW002's transitions bus (a downlifter at -68 dB into a transient shaper):
  493 of 6201 blocks silent in Live, the bus -84.6 dB from Live's without the rule and -140.1 dB with it.

## Live's own devices, in our version (`native.py`)

A device of Live's is taken over when its arithmetic has been measured in Live and repeats here to the last bit
that a 32-bit file holds. `lab.py` does the measuring (`zpkt daw lab PROJECT CASES`): a set with one track a case,
each a copy of a device from the project's own set with chosen settings, all playing one probe (an impulse a side,
noise, a step, a ramp); Live exports them in one trip of about 30 s. The impulses give a linear device's filters
exactly, the noise says whether the whole signal agrees, and the ramp draws a curve. EQ Eight, Utility and the
Saturator's dry case took three labs, 165 cases (`tests/daw/data/lab_devices.json`); Live's answers to the 161
that are taken over are kept as a test (`live_devices.npz`), and the renderer is within -110 dB of every one.

EQ Eight, as Live 12 does it:

- Every band is a biquad of the Audio EQ Cookbook (Bristow-Johnson), worked out in double precision at the rate
  of the export: 12 dB cuts, bell, notch and shelves, with the stored frequency, gain and Q.
- A shelf's Q is not the stored one: Q' = 1/sqrt(2) + log10(Q + 1 - 1/sqrt(2)). The default 0.71 stays 0.71.
- A 48 dB cut is four 12 dB sections at one frequency with the Qs of an eighth-order Butterworth filter, each
  times 1 + 0.606 * log10(Q * sqrt(2)).
- Adaptive Q multiplies a bell's Q by 1.12 ** (|gain in dB| - 6): a boost of 6 dB keeps its Q, a larger one is
  narrower. Shelves, cuts and notches are not touched.
- Scale multiplies every band's gain, before adaptive Q looks at it. A band with no gain does nothing.
- Left/right mode gives each side its own bands; mid/side filters (L+R)/2 and (L-R)/2.

Utility, in this order: the DC filter (a cookbook 12 dB cut at 5 Hz with a Q of 0.5); the phase switches; the
channel mode (left, right, swap); width, which scales the side
signal (L-R)/2 (mono: none; with the mid/side balance on, mid is min(1, 2 - b) and side min(1, b)); bass mono,
which high-passes the side with a third-order Butterworth filter; balance, by the mixer's sine law; gain; mute.
(On a step or a ramp the DC filter is within -90 dB of Live, not -110: Live's own rounding shows there.)

Compressor, in peak and RMS mode, listening to its own input (two labs of 24 settings on steady levels, jumps,
tones and noise to find the rules, then 22 cases on the lab's probe at 44.1 and 48 kHz: -115 dB or closer on every
one; Live's answers are kept as a test, `live_compressor.npz`):

- It works on the gain in dB, feed-forward. The level is the mean of the two sides: of their absolute values in
  peak mode, of their squares in RMS mode, there through one pole of 24 ms whose state is single precision.
- The curve gives the reduction: (1 - 1/ratio) times the dB over the threshold, with a quadratic knee that
  reaches `knee` dB to either side of the threshold.
- Attack and release are one pole each on that reduction (exp(-1/(time * rate))), attack while it grows.
- Lookahead (1 ms, 10 ms) reads the level that many samples ahead; the sound is not moved.
- Makeup adds 0.7 * (1 - 1/ratio) * the threshold's dB under 0. Output gain is in dB; dry/wet mixes linearly.
- The sidechain's filter in its high-pass mode is the cookbook's 12 dB cut on what the level is read from.
- A sidechain from another track ("keyed"): the level is read from that track's sound where the sidechain taps it
  (the render hands it in: `Render._key`, a dependency of the stage like its input), and nothing else changes.
  Checked on HW003's three sounding ones against Live's print of the whole song (RMS mode, ratios 1.3 to 4,
  attacks 1 to 10 ms): -127, -129 and -135 dB, identical. With the sidechain on and nothing routed to it, Live
  passes the sound through, and so do we.
- Left to Live, not measured: expand mode, the linear envelope, auto release, the filter's other modes, and a
  sidechain with a gain of its own or mixed with the input.

Saturator, only where it does nothing: with dry/wet at the bottom (0, or the 9e-13 a dragged knob stores) Live
passes the input on bit for bit, oversampling on or off. Three buses of each HW song hold one set so. The lab
also showed that the curves have no memory with oversampling off (soft sine is sin(pi/2 x), analog clip is the
input itself up to 0.3), but every Saturator of ours that is in use is oversampled, and that is not measured yet.

How close: a Utility that is only a gain (17 of the 20 in the two HW songs) and an EQ Eight that is only an output
gain are one multiplication in single precision, and come out bit for bit as Live's. An EQ band is within -140 dB
(Live's coefficients differ from the cookbook's in the eighth digit, and about half the samples differ in their
last bit). Utility's balance is within -110 dB: Live's is up to 3 millionths under the sine law.

Left to Live: EQ Eight with oversampling on (measured, and not exact) and Utility's legacy mode (not measured). A device with automation is the renderer's when it follows all of it (see Automation). The importer reads a device's settings into the
project (`native`) only when every one of them is a measured one; otherwise the device is a device of Live's as
before. A native device earns trust like a plug-in, by a check against Live on the rig, under what it is
("Eq8 (native)") whatever its track calls it.

## Sends and returns (`returns.py`)

Measured on lab copies of HW002 with eight sends up into its two returns (27 December 2026, Live 12.4, 44.1 kHz;
the copies are `lab_hw002_sends*.als`, each checked with `zpkt daw check --song`):

- **A send is a plain gain** (the number the set stores: 1 is 0 dB, the bottom is nothing) on the sender's sound
  **after its fader and balance**. A track that is switched off sends nothing. A return's stem summed this way is
  Live's to -139 dB.
- **A return set to "Pre"** takes the sender **before its fader and balance** (after its devices). A track that is
  switched off still sends nothing. Five senders fitted against Live's stem: the send's own number each, on both
  sides, -140 dB left. The importer did not read "Pre" before (a project's `pre` on the return).
- **A return that plays into a track, not into the main, is late there.** Live lines every track up for the main
  (delay compensation) and lines a return up as if it played straight into the main. Where its output is another
  track, as in the HW002 template (both returns play into the Premaster), its sound enters that track later than
  the track's other inputs, by all the delay Live counts between that track's input and the main: **68 samples**
  into the Premaster (its Limiter's look-ahead of 1.5 ms counts 65 samples, 3 ms 129, 6 ms 257; its oversampled
  Saturator 3), **582 samples** into any of the buses (514 more for the slowest bus). A device that is switched off
  counts as before. Without the delay the renderer's Premaster was -11 dB from Live's with sends up; with it, exact.
- **The renderer asks Live for that number, once a set.** It does not know what delay Live counts for each of its
  devices. `returns.measure` writes a copy of the set with every device switched off (each track is then a plain
  sum and the delays are still the set's), sends one track to each such return, has Live export the copy's tracks
  over 32 beats and reads the delay off the stems (the return's stem slid along what is left of the track it plays
  into: the best place must leave less than -60 dB, else there is no answer and the render says so). 20 s, on the
  first render that needs it; the answer is kept in the project (`late`, a rate each) for as long as the set's
  tracks and devices are the ones measured, and shown on the progress page.
- **In a patch set Live makes the delay itself**: a small track with Live's own track delay (in samples) between
  the return's sound and the stage that hears it, so the stage still gets its input from inside the set and one
  trip is enough. Where the return's sound is a file already, the renderer moves it (a `late` job).

| Lab copy of HW002 | What is in it | Against Live |
|---|---|---|
| `lab_hw002_sends_lin` | eight sends up; devices on the returns, the Premaster and the main off | Main -142.6 dB, all 28 files exact (-11.4 dB before) |
| `lab_hw002_sends_dry` | the same with the Premaster's Saturator and Limiter and the main's devices on | Main -119.3 dB, all 28 exact, one trip (-11.0 dB before) |
| `lab_hw002_sends_pre` | return B set to Pre, senders off centre, one sender switched off | B-Echo -140.2 dB (-4.7 dB before), A-Space -139.2 dB |
| `lab_hw002_sends` | Live's Reverb and Echo on the returns | B-Echo (Echo) -139.1 dB; A-Space (Reverb) -22.5 dB, Main -45.2 dB: see Known gaps |

## Trust: what is checked, and what the verdicts mean

`validate.plugins` runs each hosted plug-in and each native device three times in Live (`--takes`) and once
here, all fed the signal that really reaches it in the song, and compares them. Each take is another load of
Live's, and every second one is that load's second export: the plug-in has then run through the range once
already, as when a person exports an open set again. Where nothing reaches it in the
range checked, it hears another signal of the song instead (and an instrument before it is left out: Live quits
on a set with an instrument behind audio). `validate.tracks` compares a whole track.
`validate.song` is the check of the whole: Live exports Main and every track from the set itself, and each is
compared with what the renderer made for it. A stem that differs names the track to look at. A render or a check
imports the set again first when its file has changed since the import.
`validate.warm` (`check --warm`) is the check of what an edit leaves: Live makes every one of its stages once
more, in one trip, each hearing all of its inputs from the cache's files, and each is held against Live's own
stem of its track (the files the last whole-song check of that range kept, which say what they are of). From an
empty cache most stages hear their inputs from other tracks of the same patch set, so a whole-song check does not
show how a stage takes a file; after an edit elsewhere in the song that is how every stage behind it runs.

| Verdict | Meaning |
|---|---|
| exact | residual below -90 dB: the same audio |
| inaudible | residual below -60 dB |
| same sound | Live does not repeat itself either, and ours is as close to Live's takes as they are to each other |
| close, differs | not ours yet |

"As close as Live is to itself" (Anthony, 27 December 2026) is the rule for a plug-in Live does not repeat.
`validate.among` puts our render among Live's takes: ours is its middle distance to them, Live's is the two takes
furthest apart, each in the level of every third-octave band and in how alike the loudness curves are (10 ms
steps). Three takes cannot say exactly how far Live strays from itself, so ours may be up to twice as far: at
least 0.5 dB in a band and 0.02 in the curves' likeness (`validate.judge`). Before a plug-in with a motion of
its own is called different, Live is asked for five takes (ten pairs): three happen to stand close together in
the motion often enough (a reverb of HW003 was 0.83 dB from them in a band where 0.82 was allowed). A plug-in
Live repeats to the sample is judged by the samples alone. Why a second export is among the takes: the first run with four fresh loads had
Live's takes of Supermassive (VST2) -10 to -21 dB from each other, since every set had been open equally long,
and ours -3 to -7 dB from them, which read as a difference of ours. Live's second export of the same open set is
-2 to -7 dB from its first. Serum 2 is further still: its second export shares nothing with its first (+3 dB,
1.6 dB in a band), where four fresh loads were the same to the sample.

`trust.py` keeps the verdicts per plug-in for the whole rig (`<data_dir>/daw/trust.json`). A plug-in is hosted by
us only while every check of it passed; otherwise its stage goes to Live, which is always right. A person can
decide the other way: `zpkt daw trust "Serum 2 (vst3)" --ours`.

Every render's files and every check's numbers go into the audio log (`logbook.py`).

## What Live still does (the list to shrink)

- Live's own devices other than EQ Eight and Utility: in our songs Compressor, Saturator, Auto Filter, Glue
  Compressor, Limiter, Multiband Dynamics, the instruments and racks. The buses and the master chain of both HW
  songs hold a Saturator, a Glue Compressor or a Limiter, so every render that changes anything still makes one
  trip. Those three are the ones to take over next.
- Warped clips, clips with pitch, clips whose fades are not measured (above), Live's instruments, frozen tracks.
- Tracks with automation the renderer does not follow (see Automation: the lists of what is not followed): the plan
  names them (`whole`).
- No plug-in of the two HW songs is left to Live since 27 December 2026 (`zpkt daw trust`; the full checks of
  HW003 over bars 1 to 8 and 1 to 16 and of HW002 over bars 9 to 24: 167 exact, 2 inaudible, 24 same sound, none
  failing). Exact: COLDFIRE, LFOTool, kHs Transient Shaper, SSL FlexVerb (since the lead-in). Inaudible:
  Decapitator (-73 dB). As close as Live is to itself: Supermassive as VST2 and as VST3, Serum 2.
- Serum 2, the weak one of those: on a track of four-note chords (HW003, MonoSaw 9) Live's fresh loads give the
  same samples every time, and ours is -2.6 dB from them, 0.7 dB in a band. It passes because Live's second
  export of the open set is further from its first (+3 dB, 2.1 dB in a band). Not found: what Live does that we
  do not. The order of a chord's notes matters (lowest first is closest of all 24 orders, highest first +1.9 dB);
  a sample earlier or later, the note-offs' order and the silence before the render do not. On a track of single
  notes (MonoSaw 5) ours is the same to the sample. Open, and Anthony's to decide by ear (27 December 2026):
  whether that passes. Until he has listened, Serum 2 stays ours.

## Songs checked against Live (`zpkt daw check PROJECT --song`)

| Song | What is in it | Main against Live's own export |
|---|---|---|
| HW003 drums (56 tracks, 132 s) | plain audio clips, drum rack, 7 Live stages (13 at first), sidechains, groups | -80.6 to -89.5 dB; every stem exact but one bus (-76 to -85 dB; Live does not repeat it either) |
| HW002 pp v1203 (35 tracks, 72 s) | loops laid end to end (239 seams), clips with drawn fades, 9 Live stages (18 before the fades were ours), groups, two returns | **exact** (-132 dB), and all 25 stems exact |
| Mossy r1 s01 a (4 tracks, 124 s) | MIDI only, a 909 drum rack, two Serum 2, automated faders | as close as Live is to itself (Live's two takes of the drums differ by -14.4 dB, ours from Live's by -14.2 dB; Main by -15.7 dB) |

The numbers are with EQ Eight, Utility and the all-dry Saturator in the renderer's own version (27 December 2026).
With the kick's EQ ours in front of Live's compressor, HW002's Main was -91.9 dB, not -134 dB: our EQ is within
-136 dB of Live's, and the bus compressor, the multiband dynamics and the limiter behind it make -89 dB of that.
A native device right before a stage of Live's on its own track therefore goes to Live with that stage.

When something differs, the check has Live export the same again: an instrument with something random in it
differs from itself, and then the verdict is "same sound (Live does not repeat itself)" if the level in every band
is as close as Live's own two takes are.

## Known gaps

What rings on after a bus's input has stopped: Live cuts it off in the middle of a block, 33 samples after the
last clip feeding HW002's transitions bus ends and 1090 samples after a crash file's sound ends inside its clip on
the perc bus. Ours rings out until the silence rule above takes it. What is cut is under -150 dB (0.00000003 and
less), so nothing was built for it. The silence rule itself is measured for VST3 and VST2 effects at 44.1 kHz with
Live's blocks of 512 samples; an Audio Unit and an instrument are left as they come.

A stage of Live's that hears a file where Live's own song had nothing playing (found and fixed 27 December
2026, `livepatch.STANDIN_GAPS`). After an edit, a stage that is rendered again hears its unchanged inputs from the
cache, as a clip of that file in the patch set. Where the song's own track had no clip yet, the file is digital
silence, and to Live's devices a clip of silence is not nothing: while nothing plays into a stage its devices
rest, and while a clip plays they run, on zeros as on anything else. Multiband Dynamics lifts what lies under its
lower threshold, so after 12 seconds of zeros it stood at its highest gain, and the first kick after them came out
up to half again as loud in its first samples. That was HW002's kick bus (EQ Eight, Multiband Dynamics, Saturator,
Glue Compressor, a plug-in) over bars 9 to 24, the kick entering at beat 64: -67.2 dB from Live's own, all of it in
the 0.6 s after that first kick, and exact from an empty cache, the stage then hearing Live's track. Now the patch
set plays a file only where it holds sound (in blocks of 512 samples from the start of the range), and a stretch
starts on the sample where the song's own clip starts (`Render.playing`), because Live wakes a stage's devices on
that sample. Measured on that bus, one trip each: the clip from the start of its block (304 samples of zeros
before the kick) -78.5 dB; from the file's first sample of sound, which is one sample after the clip's start,
-126.1 dB; from the clip's start, the same to the sample. `zpkt daw check PROJECT --warm` is the check that
shows this (it has every stage of Live's hear files): HW002 over bars 9 to 24, all 9 stages exact.

Left open, inaudible (27 December 2026): HW003's kick bus over the whole song is -85.3 dB from Live's own from an
empty cache (was -76.0 dB before the stand-in clips) and -73.3 dB in the warm check; the kick group -115.1 and
-87.1 dB; Main -89.4 dB both ways. It sits in two places: where the kick group rings on after its last clip (from
2.2 s after the clip's end, where the kick's own instrument stops), and over the second kick section (beats 273
to 305: -61 dB in its first beat, about -81 dB after). The chain has a VST2 plug-in in it, which Live runs in
whole blocks, so its devices may wake on a block's edge there and not on the clip's sample. Not looked into
further: nobody can hear it.

The end of the range (fixed 27 December 2026, `render.TAIL_BEATS`): a device of Live's that looks ahead (an
oversampled Saturator, a Limiter) hears what comes after the range when Live exports the song. In a patch set it
hears that too when its input is a track of Live's in the same set, but a file of ours or one from the cache
stopped at the end of the range, and the last three samples of HW002's premaster came out up to 0.05 lower (a
whole-song check from a warm cache said -80 dB for that reason; from an empty cache -134 dB). Every job now renders
a beat past the range that was asked for, Live's stages included (the patch set's selection reaches a beat past
it, which Live exports also after the last clip), and what is written out or compared is cut to the range. HW002,
a hat's fader changed and then the song as it is checked from that warm cache: Main -131.8 dB, Premaster -132.3 dB,
all 26 exact. A lab's probe carries no tail.

A device of Live's that moves by itself, on a return: Live's Reverb with Chorus or Spin on comes out of a patch
set as the same reverb with other samples (HW002's return A with sends up: -22.5 dB from Live's own, every band
within 0.04 dB, the envelope 0.9998; Main -45 dB, "close"). Live repeats its Reverb exactly, also after loading the
set again, and with Chorus and Spin off the patch set's is exact (-134 dB). The cause is where the sound sits on
the Reverb's own clock. In its own set Live holds a return's input back in front of the return's devices, by its
whole delay for that return less one block of 512 samples: 582 samples in all in the HW002 copy, so 70; 579 with
the buses' Saturators not oversampled, so 67. With the return's input held back by that many samples in front of
the Reverb and its output taken that much earlier, the patch set's Reverb is Live's to -134 dB in both sets (one
sample off either way: -52 dB; held back by the 68 the return is late: -48 dB). Not built: the renderer would have
to ask Live for the whole delay as it asks for the return's lateness (the same copy, with the return played into
a track that nothing else plays into), and a patch set would need the return's stage shifted both ways. Live's
Echo on the other return is exact as it is.

A return that plays into a track is measured at 44.1 kHz and with returns whose own devices have no delay. A render
that starts inside the song misses the first samples of such a return (68 in HW002), which come from before its
range. A set with no audio track (instruments only) cannot be asked: the copy's devices are off, so nothing
sounds; the render then says that the return plays at once.

Automation of a fader, a track delay and a frozen track are Live's: such a track goes to Live as one stem with its
own mixer (`Render._whole`). An edit of its fader or balance is made on that stem afterwards, as the difference to
what the set has (`Render._refaded`); an edit of an automated one is not heard, and the render says so. Automation
of a device keeps the device with Live. Not done: a track that takes its
input from another track's output (flagged at import), tempo automation, a return that sends to another return. At 48 kHz the device lab (165 cases: EQ Eight
worst -105.6 dB, Utility worst -95.5 dB, both in the DC and 30 Hz corners) and the fade lab (36 cases, exact) are
measured; a whole song is not, and other rates are not measured at all.

## Modules

| Module | What |
|---|---|
| `model` | the project folder, blobs, fingerprints |
| `importer` | `.als` to project |
| `plan` | stages, coverage |
| `render` | jobs, cache, parallel run, mixing |
| `tidy` | what a project's folder may keep: the cache's budget, old trip folders, old references |
| `versions` | a song's versions: its settings, packed, and no sound |
| `renders` | which old renders stay, which can go, and where an export goes |
| `places` | where a project's cache and trip files live: its own folder, or the rig's fast disk |
| `edits` | edits to a project and the variants of a render |
| `say`, `say_daw`, `words` | an edit in plain words, read by a small model and by plain code |
| `say_several` | one message with several edits in it, read by a model and held against its words |
| `adapters` | the post hoc model adapters: rules that put right what the small model gets wrong again and again |
| `chat`, `chat_cli` | a message in plain words is made and heard, old and new; the conversation on the command line |
| `chat_words`, `chat_checks` | what its model reads and writes; where an edit doesn't fit the message |
| `chat_hears` | questions about the sound, answered by measuring and with no model |
| `chat_kinds` | more kinds of edits in the chat, each in a module of its own, and which of them a message needs |
| `chat_arrange` | a part of the song over many bars at once, or on another track |
| `chat_punch` | a track compressed, driven or clipped, and a round of ways to give a kick more power |
| `chat_solo` | tracks alone, to listen to |
| `chat_order` | "the third", counted in the list that was given |
| `chat_sees` | what the model sees beside the track list, and what it can look up |
| `chat_heard` | which tracks are heard or muted, with their bars |
| `chat_play` | a message that only wants to hear some bars |
| `chat_ears` | which tracks are heard in which bars, and why one is not |
| `offline` | which messages a small model on this machine takes when there is no internet, and that model's server |
| `openrouter` | the only way out to the models: what a request holds, and who is asked when a host fails |
| `shadow` | shadow mode: the edit model's own edits as options beside an agent's |
| `asked` | the person's message that an agent is at work on, from the agent's own transcript |
| `planlog` | the log of plans: a message, its steps, its edits and what became of them |
| `plans`, `plans_tryout` | the page where a person judges a plan of steps, and the invented messages on it |
| `songs_at` | which song was worked on at a time, from what the machine wrote down by itself |
| `locked` | the songs that are for testing alone, and the rule that keeps everything from learning from them |
| `sheet` | a blind sheet: plans side by side, and a person taps the good ones |
| `examples` | orders from the logs that a person approves as training data, the most useful first |
| `orders` | a message taken apart into every edit that it asks for, each complete in itself |
| `from_live` | what an agent did in Live, read as edits of zpkt daw |
| `by_agent` | the edits that an agent can make and the small edit model cannot, and who can make which |
| `parts` | new tracks and new devices of a project, each with the XML Live loads it from |
| `liveset` | the project written back into a Live set (a new file), and read back without Live |
| `host`, `vst2`, `vst3` | plug-in hosting |
| `lacks` | what a song still lacks for a render without Live, and which of its sound Live made earlier |
| `workers` | a render's worker processes: each opens its chain's plug-ins before the chain's input is there |
| `ranges` | after an edit, a plug-in chain runs only the changed stretch, with a run-in and a tail, proved against its old sound |
| `dsp` | the way to the sound code in Rust (`zpkt-daw/crates/zpkt-dsp`): the same samples as `native` and `drumrack` |
| `keep`, `kept` | the process that keeps plug-ins open between renders; one plug-in that renders only what changed |
| `speed`, `fpu` | how fast plug-ins render; rounding the smallest numbers to zero while they do |
| `native` | Live's EQ Eight and Utility, and a Saturator that is all dry, as measured |
| `lab` | asking Live how a device sounds: a set with a track a case, and the renderer's version against it |
| `returns` | how late Live plays a return that plays into a track: asking Live, keeping the answer |
| `livepatch` | patch sets and the door to Live |
| `validate`, `trust` | our sound against Live's; which plug-ins and devices are ours |
| `runs`, `logbook`, `cli` | run records, the audio log, `zpkt daw` |
