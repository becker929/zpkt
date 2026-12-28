# Played-live clips onto the grid: spike (2026-12-05)

Several clips in a song's tray were played live, not quantized, and bounced to audio. This spike asks two things:

1. Which tools can put such a clip on the song's grid (and in tune) without changing what it is?
2. Can the humming design's measurements (`../transcriber/INVENTORY.md`) tell, whatever tool did the work, whether
   that happened?

Every tool carries out the same **plan**: a time map of (source seconds, target beat) pairs. Every result is judged
by the same **facts**. A tool is never trusted because of what it is.

```
python -m timeline.spike OUT CLIP.wav ...        # offline variants + report.json + markers.json
python -m timeline.live_spike OUT CLIP.wav ...   # the same plan as Live warp markers (Live open on a lab_ set)
```

Run from `contrib/humming` with zpkt's `.venv`.

## Files

| File | What it does |
|---|---|
| `features.py` | Measures a clip. Note starts by spectral flux, backtracked, 5.8 ms frames, plus voicing starts as the second source. Also the grid fit, pYIN f0 (2-cent steps), tuning, notes, key (Krumhansl), the tracked tempo, a timbre fingerprint (MFCC over frames within 40 dB of the loudest) and CQT chroma. |
| `transforms.py` | Makes a plan: `beat_map` maps the take's tracked beats to whole beats; `grid_map` reads each note start off the beat map and rounds it to a sixteenth. Carries it out: `segment_warp` (Rubber Band per segment, exact lengths, 5 ms crossfades), `offline_warp` (Rubber Band with a per-block factor curve), `live_markers`, `varispeed` (the control). `pitch_curve` snaps each note to its semitone. |
| `validate.py` | `judge(before, after, ...)` returns numbers and a pass flag per check (limits below). |
| `spike.py`, `live_spike.py` | The two runs. |

## Checks and limits

| Check | Passes when | Why this limit |
|---|---|---|
| landed | ≥ 90 % of the plan's anchors have a note start within 60 ms of where the plan put them, mean ≤ 12 ms | The onset detector's own spread on real material is about 8–10 ms. |
| beats | The beat tracker's beats ≤ 15 ms off the grid, and its tempo within 2 % of the song's (or half or double) | — |
| notes_kept | CQT chroma cosine ≥ 0.985 (rolled by the pitch fix, if there was one) | The varispeed control scores 0.71–0.97. |
| key_kept | The same Krumhansl key, or the key was weak to begin with (r < 0.7) | — |
| in_tune | Only when the pitch was fixed: notes ≤ 8 cents off their semitone and tuning within ±10 cents | — |
| timbre_kept | MFCC distance ≤ 12 | Rubber Band with formants kept scores 1–5; varispeed scores 10–87. |

## Results

Five tray clips from HW003, judged against 153 BPM. Before warping, every one of them is 22–23 ms off the sixteenth
grid on average; random starts would be about 24 ms off. Their own tempi are 80–136 BPM.

In the table:

- **Landed** is mean ms / share of anchors found.
- **Start grid** is all starts against the grid, in ms.
- **Timbre** is the MFCC distance.
- **x** means the check failed.

| Clip | Tool | Landed | Start grid | Timbre | Notes, key |
|---|---|---|---|---|---|
| EGGMAN (fill, chords) | start_quantize (offline) | **10.9 / 1.00** | 17.0 | 2.1 | kept |
| | Live Complex | 14.2 / 0.91 x | 17.8 | 1.3 | kept |
| | Live Complex Pro | 13.4 / 0.91 x | 16.8 | 3.7 | kept |
| | beat_warp | 36.3 / 0.85 x | 30.7 | 2.1 | kept |
| | varispeed (control) | — | 25.2 | 10.4 | chroma 0.972 x, C# minor → C major |
| MonoSaw (mono synth) | start_quantize | **10.2 / 1.00** | 10.8 | 18.7 x | kept |
| | start_quantize_tuned | **9.3 / 1.00** | 10.3 | 19.5 x | kept; −16 → 0 cents, in tune |
| | Live Complex | 12.3 / 0.97 x | 13.5 | 19.2 x | kept |
| | Live Complex Pro | 12.4 / 0.97 x | 13.9 | 24.3 x | A major → A minor (key check passed: weak key) |
| | varispeed | — | 26.3 | 29.9 x | chroma 0.71 x |
| Subaru (noise fill) | start_quantize | 12.8 / 0.40 x | 12.2 | 3.0 | no pitch |
| Mixea (voice) | start_quantize | 14.3 / 0.75 x | 16.1 | 9.9 | kept; tuned version timbre 14.6 x |
| Isolated voice | start_quantize | 11.9 / 0.77 x | 15.0 | 3.0 | kept; tuned version off its key |

