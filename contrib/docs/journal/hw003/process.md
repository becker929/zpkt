# HW003: from scattered projects to a collage short list (2-3 December 2026)

What we actually did to start HW003, in order, so the next track can reuse the steps.
HW002 is the template for the mix and the set. This is the template for the start.
Written by Claude Code from the HW003 diary.

**Status (4 December 2026):** steps 1-10 done. The collage editor (step 9) places, moves and slices clips
and puts effects on lanes. The collage itself comes next.

The diary is `~/hw003/data/diary.jsonl` on the Mac mini: one line per event, never rewritten.
The apps write to it as things happen, including undos and what was played.
It stays private. This page is the public summary.

## The steps

| | Step | Who | Time | Result |
|---|---|---|---|---|
| 1 | Inventory every project | agent | about 40 min | Maturity estimate per project; HW002 turned into `HW_short_template.als` |
| 2 | Choose the track and its sources | Anthony | one message | HW003; every sound from the other open projects, plus a cappellas and downloads from the last 30 days not used in HW002 |
| 3 | Gather every sound into lanes | agent | about 1 h | `HW003_lanes.als` on the template: the track in its own group, one group per source, 132 tracks |
| 4 | Make the sounds quick to hear | agent | about 45 min | 13.5 h of raw audio becomes 421 items, 2 h 28 min, in 12 sound types |
| 5 | Triage: keep, maybe or drop | Anthony | 23 min, plus 6 min mopping up | 63 keeps, 17 maybes |
| 6 | Set the budget | both | short | Maybes dropped; HW002's density sets the size of the bed |
| 7 | Roles and targets | both | short | Collage roles with target ranges; drums wait |
| 8 | Halving | Anthony | 4 min, then 1 min | 9 choices: 43 collage sounds become 13, 4.8 min |

Steps 1-4 ran in one evening. Steps 5-8 took Anthony about 35 minutes of choosing in all.

### 1. Inventory

List every current and experimental project, with a maturity estimate for each
(`hands library inventory`, the [records](../inventory/records.toml), and opening Live sets through `zpkt.live`).
Find the a cappellas. Make the last finished track into a template: its final set,
with the signal chains that rendered its stems.

**Lesson:** the inventory missed a mature track because it was a Logic project.
Check projects outside Live too. A mature one gets transferred to Live from stems, not rebuilt.

### 2. Choose

The producer names the track and the sources. The agent does not choose what is next.

### 3. Gather into lanes

`build_hw003.py` writes the set offline on the template:
the template's tracks first, then the track's own tracks in one group, then one group per source.
Live sets are copied whole, with session clips moved into the arrangement; everything else
(Logic, REAPER, loose audio) is one unwarped clip per file. `place_audio.py` places those clips through Live.
Sounds already in HW002 are left out by fingerprint (`hw002_index.py`).

**Lessons:**
- Clips copied between sets point at the source set's grooves by id. Copy the grooves too,
  or Live reports a corrupted GroovePool.
- `zpkt.live` refuses to export from a set it doesn't know. Run with `ZPKT_SET_PREFIXES=HW003`.

### 4. Make the sounds quick to hear

- `render_lanes.py`: each instrument lane is soloed and exported from Live, over the span its clips cover.
- `items.py`: silence cut, long files split into 30 s parts, repeated loops collapsed,
  DCLAP embeddings and a few features (brightness, attacks per second, tonal share, low-end share), mp3 previews.
- `cluster.py`: ward clustering into 18 groups, named by listening into 12 types.
  Types let a whole kind of sound be finished early.

This cut listening time from about 13.5 h to under 2.5 h.

### 5. Triage

One card per sound in the triage app: keep, maybe, drop, with buttons to drop the rest of a file or a type,
and undo. It works on a phone.

### 6. Set the budget

