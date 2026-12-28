# Calibration report

Generated 2026-11-30 22:48 by `python3 -m mlab calibrate`.
**189 / 189 checks pass.**

Basis: EBU-3341/3342 and BS.1770 = published test cases, re-synthesised; analytic = closed-form; self-consistency = recovers a known processor; cross-check = independent implementation; planted fault = a defect inserted on purpose.

| instrument | case | expected | measured | tol | ok | basis |
|---|---|---|---|---|---|---|
| premaster | all-zero file: overall | FAIL | FAIL | 0 | ✅ | planted fault |
| delivery | all-zero file: no platform gain invented | True | True | 0 | ✅ | planted fault |
| loudness | 1 s file: LRA undefined (needs > 3 s) | True | True | 0 | ✅ | EBU-3342 |
| loudness | K-weighting stage 1 coefficients @48k (max abs err) | 0.0 | 0.0 | 1e-08 | ✅ | BS.1770 |
| loudness | K-weighting stage 2 coefficients @48k (max abs err) | 0.0 | 0.0 | 1e-08 | ✅ | BS.1770 |
| loudness | integrated, Tech 3341 case 1: -23 dBFS 20 s | -23.0 | -22.9933 | 0.1 | ✅ | EBU-3341 |
| loudness | integrated, Tech 3341 case 2: -33 dBFS 20 s | -33.0 | -32.9933 | 0.1 | ✅ | EBU-3341 |
| loudness | integrated, Tech 3341 case 3: -36/-23/-36 | -23.0 | -23.0139 | 0.1 | ✅ | EBU-3341 |
| loudness | integrated, Tech 3341 case 4: -72/-36/-23/-36/-72 | -23.0 | -23.0139 | 0.1 | ✅ | EBU-3341 |
| loudness | integrated, Tech 3341 case 5: -26/-20/-26 x 20.1 s | -23.0 | -22.9859 | 0.1 | ✅ | EBU-3341 |
| loudness | integrated case 1 at 44100 Hz | -23.0 | -22.9905 | 0.1 | ✅ | EBU-3341 |
| loudness | integrated case 1 at 96000 Hz | -23.0 | -23.0106 | 0.1 | ✅ | EBU-3341 |
| loudness | momentary max, steady -23 tone | -23.0 | -22.9933 | 0.1 | ✅ | EBU-3341 |
| loudness | short-term max, steady -23 tone | -23.0 | -22.9933 | 0.1 | ✅ | EBU-3341 |
| loudness | LRA, Tech 3342 case 1: -20/-30 | 10 | 10.0 | 1.0 | ✅ | EBU-3342 |
| loudness | LRA, Tech 3342 case 2: -20/-15 | 5 | 5.0 | 1.0 | ✅ | EBU-3342 |
| loudness | LRA, Tech 3342 case 3: -40/-20 | 20 | 20.0 | 1.0 | ✅ | EBU-3342 |
| loudness | LRA, Tech 3342 case 4: -50/-35/-20/-35/-50 | 15 | 15.0 | 1.0 | ✅ | EBU-3342 |
| true peak | fs/4 sine at 45°: TP - sample peak | 3.0103 | 3.0102 | 0.05 | ✅ | analytic |
| true peak | isolated band-limited pulse, peak between samples | -0.9151 | -0.9252 | 0.1 | ✅ | analytic |
| true peak | same pulse: sample peak under-reads by > 0.3 dB | True | True | 0 | ✅ | analytic |
| true peak | 60 random full-scale sines 0.02-0.45 fs: worst \|error\| dB | 0.0 | 0.0002 | 0.1 | ✅ | analytic |
| true peak | reference limiter holds -1 dBTP on hot pink noise (TP) | -1.0 | -1.0 | 0.05 | ✅ | self-consistency |
| dynamics | crest factor of a sine (dB) | 3.0103 | 3.0102 | 0.01 | ✅ | analytic |
| dynamics | crest factor of a square wave (dB) | 0.0 | 0.0001 | 0.01 | ✅ | analytic |
| dynamics | gain computer: 10 dB over, 4:1 -> 7.5 dB GR | 7.5 | 7.5 | 1e-09 | ✅ | analytic |
| dynamics | punch: slow-attack comp raises hit-vs-body contrast (> +2 dB) | True | True | 0 | ✅ | self-consistency |
| dynamics | punch: 0.1 ms attack gives > 3 dB less contrast than 30 ms | True | True | 0 | ✅ | self-consistency |
| dynamics | punch: 12 dB into a limiter lowers contrast (> 2 dB) | True | True | 0 | ✅ | self-consistency |
| comp-probe | 1024-sample plugin latency found by onset alignment | 1024 | 1024 | 0 | ✅ | self-consistency |
| comp-probe | attack ms with 1024-sample latency (10 ms set) | 10 | 10.6 | 2.0 | ✅ | self-consistency |
| comp-probe | release ms with 1024-sample latency (100 ms set) | 100 | 104.9 | 20.0 | ✅ | self-consistency |
| comp-probe | threshold, thr -30 / 4:1 / knee 6 / A 10 ms / R 100 ms | -30 | -30.0 | 1.5 | ✅ | self-consistency |
| comp-probe | ratio, thr -30 / 4:1 / knee 6 / A 10 ms / R 100 ms | 4 | 3.98 | 0.6 | ✅ | self-consistency |
| comp-probe | attack ms, thr -30 / 4:1 / knee 6 / A 10 ms / R 100 ms | 10 | 10.6 | 2.0 | ✅ | self-consistency |
| comp-probe | release ms, thr -30 / 4:1 / knee 6 / A 10 ms / R 100 ms | 100 | 104.9 | 20.0 | ✅ | self-consistency |
| comp-probe | threshold, thr -18 / 2:1 / knee 0 / A 1 ms / R 50 ms | -18 | -18.0 | 1.5 | ✅ | self-consistency |
| comp-probe | ratio, thr -18 / 2:1 / knee 0 / A 1 ms / R 50 ms | 2 | 2.0 | 0.3 | ✅ | self-consistency |
| comp-probe | attack ms, thr -18 / 2:1 / knee 0 / A 1 ms / R 50 ms | 1 | 1.3 | 2.0 | ✅ | self-consistency |
| comp-probe | release ms, thr -18 / 2:1 / knee 0 / A 1 ms / R 50 ms | 50 | 55.0 | 10.0 | ✅ | self-consistency |
| comp-probe | threshold, thr -24 / 8:1 / knee 10 / A 30 ms / R 300 ms | -24 | -24.0 | 1.5 | ✅ | self-consistency |
| comp-probe | ratio, thr -24 / 8:1 / knee 10 / A 30 ms / R 300 ms | 8 | 7.67 | 1.2 | ✅ | self-consistency |
| comp-probe | attack ms, thr -24 / 8:1 / knee 10 / A 30 ms / R 300 ms | 30 | 30.5 | 6.0 | ✅ | self-consistency |
| comp-probe | release ms, thr -24 / 8:1 / knee 10 / A 30 ms / R 300 ms | 300 | 303.9 | 60.0 | ✅ | self-consistency |
| spectrum | pink noise density slope (dB/oct) | -3.01 | -2.94 | 0.3 | ✅ | analytic |
| spectrum | pink noise 1/3-oct band spread 100 Hz-10 kHz (max-min dB) | 0.0 | 0.77 | 1.5 | ✅ | analytic |
| spectrum | 1 kHz sine lands in the 1 kHz band (> 30 dB above neighbours) | True | True | 0 | ✅ | analytic |
| eq-diff | recovered EQ gain at 40 Hz | -3.8863 | -3.8843 | 0.3 | ✅ | self-consistency |
| eq-diff | recovered EQ gain at 100 Hz | -1.9348 | -1.9291 | 0.3 | ✅ | self-consistency |
| eq-diff | recovered EQ gain at 1000 Hz | 6.0001 | 5.9557 | 0.3 | ✅ | self-consistency |
| eq-diff | recovered EQ gain at 3000 Hz | 0.7956 | 0.7985 | 0.3 | ✅ | self-consistency |
| eq-diff | recovered EQ gain at 12000 Hz | 2.7567 | 2.7521 | 0.3 | ✅ | self-consistency |
| equal-loudness | ISO 226 contour at 1 kHz equals 40 phon | 40.0 | 40.01 | 0.05 | ✅ | ISO 226 |
| equal-loudness | ISO 226 contour at 1 kHz equals 60 phon | 60.0 | 60.0116 | 0.05 | ✅ | ISO 226 |
| equal-loudness | ISO 226 contour at 1 kHz equals 80 phon | 80.0 | 80.0121 | 0.05 | ✅ | ISO 226 |
| equal-loudness | 40 phon needs more SPL at 50 Hz than at 1 kHz (> +20 dB) | True | True | 0 | ✅ | ISO 226 |
| stereo | polarity-inverted channels: low-band correlation | -1.0 | -1.0 | 0.01 | ✅ | analytic |
| bitdepth | effective bits of a 16-bit quantised signal | 16 | 16 | 0 | ✅ | analytic |
| bitdepth | effective bits of a 24-bit quantised signal | 24 | 24 | 0 | ✅ | analytic |
| bitdepth | effective bits of float noise (> 24) | 32 | 32 | 0 | ✅ | analytic |
| bitdepth | 16-bit error floor, none (dBFS rms) | -101.1008 | -101.0966 | 0.2 | ✅ | analytic |
| bitdepth | 16-bit error floor, rpdf (dBFS rms) | -98.0905 | -98.0852 | 0.2 | ✅ | analytic |
| bitdepth | 16-bit error floor, tpdf (dBFS rms) | -96.3296 | -96.3236 | 0.2 | ✅ | analytic |
| bitdepth | truncation puts >8 dB more of its error at harmonics than TPDF | True | True | 0 | ✅ | analytic |
| bitdepth | noise-shaped dither error rises > 6 dB toward HF | True | True | 0 | ✅ | analytic |
| premaster | clean 24-bit mix with fades: overall | PASS | PASS | 0 | ✅ | planted fault |
| premaster | 10 samples at full scale: clipped_runs | FAIL | FAIL | 0 | ✅ | planted fault |
| premaster | DC offset -40 dBFS: dc_offset_dbfs | WARN | WARN | 0 | ✅ | planted fault |
| premaster | one channel polarity-inverted: correlation | FAIL | FAIL | 0 | ✅ | planted fault |
| premaster | clipped/limited main bus (PLR < 8): plr_db | WARN | WARN | 0 | ✅ | planted fault |
| premaster | no fade-out: tail_last_10ms_dbfs | WARN | WARN | 0 | ✅ | planted fault |
| premaster | 16-bit export: format | WARN | WARN | 0 | ✅ | planted fault |
| compare | loudness match: \|LUFS A - LUFS B\| | 0.0 | 0.0 | 0.01 | ✅ | analytic |
| compare | ABX: P(>=10 of 12 by guessing) | 0.0193 | 0.0193 | 0.0001 | ✅ | analytic |
| compare | ABX: P(>=9 of 12 by guessing) | 0.073 | 0.073 | 0.0001 | ✅ | analytic |
| delivery | YouTube gain for a -8 LUFS master | -6.0 | -6.0 | 1e-09 | ✅ | platform model |
| delivery | YouTube leaves a -20 LUFS master alone | 0.0 | 0.0 | 1e-09 | ✅ | platform model |
| delivery | AAC round-trip time-aligned (correlation below 4 kHz) | 1.0 | 0.9913 | 0.02 | ✅ | self-consistency |
| als | Live 12 set: tempo read from MainTrack | 120.0 | 120.0 | 0 | ✅ | fixture |
| als | Live 10 set: tempo read from MasterTrack | 140.0 | 140.0 | 0 | ✅ | fixture |
| als | planted Limiter on main bus is flagged | True | True | 0 | ✅ | planted fault |
| als | planted switched-off Decapitator is flagged | True | True | 0 | ✅ | planted fault |
| sections | tempo of a 157.3 BPM song (BPM) | 157.3 | 157.28 | 0.05 | ✅ | analytic |
| sections | break found at bars [9, 16] (157.3 BPM) | [9, 16] | [9, 16] | 0 | ✅ | analytic |
| sections | peak window = densest [25, 44] (157.3 BPM) | [25, 44] | [25, 44] | 0 | ✅ | analytic |
| sections | drop vs peak highs, hats +6.02 dB in peak (157.3 BPM) | -6.02 | -6.0 | 0.5 | ✅ | analytic |
| sections | tempo of a 140.0 BPM song (BPM) | 140.0 | 140.03 | 0.05 | ✅ | analytic |
| sections | break found at bars [9, 16] (140.0 BPM) | [9, 16] | [9, 16] | 0 | ✅ | analytic |
| sections | peak window = densest [25, 42] (140.0 BPM) | [25, 42] | [25, 42] | 0 | ✅ | analytic |
| sections | drop vs peak highs, hats +6.02 dB in peak (140.0 BPM) | -6.02 | -6.0 | 0.5 | ✅ | analytic |
| sections | tempo of 80 BPM (BPM) | 80.0 | 80.0 | 0.1 | ✅ | analytic |
| sections | tempo of 105 BPM (BPM) | 105.0 | 105.0 | 0.1 | ✅ | analytic |
| sections | tempo of 122 BPM, dotted-eighth bass (BPM) | 122.0 | 122.0 | 0.1 | ✅ | analytic |
| sections | tempo of 140 BPM, straight-eighth bass (BPM) | 140.0 | 140.03 | 0.1 | ✅ | analytic |
| sections | tempo of 160 BPM after a 1.5-beat lead-in (BPM) | 160.0 | 160.01 | 0.1 | ✅ | analytic |
| sections | tempo of 90 BPM, kick every other beat (BPM) | 90.0 | 90.0 | 0.1 | ✅ | analytic |
| sections | beat 1 after a 1.5-beat lead-in at 160 BPM (s) | 0.5625 | 0.5625 | 0.015 | ✅ | analytic |
| sections | 85.0 BPM, bass on every 8th: not read double (BPM) | 85.0 | 85.0 | 0.1 | ✅ | planted fault |
| sections | 88.0 BPM, bass on every 8th: not read double (BPM) | 88.0 | 87.99 | 0.1 | ✅ | planted fault |
| sections | 90.0 BPM, bass on every 8th: not read double (BPM) | 90.0 | 90.0 | 0.1 | ✅ | planted fault |
| sections | 176 BPM, kick every beat: still doubled from 88 (BPM) | 176.0 | 175.94 | 0.1 | ✅ | analytic |
| sections | beatless drone: pulse under 0.1 (no beat) | True | True | 0 | ✅ | planted fault |
| sections | beatless drone: tempo stays inside 70-180 BPM (181.78 before) | True | True | 0 | ✅ | planted fault |
| sections | 128 BPM kick track: pulse over 0.5 | True | True | 0 | ✅ | analytic |
| sections | boundaries: recall on 6 planted (layers, broadband, break, 3 dB step) | 1.0 | 1.0 | 0 | ✅ | planted fault |
| sections | boundaries: precision (nothing found that was not planted) | 1.0 | 1.0 | 0 | ✅ | planted fault |
| sections | boundaries: the broadband noise entry (bar 21) is found | True | True | 0 | ✅ | planted fault |
| sections | boundaries: every planted boundary is a one-bar cliff | True | True | 0 | ✅ | planted fault |
| sections | graded build is not reported as a boundary | True | True | 0 | ✅ | planted fault |
| sections | graded build (hats +9 dB over bars 41-48): first bar | 41 | 40 | 1 | ✅ | planted fault |
| sections | graded build: last bar | 48 | 48 | 0 | ✅ | planted fault |
| sections | minimum step: a 1.5 dB step is under min_jump 2.5 dB (not found) | False | False | 0 | ✅ | planted fault |
| sections | steady 32-bar loop: no boundaries | 0 | 0 | 0 | ✅ | planted fault |
| sections | 12 dB fade-out in every band over bars 25-32: one ramp | 1 | 1 | 0 | ✅ | planted fault |
| sections | that ramp is a fade_out | fade_out | fade_out | 0 | ✅ | planted fault |
| sections | that ramp starts at bar 25 | 25 | 24 | 1 | ✅ | planted fault |
| sections | no section boundary inside the fade | 0 | 0 | 0 | ✅ | planted fault |
| sections | 8-bar phase: 15 boundaries all on bars 9, 17, ... of 128: p < 0.001 | True | True | 0 | ✅ | analytic |
| sections | 8-bar phase: 10 boundaries on mixed phases: p > 0.1 | True | True | 0 | ✅ | analytic |
| sections | peak window survives a one-bar kick dropout | [25, 43] | [25, 43] | 0 | ✅ | planted fault |
| rhythm | r4, a low hit on every beat (95.0 BPM) | 1.0 | 1.0 | 0.05 | ✅ | analytic |
| rhythm | r16, every bar the same (95.0 BPM) | 1.0 | 1.0 | 0.05 | ✅ | analytic |
| rhythm | r4 < 0.2 for a bar-long bass figure (95.0 BPM) | True | True | 0 | ✅ | analytic |
| rhythm | r16 of that figure, repeated every bar (95.0 BPM) | 1.0 | 0.985 | 0.05 | ✅ | analytic |
| rhythm | r16 < 0.3 when every bar differs (95.0 BPM) | True | True | 0 | ✅ | planted fault |
| rhythm | 16th offset +0 ms after a 0.31 s lead-in (95.0 BPM) | 0.0 | 0.0 | 2.5 | ✅ | analytic |
| rhythm | 16th offset +20 ms after a 0.31 s lead-in (95.0 BPM) | 20.0 | 21.1 | 2.5 | ✅ | analytic |
| rhythm | 16th offset -8 ms after a 0.31 s lead-in (95.0 BPM) | -8.0 | -7.9 | 2.5 | ✅ | analytic |
| rhythm | r4, a low hit on every beat (128.0 BPM) | 1.0 | 1.0 | 0.05 | ✅ | analytic |
| rhythm | r16, every bar the same (128.0 BPM) | 1.0 | 1.0 | 0.05 | ✅ | analytic |
| rhythm | r4 < 0.2 for a bar-long bass figure (128.0 BPM) | True | True | 0 | ✅ | analytic |
| rhythm | r16 of that figure, repeated every bar (128.0 BPM) | 1.0 | 0.984 | 0.05 | ✅ | analytic |
| rhythm | r16 < 0.3 when every bar differs (128.0 BPM) | True | True | 0 | ✅ | planted fault |
| rhythm | 16th offset +0 ms after a 0.31 s lead-in (128.0 BPM) | 0.0 | 0.0 | 2.5 | ✅ | analytic |
| rhythm | 16th offset +20 ms after a 0.31 s lead-in (128.0 BPM) | 20.0 | 19.5 | 2.5 | ✅ | analytic |
| rhythm | 16th offset -8 ms after a 0.31 s lead-in (128.0 BPM) | -8.0 | -7.8 | 2.5 | ✅ | analytic |
| rhythm | r4, a low hit on every beat (160.0 BPM) | 1.0 | 1.0 | 0.05 | ✅ | analytic |
| rhythm | r16, every bar the same (160.0 BPM) | 1.0 | 1.0 | 0.05 | ✅ | analytic |
| rhythm | r4 < 0.2 for a bar-long bass figure (160.0 BPM) | True | True | 0 | ✅ | analytic |
| rhythm | r16 of that figure, repeated every bar (160.0 BPM) | 1.0 | 0.983 | 0.05 | ✅ | analytic |
| rhythm | r16 < 0.3 when every bar differs (160.0 BPM) | True | True | 0 | ✅ | planted fault |
| rhythm | 16th offset +0 ms after a 0.31 s lead-in (160.0 BPM) | 0.0 | 0.0 | 2.5 | ✅ | analytic |
| rhythm | 16th offset +20 ms after a 0.31 s lead-in (160.0 BPM) | 20.0 | 20.3 | 2.5 | ✅ | analytic |
| rhythm | 16th offset -8 ms after a 0.31 s lead-in (160.0 BPM) | -8.0 | -7.8 | 2.5 | ✅ | analytic |
| rhythm | no 16ths in the highs: no offset (None) | True | True | 0 | ✅ | analytic |
| rhythm | straight 16ths, kick click 8 ms ahead: offset 0 ms | 0.0 | 0.0 | 1.0 | ✅ | planted fault |
| rhythm | straight 16ths, kick click 15 ms ahead: offset 0 ms | 0.0 | 0.0 | 1.0 | ✅ | planted fault |
| rhythm | 16ths 45 ms late at 128 BPM, past the 42 ms window: edge, no offset | True | True | 0 | ✅ | planted fault |
| rhythm | beatless drone: no pulse, no r4 and no offset | True | True | 0 | ✅ | planted fault |
| crush | right channel clipped: mid alone reads under 1.0 flat tops/s | True | True | 0 | ✅ | planted fault |
| crush | right channel clipped: worst channel named | right | right | 0 | ✅ | planted fault |
| crush | right channel clipped: the note speaks | True | True | 0 | ✅ | planted fault |
| crush | left channel clipped: mid alone reads under 1.0 flat tops/s | True | True | 0 | ✅ | planted fault |
| crush | left channel clipped: worst channel named | left | left | 0 | ✅ | planted fault |
| crush | left channel clipped: the note speaks | True | True | 0 | ✅ | planted fault |
| target | windows for drop 24 s, bar 1.5 s: build, drop (s) | [[0.0, 24.0], [24.0, 48.0]] | [[0.0, 24.0], [24.0, 48.0]] | 0 | ✅ | analytic |
| target | layout {drop2: bars 16-24} adds 48-60 s | [48.0, 60.0] | [48.0, 60.0] | 0 | ✅ | analytic |
| target | band power of a 1/f density, 25 Hz-16 kHz: worst error (dB) | 0.0 | 0.003 | 0.05 | ✅ | analytic |
| target | pink, 8 s: worst abs(region - boxcar FFT region) (dB rel LUFS) | 0.0 | 0.0994 | 0.15 | ✅ | analytic |
| target | pink, 8 s: worst abs(band - boxcar FFT band) 31.5 Hz-16 kHz (dB rel LUFS) | 0.0 | 0.0933 | 0.3 | ✅ | analytic |
| target | pink through +6 dB peak 1 kHz Q1: diff(1 kHz) - diff(125 Hz) (dB) | 5.7849 | 5.788 | 0.3 | ✅ | analytic |
| target | stereo 1 kHz sine, -6 dBFS: 1 kHz band = -3.0103 + 0.691 - K(1 kHz) (dB rel LUFS) | -3.0198 | -3.0202 | 0.005 | ✅ | BS.1770 |
| target | mono file: highest side-minus-mid over regions (floor -99, must be <= -60) | -99.0 | -99.0 | 39.0 | ✅ | analytic |
| target | independent L/R pink, 32 s: worst abs side-minus-mid over regions (dB) | 0.0 | 0.26 | 0.5 | ✅ | analytic |
| target | refs at +1/+3 dB in deep sub 20-48 Hz: mix outside (dB) | -1.0 | -0.9704 | 0.1 | ✅ | analytic |
| target | refs at -1/-3 dB in deep sub 20-48 Hz: mix outside (dB) | 1.0 | 0.9738 | 0.1 | ✅ | analytic |
| target | drop 6 dB louder than build: section contrast (LU) | 6.0 | 6.0 | 0.1 | ✅ | analytic |
| target | same noise, drop 6 dB louder: worst abs(drop band - build band) (dB rel LUFS) | 0.0 | 0.0 | 0.05 | ✅ | analytic |
| target | 160 BPM kick/off-beat-hat loop: window on the beat vs half a beat later, worst abs change in kick body and air 8-14k (dB) | 0.0 | 0.0146 | 0.1 | ✅ | analytic |
| target | 160 BPM loop on the beat: worst abs(region - boxcar FFT region), kick body and air 8-14k (dB) | 0.0 | 0.0065 | 0.15 | ✅ | analytic |
| target | same pink at 44.1 kHz (mix) and 48 kHz (ref): worst abs band diff 31.5 Hz-16 kHz (dB) | 0.0 | 0.0107 | 0.3 | ✅ | analytic |
| target | 24 s window, HF burst in its last 300 ms, 44.1 vs 48 kHz: worst abs band diff 31.5 Hz-16 kHz (dB) | 0.0 | 0.0109 | 0.1 | ✅ | analytic |
| target | 50 Hz sine at 0.9, window edges on its crest: worst true peak (dBTP) | -0.9151 | -0.9152 | 0.05 | ✅ | analytic |
| target | drop window clipped to 3 bars is skipped, contrast undefined | True | True | 0 | ✅ | planted fault |
| eqfit | response_db = fader + sum of dsp.biquad_response_db (max abs err dB) | 0.0 | 0.0 | 1e-06 | ✅ | analytic |
| eqfit | gains free: kick peak 50 Hz Q1, +6 dB applied (dB) | 6.0 | 6.0157 | 0.5 | ✅ | self-consistency |
| eqfit | gains free: hats high shelf 8 kHz, -6 dB applied (dB) | -6.0 | -5.9989 | 0.5 | ✅ | self-consistency |
| eqfit | model check, uncorrelated stems: max \|predicted - measured\| band 31.5 Hz-16 kHz (dB) | 0.0 | 0.1586 | 0.5 | ✅ | self-consistency |
| eqfit | shelf frequency free in 4-12 kHz: octaves from the 8 kHz applied | 0.0 | -0.0005 | 0.3333333333333333 | ✅ | self-consistency |
| eqfit | target = the unmodified sum: largest \|fitted gain\| (dB) | 0.0 | 0.0117 | 0.25 | ✅ | self-consistency |
| eqfit | predicted LUFS change of the applied moves vs measured on the EQ'd sum (LU) | 1.7495 | 1.738 | 0.1 | ✅ | self-consistency |
| loudness | integrated vs pyloudnorm: pink -20 dBFS | -18.8389 | -18.7973 | 0.1 | ✅ | cross-check |
| loudness | integrated vs ffmpeg ebur128: pink -20 dBFS | -18.8 | -18.7973 | 0.2 | ✅ | cross-check |
| loudness | LRA vs ffmpeg ebur128: pink -20 dBFS | 0.0 | 0.056 | 0.5 | ✅ | cross-check |
| true peak | TP vs ffmpeg ebur128: pink -20 dBFS | -5.4 | -5.4213 | 0.3 | ✅ | cross-check |
| loudness | integrated vs pyloudnorm: EBU 3342 case 4 | -24.5333 | -24.4919 | 0.1 | ✅ | cross-check |
| loudness | integrated vs ffmpeg ebur128: EBU 3342 case 4 | -24.5 | -24.4919 | 0.2 | ✅ | cross-check |
| loudness | LRA vs ffmpeg ebur128: EBU 3342 case 4 | 15.0 | 15.0 | 0.5 | ✅ | cross-check |
| true peak | TP vs ffmpeg ebur128: EBU 3342 case 4 | -20.0 | -20.0 | 0.3 | ✅ | cross-check |