Live Complex and Complex Pro missed **landed** only on its share limit; their mean error is within 12 ms.

What this says:

- **Quantizing by note starts works, offline and in Live.** Each start is read off the take's own beat map and
  rounded to a sixteenth (`grid_map`).
  - On the pitched clips, the anchors land within 9–14 ms of the plan, and the start grid error drops from about
    22 ms to 10–17 ms.
  - Live's warp engine, given the same plan as warp markers, is about as precise as cutting the audio offline. A
    signed-offset check found no constant offset to correct: the means are −1 to +6 ms. Live's spread is slightly
    wider (standard deviation 15–19 ms against 12–16 ms).
- **Warping by tracked beats is not enough.** A tracked beat is not a note start, and the tracker disagrees with
  itself: it locks at half or two-thirds tempo, and the beat check fails on every output, the quantized ones
  included (43–93 ms).
  - The humming design's rule covers this: two sources per fact, and ask the producer when they disagree.
  - The **beat source** is therefore the open problem. A second source is needed: a tap-along, the tempo the
    clip was played at in Live, or the producer marking two downbeats.
- **Timbre is kept by every time-stretch except on MonoSaw.** There, Rubber Band and both of Live's modes score
  19–24.
  - It is a bright, buzzy saw, and phase-vocoder smearing changes its MFCC envelope.
  - For synth clips, re-rendering the MIDI (if it still exists) beats stretching the audio. Otherwise Live's
    Beats mode, or slicing at the starts with no stretch at all, should be tried next.
- **Pitch fixes work on monophonic material.** A per-note Rubber Band shift with formants kept took MonoSaw from
  −16 cents to 0, with the notes and key kept.
  - Polyphonic chords (EGGMAN) stay about 10 cents off, because pYIN reads one f0.
  - On the voices, the fix sometimes made things worse (the isolated voice went to B major). Pitch-fixing a voice
    should be a choice the producer makes, not a default.
- **The checks catch the control.** Varispeed (resampling, so pitch moves with tempo) fails notes_kept on every clip
  and timbre on four of five. The validator therefore tells "moved in time" apart from "changed".
- **Noise and breath material doesn't land well (0.40–0.77).** Its flux starts are dense and soft, and many of them
  are not events. A start detector that keeps only confident starts (two sources agreeing) should help.

## Tools and options

| Tool | State | Notes |
|---|---|---|
| Live warp markers (Complex, Complex Pro) | **Spiked, works** | `clip.add_warp_marker(Live.Clip.WarpMarker(sample_s, beat))`. Live keeps (0, 0) and a tiny second marker it will not delete. `create_audio_clip` renames the track. The result stays editable in Live: it is the natural way to deliver. |
| Rubber Band via pedalboard | **Spiked, works** | Exact per segment. Per-sample factor curves are only read once per 1024 samples, so `segment_warp` is the precise path. Formant-kept pitch shift. |
| Varispeed | Control only | Pitch follows tempo, which is never what's wanted here. |
| Live clip transpose / Complex Pro formants | Not tried | `clip.pitch_coarse` and `pitch_fine` apply one shift per clip; per-note shifts would need the clip split at the notes. |
| A pitch-correction plug-in in Live | Not tried | Would have to be automated per note. |
| WORLD / PSOLA (pyworld, parselmouth) | Not installed | Better for voice formants than a phase vocoder. |
| MIDI re-render | Not tried | Best for synth parts, where the timbre problem is. |
| Slice at starts, no stretch | Not tried | Shift each slice to its sixteenth and crossfade, with no stretching. Should keep MonoSaw's timbre. |

## Spike 2 and what was built (2026-12-05, later)

`spike2.py` tried what spike 1 left open, on six tray clips. The results changed the picture.

