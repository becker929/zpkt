"""A take played live: where its notes start, its tempo by more than one source, the plan that puts it on the
song's grid, and the judge of what a tool made of it.

The facts come from the humming design (contrib/humming/transcriber/INVENTORY.md): timing, tempo and key, each
from two sources where it can, and the producer asked when they disagree. A transform is judged by these numbers,
never by the tool that made it (contrib/humming/timeline/README.md has the spike behind the choices).

- `measure(y, sr)`: note starts (spectral flux, backtracked, 5.8 ms frames), the tracked tempo, the key (Krumhansl
  profiles over chroma), and a timbre fingerprint (MFCC) and pitch-class profile (chroma) of the frames with sound.
- `tempo_of(y, sr, song_bpm, ...)`: the take's tempo. Three readings: the beat tracker, the tempogram, and the
  take's length (a whole number of bars at the song's tempo). The tracker and the tempogram both read the onset
  envelope, so they count as one source; the length is the second, and a warp the clip has already (`warped`) is
  another: it is kept when the beats agree with it and asked about when not. The producer's word (`said`) beats
  all.
- `plan(...)`: anchors (source seconds, song beat): each note start, read off the take's beats, at the song's
  nearest sixteenth ("quantize"), or each of the take's beats on the song's beat ("tempo": the feel inside a beat
  kept). `warp_markers` turns a plan into Live warp markers for a clip that stays where it is.
- `judge(before, after, ...)`: did the notes land where the plan put them (each anchor's sound found again
  by matching, the nearest detected start as a second reading), and are the notes, the key and the timbre what
  they were. Timbre is compared note by note (the 80 ms after each anchor, before and after), since a
  whole-clip mean moves when gaps and tails change length.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import librosa
import numpy as np

SR = 22050
HOP = 256
STEP = 4  # grid steps per beat: sixteenths
AGREE_PCT = 2.0  # two tempo readings agree within this
LENGTH_TOL_S = 0.010  # a take is "a whole number of bars" when it is within this of one
MIN_GAP_S = 0.07  # anchors closer than this are dropped: the stretch between them would be wild
MAX_RATIO = 2.5  # no segment is stretched or squeezed more than this
NOTE_S = 0.08  # the window after an anchor that timbre is compared over
MATCH_S = 0.08  # the sound after an anchor that is looked for after the change
SEARCH_S = 0.4  # how far from its planned place it is looked for
SURE = 0.5  # a match at least this good counts
TIE = 0.95  # matches this close to the best are as good as it

LIMITS = {"landed_ms": 12.0, "landed_within_ms": 25.0, "chroma": 0.985, "timbre": 12.0, "cents": 8.0}
TUNE_AGREE_CENTS = 5.0  # two tuning readings agree within this
TUNE_MIN_CENTS = 5.0  # a take closer than this to the semitones is left as it is

MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]

Plan = list[tuple[float, float]]  # (source seconds, song beat), increasing in both


@dataclass
class Facts:
    seconds: float
    starts: list[float]  # note starts, seconds
    tempo: float  # the beat tracker's
    key: str
    key_strength: float
    timbre: list[float] = field(default_factory=list)  # mean MFCC 1-13 over the frames with sound
    chroma: list[float] = field(default_factory=list)  # mean chroma over the frames with sound


@dataclass
class Tempo:
    bpm: float | None  # None: the sources disagree, ask the producer
    readings: dict[str, float | None]
    source: str  # "said", "length", "onsets" or "" (none)
    why: str  # one sentence, for the card or the question


def load(path: str, offset: float = 0.0, duration: float | None = None, sr: int = SR) -> np.ndarray:
    y, _ = librosa.load(path, sr=sr, mono=True, offset=offset, duration=duration)
    return y


def note_starts(y: np.ndarray, sr: int) -> np.ndarray:
    hop = HOP // 2
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    on = librosa.onset.onset_detect(onset_envelope=env, sr=sr, hop_length=hop, backtrack=True, units="time")
    return np.asarray(on, dtype=float)


def key_of(chroma: np.ndarray) -> tuple[str, float]:
    if not np.any(chroma):
        return "", 0.0
    best = ("", -2.0)
    for tonic in range(12):
        for prof, mode in ((MAJOR, "major"), (MINOR, "minor")):
            r = float(np.corrcoef(chroma, np.roll(prof, tonic))[0, 1])
            if r > best[1]:
                best = (f"{NAMES[tonic]} {mode}", r)
    return best


def _loud(y: np.ndarray, frames: int) -> np.ndarray:
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0][:frames]
    if not rms.size or rms.max() <= 0:
        return np.ones(frames, bool)
    loud = rms > rms.max() * 10 ** (-40 / 20)
    return np.pad(loud, (0, frames - len(loud))) if len(loud) < frames else loud


def measure(y: np.ndarray, sr: int) -> Facts:
    tempo = float(np.atleast_1d(librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP)[0])[0])
    mf = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=14, hop_length=HOP)[1:]
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=HOP)
    loud = _loud(y, mf.shape[1])
    cl = loud[: chroma.shape[1]] if loud[: chroma.shape[1]].any() else np.ones(chroma.shape[1], bool)
    profile = chroma[:, cl].mean(axis=1)
    key, strength = key_of(profile)
    return Facts(
        seconds=len(y) / sr,
        starts=[round(float(s), 4) for s in note_starts(y, sr)],
        tempo=tempo,
        key=key,
        key_strength=strength,
        timbre=[float(v) for v in mf[:, loud].mean(axis=1)] if loud.any() else [0.0] * 13,
        chroma=[float(v) for v in profile],
    )


# ---- tempo -------------------------------------------------------------------------------------------------------


def near_song(bpm: float, song_bpm: float) -> float:
    """The reading at half, itself or double: whichever is nearest the song's tempo (trackers lock an octave off)."""
    return min((bpm * k for k in (0.5, 1.0, 2.0)), key=lambda b: abs(b - song_bpm))


