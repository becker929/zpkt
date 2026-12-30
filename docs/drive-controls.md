# How our distortion could get controls that turn

This is a plan, written on 29 December 2026. Nothing in it is built yet.

We have a distortion of our own, written in Rust. It was fitted to what Dist COLDFIRE does at ten settings from two songs.
It can only replay those settings. This page says how its controls could be made to turn.

**The main point:** drive, the most used control, may be the easy part. For a type called force, two measured
curves turned out to be the same curve. Drive only made the sound louder on its way in. If the other types do the
same, one measured curve for each type is enough. One short run on the Mac would tell.

## Where it stands

COLDFIRE has two stages, A and B, that each distort the sound. Each stage has one of 11 types, such as tape or tube.
Our copy has the same layout, and the [code is on a branch](https://github.com/becker929/zpkt/tree/d2e95bd2/zpkt-daw/crates/zpkt-drive).
No song uses it.

Each fit was judged by what is **left**. We take our sound away from the real one and measure the rest.
At -60 dB, the rest is a thousandth of the sound.

- **Eight of the ten settings are close.** On the songs' own sounds, -44 to -71 dB is left.
- **The crash isn't matched.** What is left is as loud as the sound itself.
- **The splash wasn't tried.** It also uses COLDFIRE's dynamics.

Anthony then heard five kicks blind, real and ours, and couldn't tell them apart. That was one listener, once, and only kicks.

## What is measured, and what is a guess

| Control | What we know | How sure |
|---|---|---|
| In and out volume | 48 dB from end to end, 0 dB in the middle | Measured |
| Color | A tilt of the whole spectrum round 640 Hz | Measured at nine places |
| Mix | Dry beside wet, before the last soft clip | Measured at the songs' values |
| Band split | 24 dB an octave; the real frequency has decimals that the screen hides | Measured at two frequencies |
| High cut after a stage | 24 dB an octave, and 0.41 dB quieter all over | Measured at two frequencies |
| Drive: rectifier, transformer, sine folder | See the next table | Measured at 11 places |
| Drive: force | The same curve, with louder sound going in | Worked out from two places |
| Drive: tape, tube, transistor, waveshaper, bit crusher | One place each | The rule is a guess |
| A type's own knobs, such as tube's profile | One or two places each | Not known |
| Dynamics, feedback, pre-filters, modulators | Nothing | Not known |

COLDFIRE's manual couldn't be opened. So all of this comes from test sounds and public pages.

### Drive, where it was measured

Three types were fitted at every tenth of the drive, on 29 December. These are the numbers of our own models.

| Drive | Rectifier: slope below the center | Transformer: strength | Sine folder: speed | Sine folder: size |
|---|---|---|---|---|
| 0 % | 0.999 | 1,299 | 2.32 | 0.510 |
| 10 % | 0.800 | 2,280 | 3.81 | 0.376 |
| 20 % | 0.600 | 4,435 | 6.39 | 0.296 |
| 30 % | 0.401 | 7,855 | 10.8 | 0.248 |
| 40 % | 0.201 | 14,355 | 18.0 | 0.222 |
| 50 % | 0.001 | 25,609 | 30.2 | 0.204 |
| 60 % | -0.199 | 46,178 | 51.0 | 0.193 |
| 70 % | -0.399 | 81,793 | 85.2 | 0.187 |
| 80 % | -0.598 | 145,090 | 143 | 0.181 |
| 90 % | -0.798 | 258,410 | 240 | 0.176 |
| 100 % | -0.998 | 461,400 | 403 | 0.173 |

- **Rectifier:** the slope is 1 less twice the drive, within 0.002. Its center stays where it is.
- **Transformer:** the strength grows about 1.8 times with each tenth, within 5 %. That works like
  making the sound about 61 dB louder over the whole turn.
- **Sine folder:** the speed grows about 1.68 times with each tenth, within 1.5 %. That is about 45 dB over the whole turn.

For the first two, the song's sound had -39 dB or less left at every drive.
The sine folder's own errors were large in that run. Our filter for changing the rate was still wrong then.
Two later fits, at 48.5 % and 74.2 %, used the right filter. They agree on the size within 0.4 %.
They put the speed 2 to 3 % lower, so the speeds need measuring again.

### Force: two curves that are one

Force was fitted at two drives, 34.2 % and 70.8 %, as two separate tables of points. Nobody told the fits to agree.

Take the curve at 70.8 %. Make its input 21.95 dB quieter and its output 8.69 dB louder. It then lies on the curve at 34.2 %.
The two differ by 0.5 % at most, and by 0.15 % as a rule. The filters round the curve are the same at both drives too.

So drive adds 21.95 dB over 36.6 % of the turn. That fits a round 60 dB for the whole turn.
The output is turned down by about 0.4 dB for each dB of drive.

Two places can't show that this holds from 0 to 100 %. They also can't show that the turn is even all the way.
Both of them had the same choice among force's four modes.

## How to do it

A small layer goes on top of the code that exists. It takes knob values and works out the numbers that the code needs.
The code that makes the sound stays as it is. So its speed should stay too.

Each type gets the simplest of these three that fits:

1. **A formula.** The rectifier, the transformer and the sine folder have one already.
2. **One curve and louder sound.** We measure one curve at full drive, from very quiet to very loud. Less drive only means quieter sound
   going in. Force looks like this. Tape, tube and transistor may be too, but that is a guess.
3. **A grid of curves.** Where the shape itself changes, we measure it at about ten drives. We blend between neighbors.
   A second knob that changes the shape makes that ten times ten.

A trained model could learn the knobs instead. It would be slower and harder to check, and nothing here needs it yet.

At first a knob keeps one value for a whole render. Knobs that move while the sound plays come later.
The real one slides to a new value, and how it slides isn't measured.

## Which parts look easy, and which hard

| Part | How it looks | Why |
|---|---|---|
| In, out, color, mix, split | Easy | The code has them. Mix and split need a check at more places |
| Rectifier, transformer | Easy | The drive is measured from end to end |
| Force, in the mode that the songs use | Easy, if the guess holds | One curve for all drives |
| Sine folder | Medium | The formula is simple, but a tiny error in speed moves every fold |
| Tape, transistor, waveshaper | Medium | One curve each is known. Tape also has a filter that may move with drive |
| Tube | Medium to hard | Its profile knob may change the shape, so it may need a grid |
| Other modes and shapes | Medium, but many | COLDFIRE has 7 folder shapes, 11 waveshapers and 4 force modes. We know one or two of each |
| Bit crusher, and the folder shape on the crash | Hard | The crash isn't matched even at its one setting |
| Dynamics, feedback, modulators | Hard | Each is a device of its own, and nothing is measured |
| Germanium and bit inverter | Not known | Neither song uses them |

HW003 needs only the first four rows and tape.

## The first step

**Find out which types are one curve with louder sound.** This decides how much work all the rest is.

1. Take force, tape, tube, transistor and waveshaper, as the songs set them.
2. Turn the drive of each to 0, 25, 50, 75 and 100 %.
3. Play the test sounds through each, not aloud, and fit a curve every time.
4. Slide the curves over each other, as was done for force above.
5. Measure the sine folder's speed again, now with the right filter.

The [tools for this](https://github.com/becker929/zpkt/tree/8757282f/night) exist, and need a small addition.
The run that measured three types at 11 drives took 3 minutes. This one has about as many fits, so 3 to 6 minutes is likely.
It changes no song.

If most types are one curve, HW003's types come next. They would get a drive that turns, and then a blind test.
If most are not, each type needs a grid. It is then worth asking first which types matter to the songs.

## How we would know that it worked

- **Drives that it never saw.** Build it from some drives, and test it at others, such as 37 % and 62 %. This is the main test.
- **What is left:** -40 dB or less on the songs' own sounds. The kicks that Anthony couldn't tell apart had -44 dB or less.
- **For folders, the nearest drive.** A speed that is off by 0.1 % can leave about -20 dB on a kick.
  That was worked out on a made-up kick at 74 % drive. It is probably not heard. So also find which drive of the real one is nearest to ours. It should be within 0.2 %.
- **Turning is smooth.** A step of 1 % in drive must not make the loudness jump, unless the real one jumps too.
- **A blind test.** Hear the real one and ours at new drives, on kicks and on something bright. Kicks alone hide errors in the highs.
- **Speed.** It has to stay at least twice as fast as the real one. Now it is 2.5 to 6 times as fast while there is sound.

## Where this may fail

- **A curve may not be enough.** Some types may remember the sound before, as real tape and transformers do.
  Then what comes out depends on more than the sample that goes in. The transformer needed such a model already.
- **Filters may move with drive.** Force's don't, between two drives. Tape's and tube's aren't checked.
- **Knobs may work on each other.** Two knobs that change one shape need a grid of both. Three are too many to measure.
- **The real one isn't always the same.** Played twice in a row, the crash differed from itself by about -12 dB.
  Freshly opened, it gave the same sound each time. So every comparison has to start fresh.
- **It may change.** An update of COLDFIRE can change its sound. Our numbers would still copy the old one.
- **Its license isn't checked.** We only measured sound in and sound out, and never opened its files. Somebody should
  read what the license says about that, before others get this as a device. It also needs a name of its own.
- **It may not be worth it.** Our copy saves time on every render, but the real one works today. The first step
  may show that most types need a grid. Then fitting new settings one at a time may be cheaper.

## Glossary

- **Blind test:** listening without being told which sound is which.
- **Curve:** what comes out for each size of sample that goes in.
- **dB (decibel):** says how much louder or quieter. 6 dB is about twice, 20 dB is ten times.
- **Drive:** the knob that makes a distortion stronger.
- **Fit:** finding the numbers that bring our sound closest to the real one.
- **Folder (wavefolder):** a distortion that bends a loud wave back down, not cutting it off.
- **Left:** what remains when our sound is taken away from the real one.
- **Octave:** a doubling of the frequency.
- **Rectifier:** a distortion that turns the lower half of a wave upwards.
- **Slope:** how fast the output grows when the input grows.
- **Transformer:** here, a model of the part in old audio gear that distorts loud lows.
- **Type:** one of COLDFIRE's 11 kinds of distortion.
- **Waveshaper:** a distortion that is nothing but a curve.
