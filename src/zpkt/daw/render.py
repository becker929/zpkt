"""Render a project: a graph of small jobs, each named by a fingerprint of everything that made it, run in parallel.

    result = render.Render(project, start=0, end=64).run(["Main"])        # {"files": {"Main": Path}, "jobs": ..., ...}

Every signal in the song is one job: a track's own clips, the sum of what plays into a track, a stage of its chain
(ours, in a worker process; or Live's, patched out), its fader. A job's fingerprint is made from its settings and
its inputs' fingerprints, never from audio, so the whole graph is known before anything runs, and a job whose file
is already in the cache is not run again: after an edit only what the edit reaches is rendered.

Jobs that are ours run as soon as their inputs are there, as many at once as there are workers. Jobs for Live wait
until nothing else can run, then go to Live together as one patch set and one export (`live`, a zpkt.daw.livepatch
door; without one the render stops there and says what it needs). Audio in the cache is float32 stereo at the
render's rate, as .npy.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from itertools import pairwise
from pathlib import Path
from typing import Any, Protocol, cast

import numpy as np

from zpkt.daw import drumrack, host, importer, kept, lacks, native, places, plan, turns, wav, workers
from zpkt.daw.jobs import Heard, Job, LiveJob, OursJob, Owner, Stage
from zpkt.daw.model import AudioClip, Clip, Device, Key, Project, ProjectError, Track, fingerprint

RATE = 44100
MIXER_FLAGS = (
    "mixer automation",
    "track delay",
    "frozen",
    "clip envelopes",
)  # what makes a track one stem of Live's, fader and all
LIGHT = ("clips", "mix", "fader", "refader", "late", "send")  # jobs that are arithmetic on files we have
POST_MIXER_TAPS = ("TrackOut", "PostMixerOut")  # a key taken after the keying track's fader
ENGINE = 10  # raise it when the renderer's own sound changes: every cached file made before is then left behind
# Every job renders this many beats past the range asked for, and what goes out is cut to the range. A device of
# Live's that looks ahead (an oversampled Saturator, a Limiter, a compressor) hears what comes after the range
# when Live exports the song; with a file that stops at the range's end it heard nothing there, and the last
# samples came out different (-80 dB over a whole song from a warm cache, -63 dB over 16 bars from its middle).
# A beat is far more than any look-ahead and keeps the range on the grid the export dialog's fields can say.
TAIL_BEATS = 1.0
WHOLE_MAX_S = 900.0  # a set longer than this is no song (a collage of raw takes): its ranges are rendered alone


def _ranged(answer: dict[str, Any], rate: int) -> str:
    """What a run of only the changed stretch did, as a line for the log."""
    r = answer["range"]
    if not r["last"]:
        return "the same sound as before"

    def db(gap: float) -> str:
        return "the same samples" if gap <= 0 else f"{20 * np.log10(gap):.0f} dB"

    head = f"{r['run_in']} s of run-in, meets the old sound before the change to {db(r['head'])}"
    return (
        f"only {r['first'] / rate:.1f} to {r['last'] / rate:.1f} s of the song run again "
        f"({head if r['first'] else 'from the start as a whole run would'}; {r['tail']} s of tail, meets the old "
        f"sound after the change to {db(r['end'])})"
    )


class NeedsLive(RuntimeError):
    """The render reached stages that the renderer cannot run, and has no door to Live. It says which devices they are."""

    def __init__(self, jobs: list[LiveJob], project: Project) -> None:
        self.missing = lacks.missing(project, jobs)
        super().__init__(lacks.said(self.missing))
        self.jobs = jobs


class LiveDoor(Protocol):
    def close(self) -> None:
        """The waves are over: put Live back as it was."""
        ...

    def run(self, jobs: list[LiveJob], render: Render) -> None:
        """Render every job's audio to render.path(job["fp"])."""
        ...


SLOT_RUNS = 4  # how many earlier runs of a plug-in chain are remembered as starting points for a changed stretch
HELD_BYTES = 1 << 30  # audio made but not yet written to the cache: more than this is written at once
EDGE_FADE_S = 0.004  # Live's default fade at a clip's edge
EDGE_STEP = 32  # Live works the fade out every 32 samples and draws straight lines between


def arithmetic_device(device: Device) -> bool:
    """Is this a device of Live's that the renderer has its own version of (zpkt.daw.native)?"""
    return device["kind"] == "live" and device.get("native") is not None


def arithmetic(job: OursJob) -> bool:
    """Is this stage of ours nothing but Live's devices in the renderer's own version? Then no plug-in has to be
    opened for it and it is worked out here, not in a worker of its own."""
    devices = job["devices"]
    return bool(devices) and all(arithmetic_device(d) for d in devices)


def kept_open(ran: Sequence[dict[str, Any]], rate: int) -> str:
    """What plug-ins that were kept open (zpkt.daw.kept) had to render of the song, for the log."""

    def each(rows: Sequence[dict[str, Any]]) -> Iterator[dict[str, Any]]:
        for row in rows:
            yield row
            yield from each(row.get("inside") or [])

    parts = [
        f"{row['name']} {(did['to'] - did['from'] - did.get('rested', 0)) / rate:.0f} s of song in {did['seconds']:.2f} s"
        + (f", {did['stretches']} stretches" if did["stretches"] > 1 else "")
        + (f" ({did['forks']})" if did.get("forks") else "")
        + (f", joined at {did['seam_db']:.0f} dB" if did.get("seam_db", -400) > -400 else "")
        for row in each(ran)
        if (did := row.get("kept"))
    ]
    return f"; kept open, rendered: {'; '.join(parts)}" if parts else ""


def same(thing: Track | Device) -> str:
    """What stands for a track or a device in a fingerprint: its XML, less what Live changes on every save."""
    return str(thing.get("print") or thing["xml"])


def beats_to_frames(beats: float, tempo: float, rate: int) -> int:
    return round(beats * 60.0 / tempo * rate)


def clip_frame(beats: float, tempo: float, rate: int) -> int:
    """The frame a clip edge at `beats` falls on: Live starts on the first whole sample at or after the beat."""
    return int(np.ceil(beats * 60.0 / tempo * rate - 1e-6))


def fade_curve(length: int) -> np.ndarray:
    """A fade-in of Live's over `length` samples, sample by sample: a smoothstep, exact at every 32nd sample with
    straight lines between (measured from Live's own export of a constant signal, 44.1 kHz, Live 12.4)."""
    knots = np.append(np.arange(0, length, EDGE_STEP), length)
    u = knots / max(length, 1)
    return np.interp(np.arange(length), knots, 3 * u**2 - 2 * u**3).astype(np.float32)


def edge_fade(rate: int) -> np.ndarray:
    """Live's default fade-in at a clip edge: 4 ms."""
    return fade_curve(int(EDGE_FADE_S * rate))


def drawn_fade(seconds: float, rate: int) -> np.ndarray:
    """A fade a person drew on a clip (its length is stored in seconds): the same curve as the default edge, over
    the whole samples in its length (13.333 ms at 44.1 kHz is 587.99 samples: 587). A length of a whole number of
    samples is not ours: Live makes 4409 of 0.1 s and 882 of 0.02 s (`importer.whole_samples`)."""
    return fade_curve(int(seconds * rate))


def pan_gains(pan: float) -> tuple[float, float]:
    """Left and right gain of Live's stereo balance at `pan` (-1 to 1)."""
    side = float(np.sqrt(2.0))  # Live's manual: 0 dB in the middle, +3 dB at either end, sine curves between
    angle = (pan + 1.0) * np.pi / 4.0
    return float(np.cos(angle) * side), float(np.sin(angle) * side)


def read_clip(clip: AudioClip, rate: int) -> np.ndarray:
    """The part of the file a plain clip plays, stereo at `rate`, with the clip's gain."""
    import soundfile as sf

    info = sf.info(clip["file"])
    first = max(0, round(clip["from_s"] * info.samplerate))
    # Up to the last sample that begins before the clip's end: an end between two samples takes the one before it.
    stop = int(np.ceil(clip["to_s"] * info.samplerate - 1e-6))
    last = min(info.frames, stop) if clip["to_s"] > clip["from_s"] else info.frames
    data, _ = sf.read(clip["file"], start=first, stop=last, dtype="float32", always_2d=True)
    data = data.T
    if info.samplerate != rate:
        import soxr

        data = soxr.resample(data.T, info.samplerate, rate, quality="VHQ").T
    if data.shape[0] == 1:
        data = np.repeat(data, 2, axis=0)
    return np.asarray(data[:2] * clip["gain"], dtype=np.float32)


HARD_TAIL_S = 0.001  # a clip with its fades switched off is faded out over this long after its end