Measure how many sounds play at once in the last finished track
(`density.py`: HW002's Short has 19 lanes, a median of 9 playing at once, at most 13, about 9 of them not drums).
That gives the size of the new bed, about 8-10 lanes. Drop the maybes.
After triage there were still 63 keeps, 19.5 min, for a Short of about a minute.

### 7. Roles and targets

Sort the keeps into roles from the zpkt ladder, collage first:
synths, bass warbles, fills and effects, atmosphere, voices.
Drums wait for step II, even when the track has its own.
Give each role a target range with a little wiggle room:

| Role | Keeps | Target | Chosen |
|---|---|---|---|
| Synths | 16 | 2-3 | 3 |
| Bass warbles | 4 | 1-2 | 2 |
| Fills and effects | 11 | 3-5 | 5 |
| Atmosphere | 1 | 1-2 | 1 |
| Voices | 11 | 1-2 | 2 |
| Drums (step II) | 19 | 3-5 | later |

### 8. Halving

Anthony's method. For each role, show two groups and he gives one up, until the role is in range.
The groups are the two ends of the remaining sounds along a principal component of their embeddings,
so each is one kind of sound. Each group is labelled by the feature that differs most
("darker" against "brighter"). Near the target the groups shrink and the middle stays,
so one choice never undershoots. A group plays 6 s of each sound in turn. "Split another way" uses the next axis.

**Why not let a model pick:** a classifier trained on the triage choices, tested on sources it had not seen,
did no better than chance (AUC 0.38-0.63). Agents shrink the choices. The producer picks.

### 9. The collage editor

The collage is made in Live from the phone: the Song tab's Collage mode in the zpkt app
(zpkt PRs 253, 255, 256 and 257; `src/zpkt/app/README.md`, "Collage"). The page makes no sound. Every edit changes Live,
and Listen streams what Live plays.

- **The set:** the template plus a group "Collage" with a few empty lanes per role
  (`~/hw003/scripts/build_collage.py`). Its name starts with `song_`, the prefix the app takes as its own.
- **The tray:** the sounds halving kept, as WAV files in `<sets_dir>/collage/<set>/tray.json`.
  Sounds rendered from Live lanes are cut on bar lines, so they land on the grid.
- **Editing:** tap a sound, then a lane, to place it. Drag or nudge a clip by bar, beat or smooth.
  Move it to another lane. Delete. Undo in History. Loop the bars in view.
- **The clip's sheet:** start, end, fade in, fade out and volume, by dragging or by step keys.
  Split, copy, reverse. A slice is a new file the app cuts; Live plays it whole. Volume is Live's clip gain.
- **Warp and metronome:** for sounds with a tempo of their own (loops, lyrics). Auto finds the sound's tempo;
  dragging the clip's end stretches it over the beat grid; halve and double fix an estimate an octave off.
  It is Live's own warping. The metronome is Live's, heard through the stream.
- **Moves:** the lanes, the tray and the sheet together were too much for short bursts on a phone. Moves is the
  same collage made one move at a time, in the spirit of halving: start with one sound, then add before, after
  or on top, repeat, stretch, or let the page deal two moves and keep one. It uses the editor's own commands.
- **Effects:** seven moves per lane, each one stock Live device with one amount and at most one character:
  reverb, delay, filter, EQ, pump, drive, transients. A clip that needs its own effect moves to a lane of its own.
  The set has spare lanes for that.

**Lessons from the real Live:**
- Live cuts or splits a clip silently when another lands on it. The editor refuses overlaps.
- Live hands out a new object on every read of a track's clips, so clips are matched by position.
- An unwarped clip plays `loop_start` to `loop_end` of its file, in seconds. Never switch warping on:
  Live re-warps with a tempo it guesses.
- Live's API has no clip fades and no automation for arrangement clips. So fades are cut into files,
  and effects sit on lanes.
- Live pulls the end of a short file in to whole beats of a tempo it guesses. Put the end back after making a clip.
- Probe a device's parameter names before writing a table of them. Most guesses were wrong
  (Echo's wet is `Dry Wet`; the tremolo device is "Auto Pan-Tremolo").
- Never switch warping on for a clip from code. Live may ask a question at its screen and stop until a person
  answers. Make the clip anew instead: a new clip comes warped.
- Live's "automatic" warp of a new clip is no tempo detection: it rounds the file to 4, 8, 32 or 64 beats.
  Use a real estimate, and expect a voice to have no clear pulse.
- Save the set before probing Live when the producer is working in it.
- Live crashed once, seconds after a probe that trimmed a clip and made a track inside a group.
  The editor never makes tracks: the set is built with spare lanes.
- Each call into Live takes about 1.5 s. Read as little as possible.
- In landscape the app's Hear column leaves the lanes too thin. Use portrait.

### 10. A project of its own, and versions

On 4 December the work got a model with three levels (zpkt PRs 261 and 262; `src/zpkt/app/README.md`, "Projects").

- **Project, step, version.** A project is one record. A step is one of the workflow's seven, with one working set.
  A version is one attempt inside a step.
- **Live sees an ordinary project folder.** HW003 has its own, with its sets at the top, the samples they use, and
  our files beside Live's: `project.toml` (the set of each step) and `steps/<step>/` (the tray, the clips, the
  versions). Before, every set of every track shared one folder, and a track's files were in three places.
- **Versions in Moves:** a row of slots, `0 1 2 +`. Zero is the empty piece and never changes. `+` copies the piece.
  A tap goes to a slot, and Live's clips follow. There is no save and no load.
- **The next step** starts from the set as it stands: a copy beside it, named in `project.toml`. The earlier step's
  set stays as it was.
- **On the phone:** the Songs sheet shows each project as a row of seven keys, I to VII.

**Lessons:**
- Build the new folder from copies, re-point the set's sample paths in the file, open it in Live, and run the sound
  checks there before setting the old files aside. Nothing was deleted.
- A set keeps its name when it moves, so everything that knows it by name still finds it.
- A check that runs on the real set must put back what it found: versions that were there, and the open one.

## Do differently next time

- **Listen to the starting track first.** HW003 as it was saved got its first render after halving
  (a loop on the halving page, with its silent bars cut). It belongs right after step 3.
- **Start the diary at step 1.** Here it began after step 8 and was rebuilt from logs and the chat.
  The halving undos and re-splits from before then are lost.
- **The roles came from file names.** A listen per role before halving would catch a sound in the wrong role.

## Code

On the Mac mini in `~/hw003` (local git, not on GitHub): `scripts/` for steps 3-6, `triage_server.py`
and `app/` for steps 5 and 8, `halve.py`, `diary.py`. Progress page on the tailnet at :8916.