def agree(a: float, b: float) -> bool:
    return abs(a - b) / b * 100.0 <= AGREE_PCT


def length_bpm(seconds: float, song_bpm: float, beats_per_bar: float) -> float | None:
    bar_s = beats_per_bar * 60.0 / song_bpm
    bars = seconds / bar_s
    return song_bpm if bars >= 1 and abs(bars - round(bars)) * bar_s <= LENGTH_TOL_S else None


def tempo_of(
    y: np.ndarray,
    sr: int,
    song_bpm: float,
    beats_per_bar: float,
    said: float | None = None,
    warped: float | None = None,
) -> Tempo:
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=HOP)
    tracker = float(np.atleast_1d(librosa.beat.beat_track(onset_envelope=env, sr=sr, hop_length=HOP)[0])[0])
    gram = float(
        np.atleast_1d(librosa.feature.tempo(onset_envelope=env, sr=sr, hop_length=HOP, aggregate=np.median))[0]
    )
    length = length_bpm(len(y) / sr, song_bpm, beats_per_bar)
    readings: dict[str, float | None] = {
        "tracker": round(near_song(tracker, song_bpm), 1) if tracker > 0 else None,
        "tempogram": round(near_song(gram, song_bpm), 1) if gram > 0 else None,
        "length": length,
    }
    if warped:
        warped = round(warped, 1)
        readings["warped"] = warped
    if said:
        return Tempo(said, readings, "said", f"its tempo is {said:g} BPM, as you said")
    heard = [v for k, v in readings.items() if k in ("tracker", "tempogram") and v]
    if warped and length is None:
        # the clip is warped as a sound of some tempo already: someone chose it, or Live guessed it. Kept when the
        # beats agree; asked about when they do not, never overruled
        if any(agree(h, warped) for h in heard):
            return Tempo(warped, readings, "warped", f"its beats agree with its warp: {warped:g} BPM")
        return Tempo(
            None,
            readings,
            "",
            f"it is warped as a sound of {warped:g} BPM, but its beats sound like "
            f"{' or '.join(f'{h:g}' for h in sorted(set(heard)))} BPM",
        )
    if length is not None:
        if any(agree(h, length) for h in heard):
            return Tempo(length, readings, "length", f"its length and its beats agree: {length:g} BPM")
        return Tempo(
            None,
            readings,
            "",
            f"its length says {length:g} BPM (a whole number of bars), but its beats sound like "
            f"{' or '.join(f'{h:g}' for h in sorted(set(heard)))} BPM",
        )
    if len(heard) == 2 and agree(heard[0], heard[1]):
        return Tempo(heard[0], readings, "onsets", f"its beats read {heard[0]:g} BPM by two methods")
    shown = " and ".join(f"{h:g}" for h in heard) or "nothing"
    return Tempo(None, readings, "", f"its beats read {shown} BPM: no two readings agree")