def _file_span(file: str, at_s: float, frames: int, rate: int, speed: float = 1.0) -> np.ndarray:
    """`frames` frames at `rate` of what the file holds from `at_s` (which may fall between two samples), run
    through `speed` times as fast; silence where the file has ended."""
    import soundfile as sf
    import soxr

    info = sf.info(file)
    pad = 64  # samples either side, so the resampler and the shift have settled where the span begins
    exact = at_s * info.samplerate
    first = int(np.floor(exact + 1e-9))
    begin = max(0, first - pad)
    stop = min(info.frames, first + int(np.ceil(frames / rate * info.samplerate * speed)) + pad)
    out = np.zeros((2, frames), dtype=np.float32)
    if stop <= begin:
        return out
    data, _ = sf.read(file, start=begin, stop=stop, dtype="float32", always_2d=True)
    ratio = rate / (info.samplerate * speed)
    if abs(ratio - 1.0) > 1e-12:
        data = soxr.resample(data, info.samplerate * speed, rate, quality="VHQ")
    wide = data.T.astype(np.float64)
    skip = (first - begin + exact - first) * ratio
    whole = int(np.floor(skip + 1e-9))
    part = skip - whole
    if part > 1e-6:  # the span begins between two samples: moved by that much, as a phase
        turn = np.exp(2j * np.pi * np.fft.rfftfreq(wide.shape[1]) * part)
        wide = np.fft.irfft(np.fft.rfft(wide, axis=1) * turn, wide.shape[1], axis=1)
    wide = wide[:, whole : whole + frames]
    if wide.shape[0] == 1:
        wide = np.repeat(wide, 2, axis=0)
    out[:, : wide.shape[1]] = wide[:2]
    return out