- **MonoSaw's "timbre loss" was mostly a wrong tempo.** MonoSaw 5 is exactly 21 bars at 153 BPM. It was already
  at the song's tempo. The beat tracker heard 117.5 BPM, and the tempogram 120. Spike 1 believed them and sped
  the take up by 30%.
  - The two onset readings agree with each other because they read the same envelope, so they are one source,
    not two. The take's length (a whole number of bars at the song's tempo) is the independent second source.
  - When the length and the beats disagree, the producer is asked.
- **The whole-clip timbre number was fragile.** Slice-and-shift, which does no stretching at all, also "failed"
  it on MonoSaw (22). Timbre is now compared note by note: the 80 ms after each anchor, before and after. On a
  correct-tempo warp in Live, MonoSaw scores 7.0 and passes.
- **Slice-and-shift (no stretch)** lands worse than stretching (share 0.45–0.93). It's not used.
- **WORLD** (pyworld) loses timbre on every clip (15–56) and on voices especially. It's not used.
- **Tuning has two sources:** pYIN's notes and the spectrum's peaks (`librosa.estimate_tuning`). They agree
  within 3 cents on synths and chords (MonoSaw −16/−19, MonoSaw 10 −18/−18, EGGMAN +4/+4), and disagree on a
  voice (+14/+1). Live's clip Detune applies one shift to the whole clip; on MonoSaw it took −19 → +2 cents with
  everything else kept.
- **Landing is judged by matching each note's sound, not by detected starts.** Busy chords smear onsets: on
  EGGMAN the nearest-onset check found only 63% of the anchors, while the 80 ms of sound after each anchor was
  where the plan put it (median 5.7 ms). A repeated note matches one step away as well as in place, so of the
  near-best matches the nearest to the plan wins.
- **MIDI re-render isn't available for MonoSaw:** its source set, HMSC001, has no MIDI track for it.
- **Live asks before it warps an unwarped clip.** Switching `warping` on shows "keep the current timing?" and
  waits at Live's screen. Unwarped clips are made anew instead (a new clip comes warped and nothing is asked),
  which is what the collage code already does (`zpkt.ableton_live.inlive.collage.warped`).

**Built:** the `warp` step of `live.propose` (`zpkt.app.warpstep`; the facts, the plan and the judge are in
`zpkt.audio.takes`).

- **At check time** it reads the clip and its audio and finds the take's tempo from two sources. If they
  disagree, it refuses with both readings, so the agent asks you (`take_bpm`).
- **After your tap** it bounces the lane, writes the warp markers onto the clip where it sits (plus Detune with
  `"tune": true`), bounces again and judges the two bounces. If the notes or timbre changed, it puts the clip
  back.

Results on the lab set, each clip placed as the collage places it (unwarped, whole file), about 25–31 s a step:

| Clip | Tempo | Landed (median) | Starts off the grid | Timbre | Result |
|---|---|---|---|---|---|
| EGGMAN | 132.5 (two onset readings agree) | 5.7 ms | 22.0 → 10.4 ms | 7.4 | warped |
| MonoSaw 5 | asked; said 153 | 5.6 ms | 25.1 → 14.8 ms | 7.3 | warped and tuned (−19 → +2 cents) |
| Subaru fill | 136 (two readings agree) | 9.1 ms | 24.0 → 16.8 ms | 9.4 | warped |
| Mixea voice | asked (readings 132.5 / 110); said 110 | 11.4 ms | 25.5 → 14.9 ms | 18.1 | **put back**: the stretch changed the voice |

## Plan (as of spike 1; steps 1, 2 and 4 are built, see above)

1. **Beat source.** Before any warp, ask once for a second source, following the humming design: tap along, or mark
   two downbeats on /line/. Warp only when the two sources agree.
2. **A `warp` step for /line/**, run like the `clips` step. It reads the clip, builds `grid_map`, writes the warp
   markers in Live (Complex, or Beats for drums), bounces the clip and judges it with `validate.judge`. It reports
   pass or fail per check on the card, and undoes itself if the notes or timbre changed.
3. **Synth clips.** Try slice-and-shift with no stretch, and Live's Beats mode. Prefer re-rendering the MIDI when the
   clip came from MIDI.
4. **Pitch.** Offer a per-note fix only for monophonic clips, as a choice, never by default. Spike Live's own
   transpose (split clips) and WORLD for voice.
5. **Tests.** Synthetic clicks and tones with known offsets for `features` and `validate`, kept fast (lean CI).