def take_beats(y: np.ndarray, sr: int, tempo: Tempo) -> list[tuple[float, float]]:
    """(seconds, take beat): a straight grid from sample 0 when the length set the tempo (the take was cut on a
    bar), else the beats tracked at the take's tempo."""
    assert tempo.bpm is not None
    spb = 60.0 / tempo.bpm
    if tempo.source == "length":
        return [(k * spb, float(k)) for k in range(int(len(y) / sr / spb) + 1)]
    _, beats = librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP, bpm=tempo.bpm, units="time")
    beats = np.asarray(beats, dtype=float)
    if len(beats) < 2:
        return [(k * spb, float(k)) for k in range(int(len(y) / sr / spb) + 1)]
    return [(float(t), float(k)) for k, t in enumerate(beats)]


@dataclass
class Tuning:
    cents: float | None  # how far the take sits from equal-tempered semitones; None: the readings disagree
    readings: dict[str, float]
    why: str


def spectrum_tuning(y: np.ndarray, sr: int) -> float:
    return float(librosa.estimate_tuning(y=y, sr=sr, resolution=0.01)) * 100.0


def tuning_of(y: np.ndarray, sr: int) -> Tuning:
    """The take's tuning, by two sources: the median offset of pYIN's pitch track (the notes) and the spectrum's
    peaks (librosa.estimate_tuning). A voice's glides and a noise's peaks pull them apart: then None."""
    f0, voiced, _ = librosa.pyin(y, fmin=40.0, fmax=2000.0, sr=sr, hop_length=HOP, frame_length=2048, resolution=0.02)
    midi = librosa.hz_to_midi(f0[voiced & ~np.isnan(f0)]) if np.any(voiced) else np.zeros(0)
    readings = {"spectrum": round(spectrum_tuning(y, sr), 1)}
    if len(midi) >= 20:
        readings["notes"] = round(float(np.median((midi - np.round(midi)) * 100.0)), 1)
    if "notes" not in readings:
        return Tuning(
            None, readings, f"it has too few clear notes to say (the spectrum reads {readings['spectrum']:+g} cents)"
        )
    a, b = readings["notes"], readings["spectrum"]
    if abs(a - b) > TUNE_AGREE_CENTS:
        return Tuning(None, readings, f"its notes read {a:+g} cents and its spectrum {b:+g}: they disagree")
    cents = round((a + b) / 2, 1)
    return Tuning(cents, readings, f"it sits {cents:+g} cents off the semitones (notes and spectrum agree)")


# ---- the plan ----------------------------------------------------------------------------------------------------


def _beat_at(s: float, beats: list[tuple[float, float]]) -> float:
    src = np.array([t for t, _ in beats])
    dst = np.array([b for _, b in beats])
    if s < src[0]:
        return float(dst[0] + (s - src[0]) * (dst[1] - dst[0]) / (src[1] - src[0]))
    if s > src[-1]:
        return float(dst[-1] + (s - src[-1]) * (dst[-1] - dst[-2]) / (src[-1] - src[-2]))
    return float(np.interp(s, src, dst))


def clean(pairs: Plan, bpm: float) -> Plan:
    """Drop anchors that go backwards, sit too close, or would ask for a stretch beyond MAX_RATIO."""
    out: Plan = []
    for s, b in pairs:
        if out:
            ds, db = s - out[-1][0], (b - out[-1][1]) * 60.0 / bpm
            if ds < MIN_GAP_S or db <= 0 or not (1 / MAX_RATIO <= ds / db <= MAX_RATIO):
                continue
        out.append((s, b))
    return out


