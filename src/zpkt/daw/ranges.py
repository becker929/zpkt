"""Only the changed stretch of a plug-in chain is run again; the rest is the sound it made before.

A chain that has run once is in the cache. When its input (or its notes) changes somewhere, the chain runs again
only over that stretch: from a little before it, on the real sound of those earlier bars, so that the plug-ins are
warm where the change begins (the run-in, thrown away), through the change, and on until the new sound has become
the old sound again (the tail). That piece is set into the old sound on exact samples.

    where = ranges.changed(old_input, new_input)          # the frames that differ, found by comparing the audio
    piece = ranges.run(job, opened, first, last, ...)     # the chain over [first, last) of the song
    ranges.joined(old_output, piece, first, where, ...)   # does the piece meet the old sound on both sides?

Nothing here is taken on trust. The changed stretch is measured from the two inputs, not worked out from the edit.
And the piece has to prove itself against what is in the cache: before the change the chain hears the same input
as last time, so the end of its run-in must be the old output again, and after the change its tail must end as
the old output. Where either does not hold to MATCH (-100 dB of full scale, Live's own line for silence), the
run-in or the tail is made longer, and at last the chain is run over the whole song as before. What a join that
holds does not prove is said in the README ("Only the changed bars").
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from zpkt.daw import host

BLOCK = 512  # a piece starts on a block of the whole song's run: plug-ins and Live's silence rule count in these
MATCH = 1e-5  # two sounds are one where they differ by less than this (-100 dB of full scale)
RUN_IN_S = 2.0  # the first run-in tried, in seconds; doubled when the join does not hold
TAIL_S = 2.0  # and the first tail
JOIN_S = 0.1  # the stretch at either end of a piece that has to be the old sound
LOUD = 100 * MATCH  # sound enough to tell two states of a chain apart by (-60 dB of full scale)
FORGET_S = 4.0  # a pause this long after a piece's end: the chain is taken to have forgotten what was before
QUIET_S = 0.5  # a pause: this long under MATCH, in what the chain hears and in what it makes
MOST = 0.4  # a piece longer than this part of the song is not worth it: the whole is run


def changed(old: np.ndarray, new: np.ndarray) -> tuple[int, int] | None:
    """The stretch where two sounds of one length differ, as (first frame, the frame after the last); None when
    they are the same."""
    differs = np.flatnonzero((old != new).any(axis=0))
    if not len(differs):
        return None
    return int(differs[0]), int(differs[-1]) + 1


def changed_notes(
    old: Sequence[Sequence[float]], new: Sequence[Sequence[float]], tempo: float, rate: int
) -> tuple[int, int] | None:
    """The stretch that the notes only one of the two lists has sound in (from each one's start to its end)."""
    odd = {tuple(n) for n in old} ^ {tuple(n) for n in new}
    if not odd:
        return None
    per_beat = 60.0 / tempo * rate
    first = min(int(n[1] * per_beat) for n in odd)
    last = max(int(np.ceil((n[1] + n[2]) * per_beat)) + 1 for n in odd)
    return first, last


def union(spans: Sequence[tuple[int, int] | None]) -> tuple[int, int] | None:
    held = [s for s in spans if s is not None]
    return (min(s[0] for s in held), max(s[1] for s in held)) if held else None


def run(
    job: dict[str, Any],
    opened: Sequence[host.Hosted],
    first: int,
    last: int,
    audio: np.ndarray | None,
    keys: dict[str, np.ndarray],
) -> np.ndarray:
    """The chain's sound over the frames [first, last) of the job, as if the song began at `first`: the devices
    are told the beat and the sample that frame falls on, and hear the notes that start in the stretch.

    The chain is run a little past `last` and that is cut off again. A plug-in that looks ahead answers late, and
    its lateness is taken out by running it that much longer on what follows: in a whole run that is the song
    itself, so here it has to be too (with silence there, the last samples of a piece through Dist COLDFIRE were
    -34 dB from the whole run's, and no piece met the old sound at its end)."""
    rate, tempo = int(job["rate"]), float(job["tempo"])
    beats = tempo / 60.0 / rate  # a frame in beats
    late = sum(fx.latency() for fx in opened)
    until = min(int(job["frames"]), last + late + BLOCK)
    frames = until - first
    notes = [
        [pitch, at - first * beats, length, velocity]
        for pitch, at, length, velocity in job.get("notes") or ()
        if first <= int(np.ceil(at / beats - 1e-6)) < until
    ]
    sound = None if audio is None else np.ascontiguousarray(audio[:, first:until])
    lag = 0  # as host.run_chain: the delay of the plug-ins so far
    for i, (device, fx) in enumerate(zip(job["devices"], opened, strict=True)):
        fx.lag, lag = lag, lag + fx.delay
        for plug in fx.plugins():
            plug.song_frame = first  # the sample clock, as the beat: where in the song the piece begins
        if isinstance(fx, host.HostedNative):
            key = keys.get(str(i))
            fx.key = None if key is None else key[:, first:until]
        sound = host.play(
            fx,
            device,
            sound,
            frames=frames,
            rate=rate,
            tempo=tempo,
            start_beat=float(job["start_beat"]) + first * beats,
            notes=notes if i == 0 else (),
        )
    return host._stereo(sound if sound is not None else np.zeros((2, frames)), frames)[:, : last - first]


def apart(a: np.ndarray, b: np.ndarray | float) -> float:
    """The most two stretches of sound differ at any sample."""
    return float(np.abs(a - b).max()) if a.size else 0.0


def joined(old: np.ndarray, piece: np.ndarray, first: int, where: tuple[int, int], rate: int) -> tuple[float, float]:
    """How far the piece is from the old sound where it has to be the old sound: over the last JOIN_S of its
    run-in (before the change) and the last JOIN_S of its tail. (0, 0) is a join on the same samples. A piece that
    starts at the song's start has no run-in to prove, one that ends at its end no tail."""
    span = int(JOIN_S * rate)
    last = first + piece.shape[1]
    head = tail = 0.0
    if first > 0:
        a = max(first, where[0] - span)
        head = apart(old[:, a : where[0]], piece[:, a - first : where[0] - first]) if where[0] > a else float("inf")
    if last < old.shape[1]:
        a = max(where[1], last - span)
        tail = apart(old[:, a:last], piece[:, a - first :]) if last > a else float("inf")
    return head, tail


def reset(opened: Sequence[host.Hosted]) -> None:
    """The plug-ins as after a stop and a start of the transport: tails and envelopes cleared."""
    for fx in opened:
        for plug in fx.plugins():
            plug.fx.reset()  # type: ignore[attr-defined]


def pauses(sounds: Sequence[np.ndarray | None], rate: int) -> np.ndarray:
    """For each block of BLOCK frames: do all the sounds stay under MATCH from this block on for QUIET_S? A piece
    that starts on such a block starts in a pause of the song."""
    held = [s for s in sounds if s is not None]
    count = held[0].shape[1] // BLOCK
    loud = np.zeros(count, dtype=bool)
    for sound in held:
        loud |= np.abs(sound[:, : count * BLOCK]).reshape(sound.shape[0], count, BLOCK).max(axis=(0, 2)) >= MATCH
    need = max(1, int(np.ceil(QUIET_S * rate / BLOCK)))
    ahead = np.concatenate([np.cumsum(loud), np.full(need, loud.sum())])  # loud blocks up to and with block i
    before = np.concatenate([[0], ahead[:count]])[:count]
    return np.asarray((ahead[need - 1 : need - 1 + count] - before) == 0)


def pause_before(quiet: np.ndarray, frame: int) -> int | None:
    """The first frame of the last block at or before `frame` that starts in a pause; None when there is none."""
    found = np.flatnonzero(quiet[: max(0, frame // BLOCK + 1)])
    return int(found[-1]) * BLOCK if len(found) else None


def steady(
    job: dict[str, Any],
    opened: Sequence[host.Hosted],
    audio: np.ndarray | None,
    keys: dict[str, np.ndarray],
    out: np.ndarray,
    known: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Can this chain start in the middle of the song and make the sound it makes when the song plays through?
    Asked of its own sound (`out`: what it made of `audio` and the job's notes from the song's start), twice:

    - "sound": the second around the loudest moment is run again from a run-in before it. A chain that only knows
      the last seconds of what it was given passes (an EQ, a compressor, a clipper, a limiter).
    - "pause": a stretch that follows a pause in the song is run again from inside the pause. A plug-in that goes
      to sleep in silence and starts anew when sound comes back passes this one only (Dist COLDFIRE).

    A plug-in with a motion of its own that began when it was reset (a reverb's modulation: FlexVerb) fails both:
    it stands somewhere else in its motion. Answers {"sound": bool or None, "pause": bool or None, ...} (None: the
    sound gave nothing to ask that with; `known` is what was answered before, and only what is None there is
    asked), and whether the plug-ins were run for it."""
    rate, frames = int(job["rate"]), out.shape[1]
    found = {"sound": None, "pause": None, **(known or {})}
    used = False
    for run_in in (RUN_IN_S, 4 * RUN_IN_S) if found["sound"] is None else ():
        clear = int((run_in + 0.25) * rate) + BLOCK  # the piece must start after the song does
        if frames < clear + rate:
            break
        peak = clear + int(np.abs(out[:, clear:]).max(axis=0).argmax())
        low, high = peak - rate // 4, min(frames, peak + 3 * rate // 4)
        if float(np.abs(out[:, low:high]).max()) < LOUD:
            break
        first = (low - int(run_in * rate)) // BLOCK * BLOCK
        reset(opened)
        piece = run(job, opened, first, high, audio, keys)
        used = True
        gap = apart(out[:, low:high], piece[:, low - first :])
        found.update(sound=gap < MATCH, run_in=run_in, apart=gap)
        if gap < MATCH:
            return found, used
    if found["sound"] is not False or found["pause"] is not None:
        return found, used
    quiet = pauses([audio, out, *keys.values()], rate)
    ends = np.flatnonzero(quiet[:-1] & ~quiet[1:]) + 1  # the blocks where a pause is over
    for block in ends:
        first = int(block) * BLOCK
        low = first + int(QUIET_S * rate)
        high = min(frames, low + rate)
        if first == 0 or float(np.abs(out[:, low:high]).max()) < LOUD:
            continue
        reset(opened)
        piece = run(job, opened, first, high, audio, keys)
        gap = apart(out[:, low:high], piece[:, low - first :])
        found.update(pause=gap < MATCH, apart_pause=gap)
        return found, True
    return found, used


def start_of(known: dict[str, Any] | None) -> str | None:
    """Where a chain may start, of what `steady` found: in "sound", in a "pause", or None (only at the start)."""
    if known and known.get("sound"):
        return "sound"
    return "pause" if known and known.get("pause") else None


def again(
    job: dict[str, Any], opened: list[host.Hosted], fresh: Callable[[], None]
) -> tuple[np.ndarray | None, dict[str, Any]]:
    """The job's sound made from what the chain made before (`job["before"]`: its earlier runs that are still in
    the cache, each with the input, keys and notes it had), by running only the stretch that changed. `fresh`
    opens the plug-ins anew. Answers the sound, or None when the whole song has to be run, and what was found:
    {"steady": ...} when the chain was asked where it can start, {"range": ...} for what was run, {"used": True}
    when the plug-ins have run and the whole song needs them fresh.

    Where the piece starts, in the order tried: a run-in before the change (a chain that can start in sound), the
    last pause of the song before the change (one that can start in a pause), the song's start (any chain: that
    is the whole run, stopped early)."""
    rate, frames = int(job["rate"]), int(job["frames"])
    found: dict[str, Any] = {}
    audio = host.read_audio(job["input"], frames) if job.get("input") else None
    keys = {i: host.read_audio(file, frames) for i, file in (job.get("keys") or {}).items()}
    best: tuple[tuple[int, int] | None, dict[str, Any], np.ndarray | None, dict[str, np.ndarray]] | None = None
    for before in job["before"]:
        if (before.get("input") is None) != (audio is None) or set(before.get("keys") or {}) != set(keys):
            continue
        was = host.read_audio(before["input"], frames) if before.get("input") else None
        was_keys = {i: host.read_audio(file, frames) for i, file in (before.get("keys") or {}).items()}
        where = union(
            [
                changed(was, audio) if was is not None and audio is not None else None,
                changed_notes(before.get("notes") or (), job.get("notes") or (), float(job["tempo"]), rate),
                *(changed(was_keys[i], keys[i]) for i in keys),
            ]
        )
        if best is None or where is None or (best[0] is not None and where[1] - where[0] < best[0][1] - best[0][0]):
            best = (where, before, was, was_keys)
        if where is None:
            break
    if best is None:
        return None, found
    where, before, was, was_keys = best
    old = host.read_audio(before["output"], frames)
    if where is None:  # another fingerprint and the same sound (a clip moved under silence)
        return old, {"range": {"first": 0, "last": 0, "tries": 0}}
    join = int(JOIN_S * rate)
    if where[1] + join + int(TAIL_S * rate) - max(0, where[0] - join - int(RUN_IN_S * rate)) > MOST * frames:
        return None, found
    known = job.get("steady")
    if start_of(known) is None and ((known or {}).get("sound") is None or (known or {}).get("pause") is None):
        known, used = steady({**job, "notes": before.get("notes") or ()}, opened, was, was_keys, old, known)
        found["steady"] = known
        if used:
            fresh()  # the piece that counts is made by plug-ins that have run nothing
    assert known is not None
    start = start_of(known)
    starts: list[int] = []
    if start == "sound":  # the run-in that held when the chain was asked, then four times that
        for run_in in (float(known.get("run_in", RUN_IN_S)), 4 * float(known.get("run_in", RUN_IN_S))):
            starts.append(max(0, (where[0] - join - int(run_in * rate)) // BLOCK * BLOCK))
    if start is not None:
        pause = pause_before(pauses([audio, was, old, *keys.values(), *was_keys.values()], rate), where[0] - join)
        if pause is not None:
            starts.append(pause)
    starts.append(0)
    tail = TAIL_S
    tries = 0
    for first in sorted(set(starts), reverse=True):
        while True:
            last = min(frames, where[1] + join + int(tail * rate))
            if last - first > MOST * frames:
                break
            if tries:
                fresh() if start is None else reset(opened)
            found["used"] = True  # from here on the plug-ins are no longer as they were opened
            piece = run(job, opened, first, last, audio, keys)
            tries += 1
            head, end = joined(old, piece, first, where, rate)
            if head < MATCH and end < MATCH and last < frames and apart(old[:, last - join : last], 0.0) < LOUD:
                # The tail ends in a pause of a song that goes on. Two silences are the same whatever the plug-ins
                # still remember (a compressor not yet let go): where sound comes back within FORGET_S the join
                # has to hold there. After a longer pause it is taken as it is, and that is not proved.
                later = np.flatnonzero(np.abs(old[:, last : last + int(FORGET_S * rate)]).max(axis=0) >= LOUD)
                if len(later):
                    tail = (last + int(later[0]) + 2 * join - where[1]) / rate
                    continue
            if head < MATCH and end < MATCH:
                out = np.array(old)
                begin = max(first, where[0] - join)
                out[:, begin:last] = piece[:, begin - first :]
                found["range"] = {
                    "first": first, "last": last, "changed": list(where), "run_in": round((where[0] - first) / rate, 3),
                    "tail": round((last - where[1]) / rate, 3), "head": head, "end": end, "tries": tries,
                }  # fmt: skip
                found.pop("used")
                return out, found
            if head >= MATCH:
                break  # it cannot start here: further back
            tail *= 2
    return None, found
