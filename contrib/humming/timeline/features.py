"""The humming design's measurements, applied to a clip on the timeline instead of a hummed take.

The transcriber (`../transcriber/INVENTORY.md`) estimates timing, pitch, notes, tempo and key, each from two sources
where it can. A clip played live and bounced to audio needs the same facts before and after any tool changes it
(Live's warp markers, a formant-keeping pitch shift, a resample), so every transform is judged by these numbers and
never by the tool that made it.

`measure(y, sr, bpm)` gives one `Facts`:

- timing (INVENTORY 1.2, 3.1): note starts from two detectors (spectral flux and the voicing track), each start's
  distance to the nearest grid step, and the grid's phase (where bar 1 falls) fitted to the starts;
- pitch (2.1-2.3): pYIN f0, the tuning offset of the whole clip, each note's median pitch and its cents off the
  nearest semitone;
- notes (3.2): voiced runs split where the pitch jumps;
- tempo (4.1): the beat tracker's tempo, to compare with the grid's;
- key (4.3): Krumhansl-Kessler profiles over the notes' pitch classes, weighted by length;
- timbre and pitch classes: the mean MFCC envelope and CQT chroma of the frames with sound (fingerprints a time or
  pitch change should keep).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import librosa
import numpy as np

SR = 22050
HOP = 256
STEP = 4  # grid steps per beat: sixteenths
NOTE_SPLIT_ST = 0.6  # a pitch jump this large inside a voiced run starts a new note
MIN_NOTE_S = 0.06

MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


@dataclass
class Note:
    start: float  # seconds
    end: float
    midi: float  # median pitch, fractional
    cents: float  # off the nearest semitone, after the clip's tuning offset


@dataclass
class Facts:
    seconds: float
    bpm: float
    grid_phase: float  # seconds: where the grid's step 0 falls, fitted to the starts
    starts: list[float]  # spectral-flux note starts, seconds
    voicing_starts: list[float]  # the second source: where voiced runs begin
    start_dev_ms: list[float]  # each start to the nearest grid step
    tempo_tracked: float
    tuning_cents: float
    notes: list[Note] = field(default_factory=list)
    key: str = ""
    key_strength: float = 0.0
    timbre: list[float] = field(default_factory=list)  # mean MFCC 1-13 over the frames with sound
    chroma: list[float] = field(default_factory=list)  # pitch-class profile (CQT chroma, mean over frames with sound)
    voiced_share: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    # summaries a validator reads
    def timing_error_ms(self) -> dict[str, float]:
        d = np.abs(np.array(self.start_dev_ms)) if self.start_dev_ms else np.zeros(1)
        return {"mean": float(d.mean()), "p90": float(np.percentile(d, 90)), "n": len(self.start_dev_ms)}

    def pitch_error_cents(self) -> dict[str, float]:
        c = np.abs(np.array([n.cents for n in self.notes])) if self.notes else np.zeros(1)
        return {"mean": float(c.mean()), "p90": float(np.percentile(c, 90)), "n": len(self.notes)}

    def semitones(self) -> list[int]:
        return [round(n.midi - self.tuning_cents / 100) for n in self.notes]


def load(path: str, sr: int = SR) -> np.ndarray:
    y, _ = librosa.load(path, sr=sr, mono=True)
    return y


def flux_starts(y: np.ndarray, sr: int) -> np.ndarray:
    hop = HOP // 2  # 5.8 ms frames at 22.05 kHz: the timing checks need finer than the pitch track
    env = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    on = librosa.onset.onset_detect(onset_envelope=env, sr=sr, hop_length=hop, backtrack=True, units="time")
    return np.asarray(on, dtype=float)


def grid_fit(starts: np.ndarray, bpm: float) -> tuple[float, np.ndarray]:
    """The grid phase (seconds) that best fits the starts, and each start's signed distance to its step (ms). The
    phase is the circular mean of the starts' positions within a step (INVENTORY 1.2: the asynchrony is a
    distribution, not a constant, so the fit is a mean, not a best-case alignment)."""
    step = 60.0 / bpm / STEP
    if len(starts) == 0:
        return 0.0, np.zeros(0)
    ang = 2 * np.pi * (starts % step) / step
    phase = (np.angle(np.mean(np.exp(1j * ang))) % (2 * np.pi)) / (2 * np.pi) * step
    rel = (starts - phase) / step
    dev = (rel - np.round(rel)) * step * 1000.0
    return float(phase), dev


def pitch_track(y: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    f0, voiced, _ = librosa.pyin(
        y,
        fmin=librosa.note_to_hz("C1"),
        fmax=librosa.note_to_hz("C7"),
        sr=sr,
        hop_length=HOP,
        frame_length=2048,
        resolution=0.02,
    )
    times = librosa.times_like(f0, sr=sr, hop_length=HOP)
    midi = librosa.hz_to_midi(np.where(voiced, f0, np.nan))
    return times, midi, voiced


def notes_of(times: np.ndarray, midi: np.ndarray, voiced: np.ndarray, tuning: float) -> list[Note]:
    out: list[Note] = []
    k = 0
    n = len(midi)
    while k < n:
        if not voiced[k] or np.isnan(midi[k]):
            k += 1
            continue
        j = k + 1
        while j < n and voiced[j] and not np.isnan(midi[j]) and abs(midi[j] - np.nanmedian(midi[k:j])) < NOTE_SPLIT_ST:
            j += 1
        if times[min(j, n - 1)] - times[k] >= MIN_NOTE_S:
            m = float(np.nanmedian(midi[k:j]))
            t = m - tuning / 100.0
            out.append(Note(float(times[k]), float(times[min(j, n - 1)]), m, float((t - round(t)) * 100.0)))
        k = j
    return out


def key_of(notes: list[Note]) -> tuple[str, float]:
    if not notes:
        return "", 0.0
    hist = np.zeros(12)
    for nt in notes:
        hist[round(nt.midi) % 12] += nt.end - nt.start
    best = ("", -2.0)
    for tonic in range(12):
        for prof, mode in ((MAJOR, "major"), (MINOR, "minor")):
            r = float(np.corrcoef(hist, np.roll(prof, tonic))[0, 1])
            if r > best[1]:
                best = (f"{NAMES[tonic]} {mode}", r)
    return best


def measure(y: np.ndarray, sr: int, bpm: float) -> Facts:
    starts = flux_starts(y, sr)
    phase, dev = grid_fit(starts, bpm)
    times, midi, voiced = pitch_track(y, sr)
    vm = midi[voiced & ~np.isnan(midi)]
    tuning = float(np.median((vm - np.round(vm)) * 100.0)) if len(vm) else 0.0
    notes = notes_of(times, midi, voiced, tuning)
    vstarts = [nt.start for nt in notes]
    tempo = float(np.atleast_1d(librosa.beat.beat_track(y=y, sr=sr, hop_length=HOP, start_bpm=bpm)[0])[0])
    key, strength = key_of(notes)
    mf = librosa.feature.mfcc(y=y, sr=sr, n_mfcc=14, hop_length=HOP)[1:]
    rms = librosa.feature.rms(y=y, hop_length=HOP)[0][: mf.shape[1]]
    loud = rms > rms.max() * 10 ** (-40 / 20) if rms.size and rms.max() > 0 else np.ones(mf.shape[1], bool)
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=HOP, tuning=tuning / 100.0)
    cl = loud[: chroma.shape[1]] if loud[: chroma.shape[1]].any() else np.ones(chroma.shape[1], bool)
    return Facts(
        seconds=len(y) / sr,
        bpm=bpm,
        grid_phase=phase,
        starts=[round(float(s), 4) for s in starts],
        voicing_starts=[round(s, 4) for s in vstarts],
        start_dev_ms=[round(float(d), 2) for d in dev],
        tempo_tracked=tempo,
        tuning_cents=tuning,
        notes=notes,
        key=key,
        key_strength=strength,
        timbre=[float(v) for v in mf[:, loud].mean(axis=1)] if loud.any() else [0.0] * 13,
        chroma=[float(v) for v in chroma[:, cl].mean(axis=1)],
        voiced_share=float(voiced.mean()),
    )