def plan(
    starts: list[float],
    beats: list[tuple[float, float]],
    song_bpm: float,
    start_time: float,
    src_start: float = 0.0,
    mode: str = "quantize",
) -> Plan:
    """Anchors (source seconds, song beat) for a clip that starts at song beat `start_time` on source second
    `src_start`: from there the take's beats are song beats. "quantize": each note start to the nearest sixteenth
    (two on one sixteenth keep the nearer). "tempo": each tracked beat to the nearest whole beat."""
    if len(beats) < 2:
        return []
    base = start_time - _beat_at(src_start, beats)
    if mode == "tempo":
        best: dict[int, tuple[float, float]] = {}
        for s, b in beats:
            if s >= src_start:
                k = round(base + b)
                err = abs(base + b - k)
                if k not in best or err < best[k][1]:
                    best[k] = (s, err)
        return clean(sorted((s, float(k)) for k, (s, _) in best.items()), song_bpm)
    chosen: dict[int, tuple[float, float]] = {}
    for s in starts:
        if s < src_start:
            continue
        b = base + _beat_at(s, beats)
        k = round(b * STEP)
        err = abs(b * STEP - k)
        if k not in chosen or err < chosen[k][1]:
            chosen[k] = (s, err)
    return clean(sorted((s, k / STEP) for k, (s, _) in chosen.items()), song_bpm)


def warp_markers(
    anchors: Plan, start_time: float, start_marker: float, src_start: float, first_sample: float = 0.0
) -> list[tuple[float, float]]:
    """Live warp markers (source seconds, clip beat) for a clip that stays where it is. It starts at arrangement
    beat `start_time` on clip beat `start_marker`, so arrangement beat A plays clip beat start_marker + A -
    start_time. The list begins with the clip's first marker (at `first_sample`, which Live keeps: it is moved, not
    added). The clip's start keeps playing source second `src_start` when the first anchor is far enough from it
    (MIN_GAP_S); otherwise the audio before the first anchor takes the first segment's pace."""
    if len(anchors) < 2:
        return []
    clip = [(s, start_marker + a - start_time) for s, a in anchors if s > first_sample + 1e-3]
    if len(clip) < 2:
        return []
    (s0, c0), (s1, c1) = clip[0], clip[1]
    if s0 - src_start >= MIN_GAP_S and src_start >= first_sample:
        pin, slope = (src_start, start_marker), (c0 - start_marker) / (s0 - src_start)
        if not (1 / MAX_RATIO <= slope / ((c1 - c0) / (s1 - s0)) <= MAX_RATIO):
            pin, slope = (s0, c0), (c1 - c0) / (s1 - s0)
    else:
        pin, slope = (s0, c0), (c1 - c0) / (s1 - s0)
    head = [] if abs(pin[0] - s0) < 1e-9 else [pin]
    first = (first_sample, pin[1] - (pin[0] - first_sample) * slope)
    if head and abs(head[0][0] - first_sample) < 1e-3:
        first, head = (first_sample, head[0][1]), []
    return [(round(s, 6), round(c, 6)) for s, c in [first, *head, *clip]]


# ---- the judge ---------------------------------------------------------------------------------------------------


def landed(after: Facts, expected: list[float], window_s: float = 0.06) -> tuple[float, float]:
    """For each anchor's expected time in the output, the nearest note start found there: (mean |error| ms over the
    anchors found, share found within the window)."""
    got = np.asarray(after.starts, dtype=float)
    if not expected or not len(got):
        return 0.0, 0.0
    errs = [abs(float(got[np.argmin(np.abs(got - e))] - e)) for e in expected]
    near = [e for e in errs if e <= window_s]
    return (1000.0 * float(np.mean(near)) if near else 0.0), len(near) / len(expected)


def moved_to(
    y_before: np.ndarray, from_s: list[float], y_after: np.ndarray, to_s: list[float], sr: int
) -> list[tuple[float, float]]:
    """Where each anchor's sound went: the MATCH_S of the before audio from each anchor, found in the after audio
    within SEARCH_S of where the plan put it. (signed error seconds, match 0 to 1) per anchor; quiet anchors are
    left out. A note's own sound, not a detector's guess of its start: busy chords smear onsets, not this."""
    w, r = int(MATCH_S * sr), int(SEARCH_S * sr)
    out = []
    for f, t in zip(from_s, to_s, strict=True):
        a = round(f * sr)
        seg = y_before[a : a + w]
        lo = max(0, round(t * sr) - r)
        win = y_after[lo : round(t * sr) + r + w]
        if len(seg) < w or len(win) < w or float(np.std(seg)) < 1e-4:
            continue
        seg = seg - seg.mean()
        cc = np.correlate(win - win.mean(), seg, "valid")
        energy = np.sqrt(np.convolve(win**2, np.ones(w), "valid"))[: len(cc)]
        score = cc / (np.linalg.norm(seg) * energy + 1e-9)
        # a repeated note matches as well one step away: of the near-best matches, the one nearest the plan
        near = np.flatnonzero(score >= TIE * float(score.max()))
        j = int(near[np.argmin(np.abs(lo + near - t * sr))])
        out.append(((lo + j) / sr - t, float(score[j])))
    return out