def onsets(audio: np.ndarray, rate: int) -> list[int]:
    """The frames where a new sound starts in `audio` (always frame 0): where the level jumps by 9 dB over the
    20 ms before it, no closer than 50 ms to the one before."""
    hop = max(1, rate // 200)
    count = audio.shape[1] // hop
    if count < 6:
        return [0]
    level = np.log(np.sqrt(np.mean(audio[:, : count * hop].reshape(2, count, hop) ** 2, axis=(0, 2))) + 1e-6)
    out = [0]
    for i in range(4, count):
        rise = level[i] - level[i - 4 : i].mean()
        if rise > 1.0 and level[i] > -8.0 and (i * hop - out[-1]) > 0.05 * rate:
            part = np.abs(audio[:, i * hop : (i + 1) * hop]).max(axis=0)
            out.append(i * hop + int(np.argmax(part > 0.01 * part.max())))  # where in those 5 ms it begins
    return out


def _sliced(clip: AudioClip, at_s: float, frames: int, rate: int, faster: float) -> np.ndarray:
    """`frames` frames of a clip in Beats mode at another tempo, from `at_s` in its file, the way Beats mode works:
    nothing is stretched. The file is cut where its sounds start, and each piece plays as it is from the moment its
    start falls on at the song's tempo, until the next one (cut short when the song is faster, silence after it
    when slower). A stand-in: Live cuts at its own transients and can loop a piece to fill the gap."""
    need = int(np.ceil(frames * faster)) + rate // 10
    span = _file_span(clip["file"], at_s, need, rate)
    cuts = [*onsets(span, rate), need]
    out = np.zeros((2, frames), dtype=np.float32)
    fade = fade_curve(int(0.002 * rate))
    for begin, end in pairwise(cuts):
        at = round(begin / faster)
        room = min(round(end / faster), frames) - at
        if room <= 0:
            continue
        piece = np.array(span[:, begin : begin + min(room, end - begin)])
        n = min(len(fade), piece.shape[1])
        if end != need and n:  # cut where the next piece starts
            piece[:, piece.shape[1] - n :] *= (1.0 - fade)[len(fade) - n :]
        out[:, at : at + piece.shape[1]] = piece
    return out


def _stretched(clip: AudioClip, at_s: float, frames: int, rate: int, faster: float) -> np.ndarray:
    """`frames` frames of a stretched clip from `at_s` in its file: `faster` times as fast at the clip's pitch,
    by Rubber Band. This is a stand-in for Live's warping (`substitute.applied` asks for it), not a copy of it."""
    import pedalboard

    lead = min(at_s, 0.05)  # a little of what comes before, so the stretcher has settled where the span begins
    need = int(np.ceil((frames / rate + 0.05) * faster * rate)) + int(lead * rate)
    span = _file_span(clip["file"], at_s - lead, need, rate)
    made = pedalboard.time_stretch(
        span, float(rate), stretch_factor=faster, pitch_shift_in_semitones=clip["pitch"], preserve_formants=False
    )
    made = made[:, round(lead / faster * rate) :][:, :frames]
    out = np.zeros((2, frames), dtype=np.float32)
    out[:, : made.shape[1]] = made
    return out


def _waits(clip: AudioClip, at: float) -> float | None:
    """The beat of a warped clip at which its file begins, where the clip begins before it. None: it plays from its first
    beat on. The clip starts at beat `at` of its own."""
    begins = -clip["at_s"] * (clip["bpm"] or 0.0) / 60.0
    return begins if begins > at + 1e-6 else None


def waited(clip: AudioClip) -> bool:
    """Does a pass of this clip begin before its file does? Until 30 December 2026 it was then heard wrong, so what the
    cache has of such a clip is left behind."""
    if not clip.get("warped") or not clip.get("free"):
        return False
    return _waits(clip, clip["from_s"] + (min(clip["rel"], 0.0) if clip["loop"] else 0.0)) is not None


def free_clip(clip: AudioClip, rate: int, tempo: float, frames: int) -> np.ndarray:
    """`frames` frames of a clip the renderer plays without being exact to the sample (`importer`: "free"), from the
    first whole sample at or after its start, with the clip's gain: a clip at another pitch, or a warped one,
    looped or not (stretched only where a stand-in for Live's warping was asked for: "stretch"). The frames past
    the clip's end are what the file holds next."""
    start = clip["start"] * 60.0 / tempo * rate
    late = (clip_frame(clip["start"], tempo, rate) - start) / rate  # seconds of the clip gone at the first sample
    if not clip["warped"]:
        speed = 2.0 ** (clip["pitch"] / 12.0)
        return _file_span(clip["file"], clip["from_s"] + late * speed, frames, rate, speed) * np.float32(clip["gain"])
    beat = 60.0 / tempo
    bpm = clip["bpm"]
    assert bpm is not None  # the importer calls a warped clip free, or stretchable, only when it has one
    faster = tempo / bpm  # seconds of the file in a second of the song: 1 unless the clip is stretched
    out = np.zeros((2, frames), dtype=np.float32)
    at = clip["from_s"] + (clip["rel"] if clip["loop"] else 0.0)  # in the clip's own beats
    gone = 0.0  # seconds of the clip before this pass of its loop; frame f sounds at `late` + f / rate
    frame = 0
    while frame < frames:
        left = (clip["to_s"] - at) * beat if clip["loop"] else float("inf")  # seconds this pass lasts
        until = frames if not clip["loop"] else min(frames, int(np.ceil((gone + left - late) * rate - 1e-6)))
        until = max(until, frame + 1)
        into = late + frame / rate - gone  # the pass has run this long at its first whole sample
        begins = _waits(clip, at + into / beat)
        if begins is not None:  # nothing is heard until the file begins
            frame = min(until, frame + max(0, int(np.ceil(((begins - at) * beat - into) * rate - 1e-6))))
            into = late + frame / rate - gone
        if frame == until:
            gone += left
            at = clip["from_s"]
            continue
        begin = clip["at_s"] + at * 60.0 / bpm + into * faster
        if clip.get("stretch"):
            stand_in = _sliced if clip["mode"] == 0 and clip["pitch"] == 0 else _stretched
            out[:, frame:until] = stand_in(clip, begin, until - frame, rate, faster)
        else:
            out[:, frame:until] = _file_span(clip["file"], begin, until - frame, rate)
        gone += left
        frame, at = until, clip["from_s"]
    return out * np.float32(clip["gain"])


def read_runup(clip: AudioClip, rate: int, frames: int) -> np.ndarray:
    """What the clip's file holds just before the part the clip plays: up to `frames` frames at `rate`, with the
    clip's gain; fewer where the file begins. Live plays it under the end of a clip that this one touches."""
    import soundfile as sf

    info = sf.info(clip["file"])
    first = max(0, round(clip["from_s"] * info.samplerate))
    begin = max(0, first - int(np.ceil(frames * info.samplerate / rate)))
    if begin == first or frames <= 0:
        return np.zeros((2, 0), dtype=np.float32)
    data, _ = sf.read(clip["file"], start=begin, stop=first, dtype="float32", always_2d=True)
    data = data.T
    if info.samplerate != rate:
        import soxr

        data = soxr.resample(data.T, info.samplerate, rate, quality="VHQ").T
    if data.shape[0] == 1:
        data = np.repeat(data, 2, axis=0)
    return np.asarray(data[:2, -frames:] * clip["gain"], dtype=np.float32)


def expand_notes(clips: Sequence[Clip], start: float, end: float) -> list[list[float]]:
    """Every note the MIDI clips play in [start, end), with its beat counted from `start`; loops are played out."""
    out = []
    for clip in clips:
        if clip["kind"] != "midi":
            continue
        loop = clip["loop_end"] - clip["loop_start"]
        length = clip["end"] - clip["start"]
        offset = clip["loop_start"] + clip["start_rel"]  # the clip-time that sounds at the clip's first beat
        rounds = int(np.ceil((length + clip["start_rel"]) / loop)) + 1 if clip["loop_on"] and loop > 0 else 1
        for k in range(rounds):
            for pitch, at, dur, vel in clip["notes"]:
                if clip["loop_on"] and at < clip["loop_start"] and k > 0:
                    continue  # a note before the loop is heard only on the way in, in the first round
                if clip["loop_on"] and at >= clip["loop_end"] and (k > 0 or offset < clip["loop_end"]):
                    continue  # the clip turns back at the loop's end and never gets to it
                song = clip["start"] + (at - offset) + k * loop
                stop = min(song + dur, clip["end"])
                if song < clip["start"] or song >= clip["end"] or song >= end or song < start:
                    continue
                out.append([pitch, song - start, stop - song, vel])
    return sorted(out, key=lambda n: (n[1], n[0]))


def _safe(name: str) -> str:
    """A track's name as a file can have it."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in name)


class Render:
    """One render of a range of a project."""

    def __init__(
        self,
        project: Project,
        start: float = 0.0,
        end: float | None = None,
        *,
        rate: int = RATE,
        workers: int | None = None,
        live: LiveDoor | None = None,
        log: Callable[[str], None] | None = None,
        merge: bool = True,
        salt: str = "",
        tail: float = TAIL_BEATS,
        whole: bool = False,
        ranges: bool = False,
        quick: bool = False,
    ) -> None:
        turns.refuse(project)
        self.project = project
        self.asked_start = float(start)  # where what goes out starts
        self.asked_end = float(end if end is not None else project.end_beat())  # and where it stops
        self.rate = rate
        self.into: Path | None = None  # where files go that are no render of the song's
        self.tempo = project.tempo
        # `whole`: every job is made over the whole song and the range is cut out of it. A job's fingerprint then
        # does not know the range, so what Live made once serves every range until something upstream changes, and
        # a range sounds as it does when the song plays through (its devices have heard what came before; Live's
        # own export of the range alone starts them cold). Not for a set too long to be a song.
        song = max(project.end_beat(), self.asked_end)
        self.whole = whole and song * 60.0 / self.tempo <= WHOLE_MAX_S
        self.start = 0.0 if self.whole else self.asked_start
        self.end = (song if self.whole else self.asked_end) + tail  # where every job stops (TAIL_BEATS)
        self.frames = beats_to_frames(self.end - self.start, self.tempo, rate)
        self.asked_frames = beats_to_frames(self.asked_end - self.asked_start, self.tempo, rate)
        self.offset = clip_frame(self.asked_start, self.tempo, rate) - clip_frame(self.start, self.tempo, rate)
        self.workers = workers or max(2, (os.cpu_count() or 4) - 2)
        self.live = live
        # A plug-in chain that ran before runs only the stretch that changed (zpkt.daw.ranges). `zpkt daw render`
        # asks for it; a check against Live and a lab run every chain whole, so a verdict is about the renderer alone.
        self.ranges = ranges
        # Two ways to render join an edit to the sound of before: the stretch above, and plug-ins that are kept open
        # (zpkt.daw.kept; `quick` asks for them where a process has them). A join is checked only where it is made.
        # So what they make, and what is made of it, is kept under a name of its own (`_near`), and only renders
        # like these take it. Every other one makes it anew: nothing that is finished hangs on a join.
        self.kept = quick
        self.quick = quick or ranges
        self._near: set[str] = set()  # made in this run and not exact
        self.taken: set[str] = set()  # those of `joined` that the plug-ins which are kept open hold as well
        self.joined: set[str] = set()  # whole songs that are the one of before with an edit's stretch in it (`join`)
        self.proven: list[dict[str, Any]] = []  # chains made anew that a quick render had made: how far off it was
        self.crew: Any = None
        self.halted = False
        self.merge = merge  # give Live a trusted plug-in too when it stands between two of Live's stages
        self._from_live: dict[str, bool] = {}
        self._playing: dict[str, list[tuple[int, int]]] = {}
        self.log = log or (lambda _line: None)
        self.jobs: dict[str, Job] = {}
        self._post: dict[int, str | None] = {}
        self._pre: dict[int, str | None] = {}
        self._unmeasured: list[str] = []
        self._base = [ENGINE, self.start, self.end, rate, self.tempo, *([salt] if salt else [])]  # salt: use no cache
        places.move_in(project, self.log)  # once, after the rig named a fast disk
        self.cache = places.cache(project)
        self.cache.mkdir(parents=True, exist_ok=True)
        if not salt:
            places.current(project, self.log)  # a new Live or plug-in: what the old one made is not the song's any more
        self._others: dict[str, Path] | None = None  # the other projects' caches, looked through once (`path`)
        # Audio made in this run is written to the cache behind the render's back (a song-length array takes half
        # a second on a slow disk, the arithmetic that made it a millisecond) and is read from memory meanwhile.
        # The writing waits until the disk has nothing better to do (`release`: Live is busy with the patch set,
        # or the run is over), unless more than HELD_BYTES is waiting.
        self._memory: dict[str, np.ndarray] = {}
        self._held: list[str] = []
        self._writes: dict[str, Future[None]] = {}
        self._writer = ThreadPoolExecutor(2, thread_name_prefix="daw-cache")

    def path(self, fp: str) -> Path:
        """Where the audio of `fp` is, or will be: an array of ours (.npy), or a file Live exported, kept as it
        came (.wav: taking it into the cache is a rename, not a read and a write of 46 MB a file)."""
        ours = self.cache / f"{fp}.npy"
        theirs = ours.with_suffix(".wav")
        if not ours.exists() and not theirs.exists() and not (self.cache / f"{fp}.link").exists():
            self._borrow(fp)
            near = self._near_path(fp)
            if self.quick and near.exists() and not ours.exists() and not theirs.exists():
                return near
        return theirs if theirs.exists() and not ours.exists() else ours

    def _near_path(self, fp: str) -> Path:
        """Where the audio of `fp` is when it is only close to what a render of whole chains gives."""
        return self.cache / f"{fp}.near.npy"

    def near(self, fp: str) -> bool:
        """Is the audio of `fp` that this render has or makes only close?"""
        note = None if fp in self._near else self._link(fp)
        return (
            fp in self._near or self.path(fp) == self._near_path(fp) or (note is not None and self.near(note["after"]))
        )

    def _to(self, fp: str) -> Path:
        """Where this render writes the audio of `fp`."""
        return self._near_path(fp) if fp in self._near else self.cache / f"{fp}.npy"

    def halt(self) -> None:
        """End `run` from another thread: it raises."""
        self.halted = True
        if self.crew is not None:
            self.crew.stop()

    def _borrow(self, fp: str) -> None:
        """Take the audio of `fp` from another project's cache when one has it (a copy of the same set, a variant
        kept as a set of its own): a hard link, so it costs no room and each cache is trimmed by itself."""
        if self._others is None:
            self._others = places.elsewhere(self.project)
        for suffix in (".npy", ".wav", ".link"):
            there = self._others.get(fp + suffix)
            if there is not None:
                with contextlib.suppress(OSError):
                    os.link(there, self.cache / there.name)
                    return

    def have(self, fp: str) -> bool:
        """Is the audio of `fp` made: in the cache, on its way there, or a known sum away from audio that is?"""
        if fp in self._memory:
            return True
        file = self.path(fp)
        if file.exists():
            # Wanted now, even when nothing reads it (what was made from it is in the cache too). The cache gives up
            # what was not used for the longest, and a print of Live's that an edit will need must not look unused
            # because every render since found its results ready.
            with contextlib.suppress(OSError):
                os.utime(file)
            return True
        return self._link(fp) is not None

    def link(self, fp: str, after: str, left: float, right: float) -> None:
        """The audio of `fp` is that of `after` with each side divided by a gain: the sound before a fader, known
        from the sound after it. Only this note is written; the audio is worked out when somebody asks for it
        (a division), instead of 46 MB a song written on the spot."""
        note = self.cache / f"{fp}.link"
        note.write_text(json.dumps({"after": after, "left": left, "right": right}))

    def _link(self, fp: str) -> dict[str, Any] | None:
        note = self.cache / f"{fp}.link"
        if not note.exists():
            return None
        found: dict[str, Any] = json.loads(note.read_text())
        return found if self.have(found["after"]) else None

    def release(self) -> None:
        """Start writing what was made so far to the cache, in the background."""
        held, self._held[:] = list(self._held), []
        for fp in held:
            audio = self._memory.get(fp)
            if audio is not None:
                self._writes[fp] = self._writer.submit(self._save, fp, audio)

    def settle(self, fps: Iterable[str] | None = None) -> None:
        """Wait until the cache holds the files of `fps` (without `fps`: of everything made so far)."""
        asked = None if fps is None else list(fps)
        for fp in asked or []:  # known only as a division away from other audio: now it has to be a file
            if fp not in self._memory and not self.path(fp).exists() and self._link(fp) is not None:
                self.keep(fp, self.load(fp))
        self.release()
        for fp in list(self._writes) if asked is None else asked:
            write = self._writes.pop(fp, None)
            if write is not None:
                write.result()

    def discard(self) -> None:
        """Take this render's audio out of the cache again: for a run that was told to use none of it (`salt`),
        whose fingerprints nobody will ever ask for."""
        self.settle()
        for fp in self.jobs:
            for file in self.cache.glob(f"{fp}.*"):
                file.unlink(missing_ok=True)

    def adopt(self, fp: str, file: Path) -> None:
        """A 32-bit float WAV at the render's rate and of its length becomes the audio of `fp`. No copy: the file
        moves. Only its header is read: the length says whether Live exported what was asked for."""
        import soundfile as sf

        info = sf.info(file)
        if info.samplerate != self.rate:
            raise RuntimeError(f"{file.name} is at {info.samplerate} Hz, not {self.rate}")
        if abs(info.frames - self.frames) > 0.05 * self.rate:
            raise RuntimeError(
                f"{file.name} is {info.frames / self.rate:.2f} s long, not {self.frames / self.rate:.2f} s: "
                "Live exported something else than it was asked for"
            )
        try:
            file.replace(self.cache / f"{fp}.wav")
        except OSError:  # another volume: copy
            self.keep(fp, host.read_audio(file, self.frames))

    # ---- the graph ---------------------------------------------------------------------------------------------------

    def _job(self, kind: str, deps: Sequence[str], track: Track, **params: Any) -> str:
        fp = fingerprint(kind, self._base, list(deps), params.pop("identity", params))
        made = {"fp": fp, "kind": kind, "deps": list(deps), "track": track["id"], "track_name": track["name"], **params}
        self.jobs.setdefault(fp, cast(Job, made))  # tests/daw/test_fingerprints_stay.py holds each kind to its class
        return fp

    def _input(self, track: Track) -> str | None:
        """What arrives at the top of the track's chain: its own clips and everything that plays into it."""
        parts: list[tuple[str, float]] = []
        src = plan.source(track)
        if src == "clips":
            # Only two default edges that meet are crossfaded. A fade drawn on either side keeps the two clips apart:
            # the earlier one fades to nothing at the seam and the later one starts from nothing there.
            own = [c for c in track["clips"] if c["kind"] == "audio"]  # every clip of the track, as `src` says
            ends = {round(c["end"], 6) for c in own if c.get("edge_out", True)}
            lead = EDGE_FADE_S * self.tempo / 60.0  # a clip that touches the one before is heard 4 ms early
            starts = {round(c["start"], 6) for c in own}
            clips: list[AudioClip] = [  # butt: it starts where another ends; Live crossfades the two before the seam
                {**c, "butt": butt, "met": round(c["end"], 6) in starts}
                for c in own
                for butt in [c.get("edge_in", True) and round(c["start"], 6) in ends]
                if c["end"] > self.start and c["start"] - (lead if butt else 0.0) < self.end
            ]
            if clips:
                stamp = [
                    [c, os.path.getmtime(c["file"]), os.path.getsize(c["file"]), *(["waits"] if waited(c) else [])]
                    for c in clips
                ]
                as_imported = not track.get("clips_edited")  # the set's own clips: Live can play them itself
                job = self._job("clips", [], track, clips=clips, as_imported=as_imported, identity=stamp)
                parts.append((job, 1.0))
        for feeder in self.project.feeders(track):
            fp = self.post(feeder)
            if fp and feeder["kind"] == "return" and track["kind"] != "main":
                late = self._late(feeder, track)  # Live lines a return up for the main, not for this track
                if late:
                    fp = self._job("late", [fp], feeder, samples=late)
            if fp:
                parts.append((fp, 1.0))
        if track["kind"] == "return":
            index = self.project.returns.index(track)
            for sender in self.project.tracks:
                if not plan.sends(sender, index):
                    continue
                gain = sender["sends"][index]
                drawn = sender.get("send_moves", {}).get(str(index))  # an envelope on the send (native.send_gains)
                # Set to "Pre", a return takes the sender before its fader and balance. A track that is switched
                # off sends nothing either way. Measured on Live's stems of five senders: exact to -140 dB.
                fp = (self.pre(sender) if sender["on"] else None) if track.get("pre") else self.post(sender)
                if fp and drawn:
                    parts.append((self._job("send", [fp], sender, moves=drawn, to=track["id"]), 1.0))
                elif fp:
                    parts.append((fp, gain))
        if not parts:
            return None
        if len(parts) == 1 and parts[0][1] == 1.0:
            return parts[0][0]
        return self._job("mix", [p[0] for p in parts], track, gains=[p[1] for p in parts])

    def _late(self, ret: Track, into: Track) -> int:
        """How many samples later than the track's other inputs a return's sound enters the track it plays into
        (zpkt.daw.returns). Live is asked when the project does not know yet."""
        from zpkt.daw import returns

        found = returns.known(self.project, ret, self.rate)
        if found is None and hasattr(self.live, "export") and not self._unmeasured:
            try:
                found = returns.measure(self.project, self.rate, self.live, self.log).get(ret["id"])
            except returns.NotMeasured as exc:
                self._unmeasured.append(str(exc))  # asked once a render: the answer would be the same
                self.log(f"live  how late the returns are where they play could not be measured: {exc}")
        if found is None:
            self.log(
                f"{ret['name']} plays into {into['name']} at once here; in Live it is late by a delay that has not "
                "been measured (a render with Live measures it)"
            )
        return found or 0

    def fork(self, project: Project) -> Render:
        """The same render of another state of the project (a variant: `edits.apply`). The two share their jobs and
        the cache, so what they have in common is made once and one `run` (of either, with the other's
        fingerprints as `extra`) finishes both, in one trip to Live."""
        turns.refuse(project)
        other = copy.copy(self)
        other.project = project
        other._pre, other._post = {}, {}
        return other

    def write(self, name: str, fp: str | None) -> Path:
        """The audio of `fp` as a file in the project's renders folder."""
        out_dir = self.into or self.project.dir / "renders"
        out_dir.mkdir(exist_ok=True)
        audio = self.heard(fp)
        if not np.isfinite(audio).all():  # a stem of Live's is taken by its header alone; what goes out is looked at
            raise RuntimeError(f"{name} has NaN or infinite samples: a stage upstream blew up; render it --fresh")
        file = out_dir / f"{_safe(name)}_{self.asked_start:g}-{self.asked_end:g}_{(fp or 'silent')[:8]}.wav"
        what = f"{out_dir}/{_safe(name)}_{self.asked_start:g}-{self.asked_end:g}"
        wav.write(file, audio, self.rate, what, places.near(self.project))
        return file

    def write_first(self, name: str, audio: np.ndarray, mark: str = "") -> Path:
        """A few bars that are there before the song (zpkt.daw.first), as a file. The next such takes its place, unless
        each has a `mark` of its own."""
        file = self.project.dir / "renders" / f"{_safe(name)}_first{mark and f'_{mark[:8]}'}.wav"
        file.parent.mkdir(exist_ok=True)
        near = places.near(self.project)
        if near is not None and not mark and wav.nearer(near, file.parent):
            # Nobody keeps it, so it need not go to a slow disk, which may be busy with the edit before. One from another
            # time is not left there to be taken for it.
            old, file = file, near / "first" / file.name
            file.parent.mkdir(exist_ok=True)
            wav.put_off(lambda: old.unlink(missing_ok=True))
        out = min(audio.shape[1], int(0.02 * self.rate))  # it ends in the middle of the song
        audio[:, audio.shape[1] - out :] *= 1.0 - fade_curve(out)
        wav.write(file, audio, self.rate)
        return file

    def pre(self, track: Track) -> str | None:
        """The fingerprint of the track's signal after its chain, before its fader (None: the track is silent)."""
        if track["id"] in self._pre:
            return self._pre[track["id"]]
        self._pre[track["id"]] = None  # a routing loop ends here
        src = plan.source(track)
        signal = self._input(track)
        stages = plan.stages(track)
        if signal is None and src in ("none", "clips"):
            stages = []  # nothing plays into it
        run: Stage | None = None  # stages in a row that Live gets, as one stage: one track of a patch set
        run_first = False
        by_index = {d["index"]: d for d in track["devices"]}
        for i, stage in enumerate(stages):
            to_live = stage["by"] == "live" or bool(run) or bool(signal and self.from_live(signal))
            if not to_live and i + 1 < len(stages) and stage["devices"]:
                # Devices of Live's in our own version, right before a stage of Live's: Live has this track anyway,
                # so it plays the track's own clips through its own devices. Those are the song's own bits, and
                # no file of ours has to be written for Live and analysed by it.
                to_live = all(arithmetic_device(by_index[k]) for k in stage["devices"])
            if self.merge and to_live:
                # A plug-in of ours behind a stage of Live's goes to Live with it: hosting it would cut Live's work
                # in two trips, and Live's rendering of a plug-in is the reference anyway.
                if run is None:
                    run, run_first = {"by": "live", "devices": [], "keys": [], "source": stage["source"]}, i == 0
                run["devices"] += stage["devices"]
                run["keys"] += stage["keys"]
                continue
            signal = self._stage(track, stage, signal, first=i == 0)
        if run:
            signal = self._stage(track, run, signal, first=run_first)
        self._pre[track["id"]] = signal
        return signal

    def from_live(self, fp: str) -> bool:
        """Does any part of this signal come from a stage of Live's?"""
        if fp not in self._from_live:
            job = self.jobs[fp]
            self._from_live[fp] = False
            self._from_live[fp] = job["kind"] == "live" or any(self.from_live(d) for d in job["deps"])
        return self._from_live[fp]

    def _stage(
        self,
        track: Track,
        stage: Stage,
        signal: str | None,
        *,
        first: bool,
        only: Sequence[int] | None = None,
        by: Owner | None = None,
        take: int = 0,
        after: str | None = None,
    ) -> str:
        """The job for one stage of a track's chain, fed `signal`. `only` narrows it to some of its devices, `by`
        gives it to the other side ("ours" or "live") and `take` asks for another rendering of the same thing:
        the three are how a check compares one plug-in in our host with the same plug-in in Live."""
        by_index = {d["index"]: d for d in track["devices"]}
        indices = list(only if only is not None else stage["devices"])
        devices = [by_index[k] for k in indices]
        identity: dict[str, Any] = {"devices": [same(d) for d in devices]}
        if take:
            identity["take"] = take
        if take % 2:
            identity["second"] = True  # Live's second export of the set it has open (`livepatch.Door.run`)
        from_notes = plan.source(track) == "midi" and first
        side = by or stage["by"]
        if side == "ours":
            notes = expand_notes(track["clips"], self.start, self.end) if from_notes else []
            identity["notes"] = notes
            if any(d["kind"] != "live" for d in devices):
                identity["host"] = host.VERSION  # only what the plug-in host made is left behind when it changes
            if any(d.get("rack") is not None for d in devices):
                identity["rack"] = [drumrack.VERSION, host.VERSION]  # its pads' plug-ins are in the host too
            heard = {  # a keyed Compressor of ours, by its place in the stage: the sound of the track that keys it
                str(i): self._key(d["key"])
                for i, d in enumerate(devices)
                if d.get("key") and (d.get("native") or {}).get("keyed")
            }
            if heard:
                identity["keys"] = heard
            if any((d.get("native") or {}).get("keyed") and d["native"].get("key_cut") for d in devices):
                identity["key_cut"] = (
                    "key"  # until 28 December 2026 the filter took the input: that audio is left behind
                )
            deps = ([signal] if signal else []) + [fp for fp in heard.values() if fp]
            # The chain itself, whatever it is fed: its earlier runs are what a run of only the changed stretch
            # starts from (zpkt.daw.ranges).
            same_chain = {k: v for k, v in identity.items() if k not in ("notes", "keys")}
            slot = fingerprint("slot", self._base, [track["id"], sorted(heard)], same_chain)
            return self._job(
                "ours", deps, track, devices=devices, notes=notes, input=signal, keys=heard, slot=slot,
                identity=identity,
            )  # fmt: skip
        keys: list[Heard] = [{"track": key["track"], "fp": self._key(key)} for key in stage["keys"]]
        source = stage["source"] or from_notes
        if source:
            if track.get("clips_edited"):  # Live would play the set's own clips, not the project's
                raise ProjectError(
                    f"{track['name']}: its clips were edited in the project, and they are played by Live "
                    "(an instrument of Live's, or a clip only Live can play): the renderer cannot have them heard yet"
                )
            identity["source"] = same(track)
        identity["keys"] = [k["fp"] for k in keys]
        deps = ([signal] if signal else []) + [k["fp"] for k in keys if k["fp"]] + ([after] if after else [])
        return self._job(
            "live", deps, track, devices=indices, source=source, input=signal, keys=keys, take=take, ident=identity,
            identity=identity,
        )  # fmt: skip

    def _key(self, key: Key) -> str | None:
        """The fingerprint of what a sidechain listens to (None: silence, or a track the set no longer has)."""
        keyed_by = next((t for t in self.project.tracks if t["id"] == key["track"]), None)
        if keyed_by is None:
            return None
        return self.post(keyed_by) if key["tap"] in POST_MIXER_TAPS else self.pre(keyed_by)

    def plugin_check(self, track: Track, index: int, probe: str | None = None, takes: int = 2) -> dict[str, str]:
        """Jobs that run one hosted plug-in of the track both ways on the signal that really reaches it: in our
        host ("ours") and in Live, `takes` times ("live", "live2", "live3": how close Live is to itself). Each
        take waits for the one before, so it is rendered by another load of Live, and every second one is that
        load's second export (`livepatch.Door.run`): the plug-in has then run through the range once already, as
        when a person exports an open set again. A track nothing plays into in this range is fed `probe` instead,
        some other signal of the song; so is an audio device on a track that makes its own sound (notes, or clips
        only Live can play) but has none of it in this range."""
        src = plan.source(track)
        roles = {d["index"]: importer.role_of(self.project, d) for d in track["devices"]}
        own = src in ("midi", "live")  # the track makes its own sound: nothing is fed to the top of its chain
        plays = any(c["end"] > self.start and c["start"] < self.end for c in track["clips"])
        signal = None if own else self._input(track)
        stages = plan.stages(track)
        mine = next((i for i, s in enumerate(stages) if index in s["devices"]), None)
        if mine is None or stages[mine]["by"] != "ours":
            raise ValueError(f"device {index} of {track['name']} is not one the renderer hosts")
        # Nothing reaches the chain in this range: an audio device then hears the probe. It enters behind the last
        # stage that makes sound from notes or clips of its own: such a stage has nothing to do with the probe, and
        # Live quits on a set that puts an instrument behind audio.
        lent = bool(signal is None and not (own and plays) and probe and roles[index] == "audio")
        enters = 0
        if lent:
            signal = probe
            makers = [
                i for i, s in enumerate(stages[:mine]) if s["source"] or any(roles[k] != "audio" for k in s["devices"])
            ]
            enters = makers[-1] + 1 if makers else 0
        for i, stage in enumerate(stages[:mine]):
            if i >= enters:
                signal = self._stage(track, stage, signal, first=i == 0 and not lent)
        stage = stages[mine]
        first = mine == 0 and not lent
        before = stage["devices"][: stage["devices"].index(index)]
        if not (first and src == "midi"):
            # No notes play here: an instrument or a MIDI effect before the device in its own stage is left out too.
            audio = [roles[k] == "audio" for k in before]
            before = before[len(audio) - audio[::-1].index(False) :] if False in audio else before
        if before:
            signal = self._stage(track, stage, signal, first=first, only=before)
            first = False
        jobs = {"ours": self._stage(track, stage, signal, first=first, only=[index])}
        last = None
        for take in range(max(2, takes)):
            last = self._stage(track, stage, signal, first=first, only=[index], by="live", take=take, after=last)
            jobs["live" if take == 0 else f"live{take + 1}"] = last
        return jobs

    def post(self, track: Track) -> str | None:
        """The fingerprint of what the track sends on, after its fader and balance (None: silent)."""
        if track["id"] in self._post:
            return self._post[track["id"]]
        self._post[track["id"]] = None
        if track["on"] and any(f.startswith(MIXER_FLAGS) for f in track["flags"]):
            self._post[track["id"]] = self._refaded(track, self._whole(track))
            return self._post[track["id"]]
        signal = self.faded(track, self.pre(track) if plan.opened(track) else None)
        self._post[track["id"]] = signal
        return signal

    def faded(self, track: Track, signal: str | None) -> str | None:
        """`signal`, the end of the track's chain, behind the track's fader and balance."""
        if signal and track.get("moves"):  # envelopes on its fader, balance or switch (native.mixer_gains)
            return self._job("fader", [signal], track, volume=track["volume"], pan=track["pan"], moves=track["moves"])
        if signal and (track["volume"] != 1.0 or track["pan"] != 0.0):
            signal = self._job("fader", [signal], track, volume=track["volume"], pan=track["pan"])
        return signal

    def _refaded(self, track: Track, whole: str | None) -> str | None:
        """`whole`, a stem of Live's with the fader and balance the set has, as it sounds with the project's: an edit
        of either is made on the stem, as the difference to what Live played. What cannot be made so is said."""
        if whole is None:
            return None
        was = importer.mixer_as_saved(self.project, track)
        now = {name: track[name] for name in ("volume", "pan")}
        for name in was["automated"]:
            if now[name] != was[name]:
                self.log(f"{track['name']}: its {name} is automated in the set, so the edit of it is not heard")
                now[name] = was[name]
        if now == {name: was[name] for name in now}:
            return whole
        if now["volume"] <= plan.MIN_GAIN:
            return None
        then = [was["volume"] * side for side in pan_gains(was["pan"])]
        want = [now["volume"] * side for side in pan_gains(now["pan"])]
        if any(new > plan.MIN_GAIN and old <= plan.MIN_GAIN for new, old in zip(want, then, strict=True)):
            self.log(
                f"{track['name']}: Live renders this track behind its fader, and the set has a side of it silent: "
                "raise it in Live, the edit here is not heard"
            )
            return whole
        left, right = (new / old if old > plan.MIN_GAIN else 0.0 for new, old in zip(want, then, strict=True))
        return self._job("refader", [whole], track, left=left, right=right)

    def again(self, fp: str, take: int = 2) -> str:
        """The same stage of Live's as another job with the same inputs. Every one of them is in the cache by
        then, so Live hears them all from files: what an edit elsewhere in the song makes of this stage."""
        job = self.jobs[fp]
        if job["kind"] != "live":
            raise ValueError(f"{job['track_name']}: only a stage of Live's can be asked of Live again")
        rest = {k: v for k, v in job.items() if k not in ("fp", "kind", "deps", "track", "track_name", "take", "ident")}
        ident = {**job["ident"], "take": take}
        track = self.project.track(job["track_name"])
        return self._job("live", job["deps"], track, **rest, take=take, ident=ident, identity=ident)

    def playing(self, fp: str) -> list[tuple[int, int]]:
        """Where the song has a clip playing into the audio of `fp`, as (first frame, frame after the last) counted
        from the start of the range: the clips of every track the job hears, its own track's included."""
        if fp not in self.jobs:
            return []  # audio that no job made (a lab's probe): no clip of the song explains it
        if fp not in self._playing:
            job = self.jobs[fp]
            spans: list[tuple[int, int]] = []
            if job["kind"] == "clips" or job.get("source") or job.get("notes"):
                for clip in self.project.track(job["track_name"])["clips"]:
                    if clip["end"] > self.start and clip["start"] < self.end:
                        zero = clip_frame(self.start, self.tempo, self.rate)
                        first = clip_frame(clip["start"], self.tempo, self.rate) - zero
                        after = clip_frame(clip["end"], self.tempo, self.rate) - zero
                        spans.append((max(0, first), min(self.frames, after)))
            for dep in job["deps"]:
                spans += self.playing(dep)
            merged: list[tuple[int, int]] = []
            for first, after in sorted(spans):
                if merged and first <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], after))
                else:
                    merged.append((first, after))
            self._playing[fp] = merged
        return self._playing[fp]

    def _whole(self, track: Track) -> str | None:
        """A job that asks Live for the track as one stem, after its fader: what plays into it, every device that
        is on, and its own mixer with the automation, the delay and whatever else the renderer does not do itself."""
        src = plan.source(track)
        signal = self._input(track) if src == "none" else None
        if src == "none" and signal is None:
            return None  # a group or a return that nothing plays into
        active = [d["index"] for d in track["devices"] if d["on"] and d["kind"] != "pass"]
        keys = self._keys(d["key"] for d in track["devices"] if d["index"] in active and d.get("key"))
        deps = ([signal] if signal else []) + [k["fp"] for k in keys if k["fp"]]
        devices = [same(d) for d in track["devices"] if d["index"] in active]
        identity = {"whole": same(track), "devices": devices, "input": signal, "keys": [k["fp"] for k in keys]}
        return self._job(
            "live", deps, track, devices=active, source=src != "none", input=signal, keys=keys, whole=True,
            ident=identity, identity=identity,
        )  # fmt: skip

    def _keys(self, keys: Iterable[Key]) -> list[Heard]:
        """What each sidechain of a stage listens to, as fingerprints."""
        out: list[Heard] = []
        for key in keys:
            keyed_by = self.project.track(key["track"])
            tap = self.post(keyed_by) if key["tap"] in POST_MIXER_TAPS else self.pre(keyed_by)
            out.append({"track": key["track"], "fp": tap})
        return out

    def reference(self, track: Track) -> str:
        """A job that asks Live for the whole track as saved (clips and every device that is on, fader at 0 dB):
        what `pre` should sound like. Only for a track that starts at its own clips."""
        if plan.source(track) == "none":
            raise ValueError(f"{track['name']} has no clips of its own: Live cannot render it alone")
        active = [d for d in track["devices"] if d["on"] and d["kind"] != "pass"]
        keys: list[Heard] = []
        for device in active:
            if device.get("key"):
                keyed_by = self.project.track(device["key"]["track"])
                tap = self.post(keyed_by) if device["key"]["tap"] in POST_MIXER_TAPS else self.pre(keyed_by)
                keys.append({"track": device["key"]["track"], "fp": tap})
        return self._job(
            "live",
            [k["fp"] for k in keys if k["fp"]],
            track,
            devices=[d["index"] for d in active],
            source=True,
            input=None,
            keys=keys,
            identity={"reference": same(track), "devices": [same(d) for d in active], "keys": [k["fp"] for k in keys]},
        )

    # ---- running it --------------------------------------------------------------------------------------------------

    def heard(self, fp: str | None) -> np.ndarray:
        """The audio of `fp` over the range that was asked for (silence for None): a job's own audio goes on for
        TAIL_BEATS after it, and that part is never written out or compared."""
        if fp is None:
            return np.zeros((2, self.asked_frames), dtype=np.float32)
        return self.load(fp)[:, self.offset : self.offset + self.asked_frames]

    def load(self, fp: str) -> np.ndarray:
        """The audio of `fp`. Not to be changed in place: it may be the one copy that is on its way to the cache."""
        held = self._memory.get(fp)
        if held is not None:
            return held
        file = self.path(fp)
        if file.exists():
            with contextlib.suppress(OSError):
                os.utime(file)  # used now: the cache gives up what was not used for the longest time
        else:
            note = self._link(fp)
            if note is not None:
                gains = np.array([[note["left"]], [note["right"]]], dtype=np.float32)
                return np.asarray(self.load(note["after"]) / gains, dtype=np.float32)
        return host.read_audio(self.path(fp), self.frames)

    def piece(self, fp: str, begin: int, end: int) -> np.ndarray:
        """Frames `begin` to `end` of the audio of `fp`, which is made: read without the rest where that can be, and only
        once they are looked at. Not to be changed in place."""
        held, file = self._memory.get(fp), self.path(fp)
        if held is None and not file.exists() and (note := self._link(fp)) is not None:
            gains = np.array([[note["left"]], [note["right"]]], dtype=np.float32)
            return np.asarray(self.piece(note["after"], begin, end) / gains, dtype=np.float32)
        if held is None and file.suffix == ".npy":
            held = np.load(file, mmap_mode="r")
        if held is not None:
            return np.asarray(held[:, begin:end], dtype=np.float32)
        import soundfile as sf

        data, _rate = sf.read(file, start=begin, stop=end, dtype="float32", always_2d=True)
        return host._stereo(data.T, end - begin)

    def keep(self, fp: str, audio: np.ndarray) -> None:
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        audio.setflags(write=False)
        if fp in self.jobs and any(self.near(dep) for dep in self.jobs[fp]["deps"]):
            self._near.add(fp)
        self._memory[fp] = audio
        self._held.append(fp)
        if sum(self._memory[f].nbytes for f in self._held if f in self._memory) > HELD_BYTES:
            self.release()

    def join(self, fp: str, audio: np.ndarray) -> None:
        """The audio of `fp` as a first listen gave it (zpkt.daw.first): close, and none of what it is made of is there."""
        self._near.add(fp)
        self.joined.add(fp)
        self.keep(fp, audio)

    def catch_up(self) -> None:
        """Run the plug-in chains that a joined song went past. So the plug-ins that are kept open hold it, and what
        they make can be proved, chain by chain."""
        wanted = [self.jobs[fp] for fp in self.needed(sorted(self.joined))]
        chains = [job["fp"] for job in wanted if job["kind"] == "ours" and not arithmetic(job)]
        self.settle()
        for fp in self.joined & {*chains}:  # a track without a fader: its last chain makes this one itself
            self._near_path(fp).unlink(missing_ok=True)
        if self.joined:
            self.run([], extra=[fp for fp in chains if not self.have(fp)])

    def _save(self, fp: str, audio: np.ndarray) -> None:
        # A name of this writer's own: two renders of one project (two runs, or one after another that was cut
        # short) can be writing the same sound at once, and each has to move its own file into place.
        tmp = self.cache / f"{fp}.{os.getpid()}-{threading.get_ident()}.tmp.npy"
        np.save(tmp, audio)
        tmp.replace(self._to(fp))
        if fp not in self._near:
            self._near_path(fp).unlink(missing_ok=True)
        self._memory.pop(fp, None)  # from here on it is read from the file

    def _light(self, job: Job) -> None:
        """Make a job that is plain arithmetic."""
        self.keep(job["fp"], self.worked_out(job, self.load, self.start, self.frames))

    def worked_out(self, job: Job, load: Callable[[str], np.ndarray], start: float, frames: int) -> np.ndarray:
        """The jobs that are plain arithmetic: placing clips, summing, the fader, and Live's devices in the
        renderer's own version (zpkt.daw.native). The sound is `frames` long from beat `start`, and `load` answers
        that stretch of the jobs it is made of."""
        out = np.zeros((2, frames), dtype=np.float32)
        if job["kind"] == "ours":
            if job["input"]:
                out = load(job["input"])
            for i, device in enumerate(job["devices"]):
                key = job["keys"].get(str(i))
                heard = load(key) if key else None
                xml = self.project.blob(device["xml"]) if device.get("moves") else None
                out = native.run_device(device, out, self.rate, self.tempo, start, heard, xml)
            return out
        if job["kind"] == "clips":
            fade = edge_fade(self.rate)
            for clip in job["clips"]:
                at = clip_frame(clip["start"], self.tempo, self.rate) - clip_frame(start, self.tempo, self.rate)
                room = clip_frame(clip["end"], self.tempo, self.rate) - clip_frame(clip["start"], self.tempo, self.rate)
                if at > frames + self.rate or at + room < -self.rate:  # not even its fades are heard here
                    continue
                if clip.get("free") and not clip.get("fades", True):
                    # Fades switched off: it starts at once, and what the file holds next fades out after its end
                    # (unless another clip starts there: then it stops at once too).
                    tail = fade_curve(0 if clip.get("met") else int(HARD_TAIL_S * self.rate))
                    data = free_clip(clip, self.rate, self.tempo, room + len(tail))
                    data[:, room:] *= (1.0 - tail)[: data.shape[1] - room]
                    if at < 0:
                        data, at = data[:, -at:], 0
                    data = data[:, : max(0, frames - at)]
                    out[:, at : at + data.shape[1]] += data
                    continue
                free = bool(clip.get("free"))
                data = free_clip(clip, self.rate, self.tempo, room) if free else read_clip(clip, self.rate)
                if clip.get("butt") and clip.get("edge_in", True) and data.shape[1] and not free:
                    self._run_up(out, clip, data[:, :1].copy(), at, start)
                data = np.array(data[:, :room])
                n = min(len(fade), data.shape[1] // 2)
                if not clip.get("edge_in", True):
                    # A fade drawn on the clip: from nothing on the clip's first sample, inside the clip.
                    drawn = drawn_fade(clip["fade_in"], self.rate)[: data.shape[1]]
                    data[:, : len(drawn)] *= drawn
                elif not clip.get("butt") and n:
                    data[:, :n] *= fade[:n]
                # A fade out belongs to the clip's end, not to the file's: a file that stops a sample short of the
                # clip (a clip drawn to the end of its file often ends a hair after it) is faded all the same.
                if not clip.get("edge_out", True):
                    # It begins on the first sample at or after (the clip's exact end - its length) and is at
                    # nothing one sample before its length is up; what is left of the clip is silent.
                    drawn = drawn_fade(clip["fade_out"], self.rate)
                    exact_end = clip["end"] * 60.0 / self.tempo * self.rate
                    begin = int(np.ceil(exact_end - clip["fade_out"] * self.rate - 1e-6)) - clip_frame(
                        clip["start"], self.tempo, self.rate
                    )
                    begin = max(begin, 0)
                    span = data[:, begin : begin + len(drawn)]
                    span *= (1.0 - drawn)[: span.shape[1]]
                    data[:, begin + len(drawn) :] = 0.0
                elif n:
                    # The fade out begins on the first sample at or after (the clip's exact end - 4 ms): with an
                    # end between two samples that can be one sample before (the last sample - the fade's length).
                    exact_end = clip["end"] * 60.0 / self.tempo * self.rate
                    begin = int(np.ceil(exact_end - EDGE_FADE_S * self.rate - 1e-6)) - clip_frame(
                        clip["start"], self.tempo, self.rate
                    )
                    if n == len(fade) and 0 <= begin <= room - n:
                        span = data[:, begin : begin + n]
                        span *= (1.0 - fade)[: span.shape[1]]
                        data[:, begin + n :] = 0.0
                    elif data.shape[1] == room:  # shorter than two fades: not measured, they meet in its middle
                        data[:, room - n :] *= (1.0 - fade)[len(fade) - n :]
                if at < 0:
                    data, at = data[:, -at:], 0
                data = data[:, : max(0, frames - at)]
                out[:, at : at + data.shape[1]] += data
        elif job["kind"] == "mix":
            for dep, gain in zip(job["deps"], job["gains"], strict=True):
                out += load(dep) * np.float32(gain)
        elif job["kind"] == "late":
            held = int(job["samples"])
            if held < frames:
                out[:, held:] = load(job["deps"][0])[:, : frames - held]
        elif job["kind"] == "fader" and job.get("moves"):
            gains = native.mixer_gains(job["moves"], job["volume"], job["pan"], frames, self.rate, self.tempo, start)
            out = load(job["deps"][0]) * gains.astype(np.float32)
        elif job["kind"] == "send":
            gains = native.send_gains(job["moves"], frames, self.rate, self.tempo, start)
            out = load(job["deps"][0]) * gains.astype(np.float32)
        elif job["kind"] == "fader":
            left, right = pan_gains(job["pan"])
            out = load(job["deps"][0]) * np.float32(job["volume"])
            out[0] *= np.float32(left)
            out[1] *= np.float32(right)
        elif job["kind"] == "refader":
            out = load(job["deps"][0]) * np.array([[job["left"]], [job["right"]]], dtype=np.float32)
        return out

    def _run_up(self, out: np.ndarray, clip: AudioClip, first: np.ndarray, at: int, start: float) -> None:
        """Live crossfades two clips that touch, in the 4 ms before the seam: while the earlier clip fades out, the
        later one's file fades in, from what it holds before the clip's first sample (a clip cut in two plays
        through the cut untouched). Where the file begins inside those 4 ms, a straight ramp from nothing at the
        fade's start up to the file's first sample stands for what is missing. Measured on Live's own export of
        31 seams (44.1 kHz, Live 12.4): exact to -160 dB."""
        fade = edge_fade(self.rate)
        exact_start = clip["start"] * 60.0 / self.tempo * self.rate
        begin = int(np.ceil(exact_start - EDGE_FADE_S * self.rate - 1e-6)) - clip_frame(start, self.tempo, self.rate)
        count = at - begin  # the fade's length, or one more: the earlier clip's fade can end a sample early
        if count <= 0:
            return
        before = read_runup(clip, self.rate, count)
        missing = count - before.shape[1]
        sound = np.empty((2, count), dtype=np.float32)
        sound[:, missing:] = before
        if missing:
            start_of_file = before[:, :1] if before.shape[1] else first
            sound[:, :missing] = start_of_file * (np.arange(missing, dtype=np.float32) / np.float32(missing))
        sound[:, : len(fade)] *= fade[:count]
        low, high = max(begin, 0), min(at, out.shape[1])
        if high > low:
            out[:, low:high] += sound[:, low - begin : high - begin]

    def _slot(self, job: OursJob) -> dict[str, Any]:
        """What is known of the job's chain from its earlier runs: {"runs": [{"fp", "input", "keys", "notes"}],
        the newest first, "steady": whether it can start mid-song (ranges.steady), if that was asked}."""
        try:
            held = json.loads((self.cache / f"{job['slot']}.slot").read_text())
        except (OSError, ValueError, KeyError):
            return {"runs": []}
        return held if isinstance(held, dict) and isinstance(held.get("runs"), list) else {"runs": []}

    def _ran(self, job: OursJob, answer: dict[str, Any]) -> None:
        """Write down that the job's chain made this sound from this input."""
        if "slot" not in job:
            return
        held = self._slot(job)
        run = {"fp": job["fp"], "input": job["input"], "keys": job["keys"], "notes": job["notes"]}
        held["runs"] = [run, *(r for r in held["runs"] if r["fp"] != job["fp"])][:SLOT_RUNS]
        if answer.get("steady") is not None:
            held["steady"] = answer["steady"]
        note = self.cache / f"{job['slot']}.slot"
        tmp = note.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(held))
        tmp.replace(note)

    def _before(self, job: OursJob) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """The chain's earlier runs whose sound and inputs are all still there, as files, and what is known of
        whether it can start mid-song."""
        held = self._slot(job)
        out = []
        for run in held["runs"]:
            needs = [fp for fp in (run["fp"], run["input"], *run["keys"].values()) if fp]
            if run["fp"] == job["fp"] or not all(self.have(fp) for fp in needs):
                continue
            self.settle(needs)
            out.append(
                {
                    "output": str(self.path(run["fp"])),
                    "input": str(self.path(run["input"])) if run["input"] else None,
                    "keys": {i: str(self.path(fp)) for i, fp in run["keys"].items() if fp},
                    "notes": run["notes"],
                }
            )
        return out, held.get("steady")

    def asks(self, job: OursJob) -> dict[str, Any]:
        """The job as `host.run_chain` takes it."""
        before, steady = self._before(job) if self.ranges and "slot" in job else ([], None)
        return {
            "before": before,
            "steady": steady,
            "rate": self.rate,
            "frames": self.frames,
            "tempo": self.tempo,
            "start_beat": self.start,
            "input": str(self.path(job["input"])) if job["input"] else None,
            "keys": {i: str(self.path(fp)) for i, fp in job["keys"].items() if fp},
            "notes": job["notes"],
            "devices": job["devices"],
            "blobs": str(self.project.dir / "blobs"),
            "output": str(self._to(job["fp"])),
        }

    def _prove(self, job: Job, was: np.ndarray) -> None:
        """This has been made anew: how far off is what a quick render had made (`was`)? A chain has `devices` in its
        row, the song itself has none."""
        now = self.load(job["fp"])
        self._near_path(job["fp"]).unlink(missing_ok=True)
        if was.shape != now.shape:
            return
        found = kept.compared(now, np.asarray(was), self.rate)
        self.proven.append({"track": job["track_name"], "fp": job["fp"], "devices": job.get("devices") or [], **found})

    def _hire(self) -> workers.Crew:
        crew: workers.Crew = workers.crew(self.workers, self.kept)
        crew.know(self.jobs, self.frames)
        return crew

    def _wave(self, todo: Sequence[str]) -> list[LiveJob]:
        """Every Live stage that one trip to Live can do: those whose input is a file we have, and those whose
        input Live can make on the way (another stage of the trip, through faders and sums). A stage that waits
        on a plug-in of ours, or on anything but its input (a key, an earlier take), waits for a later trip."""
        can: dict[str, bool] = {}

        have = self.have

        def linkable(fp: str) -> bool:
            if fp not in can:
                job = self.jobs[fp]
                can[fp] = False  # a loop ends here
                if have(fp):
                    can[fp] = True
                elif job["kind"] == "live":
                    wired = {job["input"], *(k["fp"] for k in job["keys"])}  # what Live can hear inside the set
                    can[fp] = all(linkable(d) if d in wired else have(d) for d in job["deps"])
                elif job["kind"] in ("mix", "fader", "late") and not job.get("moves"):  # a moving fader is ours
                    can[fp] = all(linkable(d) for d in job["deps"])
            return can[fp]

        return [job for fp in todo if (job := self.jobs[fp])["kind"] == "live" and linkable(fp)]

    def needed(self, targets: Sequence[str]) -> list[str]:
        """The fingerprints of every job the targets depend on, inputs before what uses them."""
        order: list[str] = []
        seen: set[str] = set()

        def walk(fp: str) -> None:
            if fp in seen:
                return
            seen.add(fp)
            for dep in self.jobs[fp]["deps"]:
                walk(dep)
            order.append(fp)

        for fp in targets:
            walk(fp)
        return order

    def for_live(self, goals: Sequence[str]) -> bool:
        """Is there a stage that only Live can make, and that is not in the cache, on the way to these goals?"""
        seen, stack = set[str](), list(goals)
        while stack:
            fp = stack.pop()
            if fp in seen or self.have(fp):
                continue
            seen.add(fp)
            if self.jobs[fp]["kind"] == "live":
                return True
            stack.extend(self.jobs[fp]["deps"])
        return False

    def run(self, targets: Sequence[str] = ("Main",), stage: str = "post", extra: Sequence[str] = ()) -> dict[str, Any]:
        """Render the named tracks (after the fader, or `stage="pre"` before it) and answer their files. `extra`
        names more jobs to finish in the same run (their audio stays in the cache)."""
        began = time.time()
        wanted: dict[str, str | None] = {}
        for name in targets:
            track = self.project.track(name)
            wanted[track["name"]] = self.post(track) if stage == "post" else self.pre(track)
        goals = [fp for fp in wanted.values() if fp] + list(extra)
        order = self.needed(goals)

        def missing() -> list[str]:
            """What still has to be made: a goal that is not there, and what a job that has to be made needs.
            A sum that Live did inside a patch set, on the way to a stage that is now done, is nobody's need."""
            must: set[str] = set()
            stack = list(goals)
            while stack:
                fp = stack.pop()
                if fp not in must and not self.have(fp):
                    must.add(fp)
                    stack.extend(self.jobs[fp]["deps"])
            return [fp for fp in order if fp in must]

        nears = {} if self.quick else {fp: self._near_path(fp) for fp in goals if self.jobs[fp]["kind"] != "ours"}
        joins = {fp: np.load(near, mmap_mode="r") for fp, near in nears.items() if near.exists()}
        todo = missing()
        counts = {
            "jobs": len(order),
            "cached": len(order) - len(todo),
            "ours": 0,
            "live": 0,
            "light": 0,
            "waves": 0,
            "ranged": 0,
        }
        record: list[dict[str, Any]] = []
        spent = {"ours": 0.0, "live": 0.0, "back": 0.0, "files": 0.0}  # seconds: where the run's time went
        if self.live is None and (lives := [job for fp in todo if (job := self.jobs[fp])["kind"] == "live"]):
            raise NeedsLive(lives, self.project)  # before anything is rendered for a song that cannot be finished
        self.log(f"{len(order)} jobs, {counts['cached']} already in the cache")
        crew: workers.Crew | None = None
        chains = [job for fp in todo if (job := self.jobs[fp])["kind"] == "ours" and not arithmetic(job)]
        if chains:
            # Every plug-in chain this run will make gets its process now, inputs before what hears them, and
            # opens its plug-ins while the chains before it run (zpkt.daw.workers).
            crew = self.crew = self._hire()
            for chain in chains:
                crew.expect(chain["fp"], chain["devices"], self.project.dir / "blobs", self.rate)
        try:
            while todo:
                if self.halted:
                    raise RuntimeError("the render was told to stop")
                ready = [fp for fp in todo if all(self.have(d) for d in self.jobs[fp]["deps"])]
                if not ready:
                    raise RuntimeError("the render cannot go on: jobs wait on inputs that never arrive")
                ours = [job for fp in ready if (job := self.jobs[fp])["kind"] == "ours"]
                heavy = {job["fp"]: job for job in ours if not arithmetic(job)}
                if self.ranges:
                    # Of several states of one chain that has not run before (variants from an empty cache) the
                    # first goes alone: the others then run only the stretch where they differ from it.
                    first: dict[str, str] = {}
                    for fp, job in heavy.items():
                        first.setdefault(job.get("slot", fp), fp)
                    heavy = {
                        fp: job
                        for fp, job in heavy.items()
                        if first[job.get("slot", fp)] == fp or self._slot(job).get("runs")
                    }
                light = [fp for fp in ready if self.jobs[fp]["kind"] in LIGHT]
                light += [job["fp"] for job in ours if arithmetic(job)]
                t0 = time.time()
                if heavy or light:
                    futures: dict[Future[dict[str, Any]], str] = {}
                    if heavy:
                        self.settle(d for job in heavy.values() for d in job["deps"])  # a host reads files
                        crew = self.crew = crew or self._hire()
                        if self.quick:  # until it is known how each was made
                            self._near |= set(heavy)
                        nears = {fp: self._near_path(fp) for fp in heavy}
                        before = {fp: np.load(near, mmap_mode="r") for fp, near in nears.items() if near.exists()}
                        futures = {crew.run(fp, self.asks(job)): fp for fp, job in heavy.items()}
                    for fp in light:
                        job, t1 = self.jobs[fp], time.time()
                        self._light(job)
                        counts["ours" if job["kind"] == "ours" else "light"] += 1
                        if job["kind"] == "ours":  # a stage of Live's devices in the renderer's own version
                            names = ", ".join(d["tag"] for d in job["devices"])
                            self.log(f"ours  {job['track_name']}: {names} (native), {time.time() - t1:.2f} s")
                    for done in as_completed(futures):
                        made = heavy[futures[done]]
                        answer = done.result()
                        counts["ours"] += 1
                        record.append({"track": made["track_name"], **answer, "output": made["fp"]})
                        joined = bool(answer.get("range") or kept_open(answer["devices"], self.rate))
                        if self.quick and not joined and not any(self.near(dep) for dep in made["deps"]):
                            self._near_path(made["fp"]).replace(self.cache / f"{made['fp']}.npy")
                            self._near.discard(made["fp"])
                        if not kept_open(answer["devices"], self.rate):
                            self._ran(made, answer)
                        if not self.quick and made["fp"] in before:
                            self._prove(made, before[made["fp"]])
                        if answer.get("range"):
                            counts["ranged"] += 1
                            self.log(f"ours  {made['track_name']}: {answer['seconds']} s, {_ranged(answer, self.rate)}")
                            continue
                        slow = max(answer["devices"], key=lambda d: float(d.get("seconds", 0.0)))
                        why = ""
                        if "steady" in answer:
                            from zpkt.daw import ranges

                            start = ranges.start_of(answer["steady"])
                            why = f"; asked where it can start mid-song: {'in ' + start if start else 'nowhere yet'}"
                        self.log(
                            f"ours  {made['track_name']}: {len(made['devices'])} devices, {answer['seconds']} s "
                            f"(its plug-ins were opened in {answer.get('opening', 0.0)} s beforehand; the slowest, "
                            f"{slow['name']}, ran {slow.get('seconds', 0.0)} s{why}){kept_open(answer['devices'], self.rate)}"
                        )
                    spent["ours"] += time.time() - t0
                else:
                    wave = self._wave(todo)
                    assert self.live is not None
                    self.log(f"live  wave {counts['waves'] + 1}: {len(wave)} stages")
                    self.live.run(wave, self)
                    counts["live"] += len(wave)
                    counts["waves"] += 1
                    record.append({"wave": counts["waves"], "stages": len(wave), "seconds": round(time.time() - t0, 1)})
                    spent["live"] += time.time() - t0
                todo = missing()
        finally:
            if crew:
                crew.close()
            self.release()  # while Live opens the song again, the disk is ours
            if self.live is not None:  # also without a wave: an earlier render may have left a patch set in front
                t0 = time.time()
                self.live.close()
                spent["back"] = time.time() - t0
        for fp, was in joins.items():
            self._prove(self.jobs[fp], was)
        t0 = time.time()
        files = {name: self.write(name, made) for name, made in wanted.items()}
        if not self.joined:  # else whoever proves it waits for the cache, and who asked need not (`keep.Prover`)
            self.settle()
        spent["files"] = time.time() - t0
        return {
            "files": files,
            "fingerprints": wanted,
            "counts": counts,
            "record": record,
            "spent": {k: round(v, 1) for k, v in spent.items()},
            "seconds": round(time.time() - began, 2),
            "exact": not any(self.near(fp) for fp in goals),
        }