def note_timbre(y: np.ndarray, sr: int, times: list[float]) -> np.ndarray:
    """MFCC 1-13 over the NOTE_S after each time: one row per time."""
    n = int(NOTE_S * sr)
    rows = []
    for t in times:
        a = round(t * sr)
        seg = y[a : a + n]
        if len(seg) < n // 2:
            rows.append(np.full(13, np.nan))
            continue
        rows.append(librosa.feature.mfcc(y=seg, sr=sr, n_mfcc=14, hop_length=HOP // 2, n_fft=512)[1:].mean(axis=1))
    return np.array(rows) if rows else np.zeros((0, 13))


def grid_ms(starts: list[float], step_s: float, phase_s: float = 0.0) -> float:
    """Mean |distance| of the starts to the nearest grid step, ms (random starts: a quarter of a step)."""
    if not starts:
        return 0.0
    rel = (np.asarray(starts, dtype=float) - phase_s) / step_s
    return round(float(np.mean(np.abs(rel - np.round(rel)))) * step_s * 1000.0, 1)


def judge(
    before: Facts,
    after: Facts,
    y_before: np.ndarray,
    y_after: np.ndarray,
    sr: int,
    from_s: list[float],
    to_s: list[float],
    step_s: float | None = None,
    phase_s: float = 0.0,
    tuned: bool = False,
) -> dict[str, Any]:
    """`from_s` are the anchors' times in the before audio, `to_s` where the plan put them in the after audio.
    With `step_s` (a sixteenth of the song, seconds) and `phase_s` (where a sixteenth falls in both files), also
    how far all the detected starts sit from the grid, before and after."""
    onset_ms, onset_share = landed(after, to_s)
    sure = [abs(e) * 1000 for e, m in moved_to(y_before, from_s, y_after, to_s, sr) if m >= SURE]
    land_ms = float(np.median(sure)) if sure else 0.0
    share = float(np.mean([e <= LIMITS["landed_within_ms"] for e in sure])) if sure else 0.0
    ca, cb = np.array(before.chroma), np.array(after.chroma)
    chroma = float(ca @ cb / (np.linalg.norm(ca) * np.linalg.norm(cb) + 1e-12))
    ta, tb = note_timbre(y_before, sr, from_s), note_timbre(y_after, sr, to_s)
    ok = ~(np.isnan(ta).any(axis=1) | np.isnan(tb).any(axis=1)) if len(ta) else np.zeros(0, bool)
    timbre = float(np.median(np.linalg.norm(ta[ok] - tb[ok], axis=1))) if ok.any() else 0.0
    out: dict[str, Any] = {
        "landed_ms": round(land_ms, 1),  # median |error| of the sure matches
        "landed_share": round(share, 2),  # of the sure matches, within LIMITS["landed_within_ms"]
        "matched": len(sure),
        "onsets_ms": round(onset_ms, 1),  # the second reading: the nearest detected start
        "onsets_share": round(onset_share, 2),
        **(
            {"grid_ms": [grid_ms(before.starts, step_s, phase_s), grid_ms(after.starts, step_s, phase_s)]}
            if step_s
            else {}
        ),
        "chroma": round(chroma, 3),
        "key": [before.key, after.key],
        "timbre": round(timbre, 1),
        "tuning": [round(spectrum_tuning(y_before, sr), 1), round(spectrum_tuning(y_after, sr), 1)],
    }
    out["pass"] = {
        "landed": bool(sure) and land_ms <= LIMITS["landed_ms"],
        "notes_kept": chroma >= LIMITS["chroma"],
        "key_kept": before.key == after.key or before.key_strength < 0.7,
        "timbre_kept": timbre <= LIMITS["timbre"],
        "in_tune": abs(out["tuning"][1]) <= LIMITS["cents"] if tuned else None,
    }
    return out
