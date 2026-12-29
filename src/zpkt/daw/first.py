"""The edited place first: what an edit sounds like there, before the song is rendered.

    zpkt daw keep                                          # the plug-ins stay open: this needs them
    zpkt daw render SONG --variant "kick: cut 64 65"       # says "first: ..." with a file of the bars around beat 64
    zpkt daw render SONG --variant "..." --play            # and plays it (on a Mac)
    zpkt daw render SONG --variant "..." --hear 128        # another place than the one that was edited

A render answers when the whole song is made, and what an edit changes can go on to the song's end: a fader changes
all of it, and Serum 2 plays every note after a new one a little differently. Who made the edit wants to hear one
place. So that place is made first, from a bar before it (`stretch`), and only it:

- **Where** it is comes from the project as it was rendered last and as it is now (`place`).
- **Sums, faders, clips and devices of Live's** are worked out over the stretch alone, as a render does it
  (`render.Render.worked_out`), from `LEAD_S` before it, so a filter has run in where listening starts.
- **Each plug-in** goes on from the last mark before the edit (`kept.Seat.listen`): it stands there as it does when the
  song plays through. Only a plug-in with no mark near starts `kept.RUN_IN_S` before it instead.
- **In pieces.** The stretch is made in rounds, each a bit longer than the last, and a plug-in goes on in each where it
  stopped. While the last plug-in makes one piece, the first makes the next. So the first piece is there soon.

**The song** is there at the same time where it goes on as before after the edit (`First.joined`): a cut, a note, a knob
in one bar. The stretch is made a little longer, until it has been the same as the song of before for `HOLD_S`, in what
goes out and in every plug-in. Then the song is that of before with the stretch in it. Its plug-ins hear the edit once
nobody waits (`render.Render.catch_up`), and the song is proved as every quick one is (`keep.Prover`). Where it does
not go on as before, it is played on to the song's end in the same way, all plug-ins at once, each a little behind the
one before it. Only if some device had not run in is the song rendered as if the stretch had never been.
"""

from __future__ import annotations

import copy
import shutil
import subprocess
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from itertools import chain, islice, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from zpkt.daw import drumrack, edits, host, kept, native
from zpkt.daw.jobs import Job, OursJob
from zpkt.daw.model import Clip, Device, Project, Rack, Track

if TYPE_CHECKING:
    from zpkt.daw.keep import House
    from zpkt.daw.render import Render

LEAD_S = 2.0
PIECEWISE = {"mix": 0.0, "clips": 1.0, "fader": 1.0, "send": 1.0, "refader": 0.0}  # jobs that remember nothing: a
# round works out only what is new, from so many seconds before it (an edge or a glide can begin there)
PIECE_S = 0.5  # of the first round, after the edit begins; each next one is twice as long
BAR = 4.0  # beats
MOST_BARS = 4  # of an edit are listened to, and one after it
AHEAD = 512  # frames: more than any device of Live's looks ahead (its Compressor: 10 ms)
HOLD_S = 2.0  # the stretch is the song of before again once it has been that for so long: longer than an echo takes
ROUNDS = 3  # so many are under way at once while it goes on, a plug-in in one and the next plug-in in the one before
LONGEST_S = 16.0  # of a round
APART_S = 15.0  # an edit in two places so far from each other: what lies between them is not played
SAME = 1e-6  # beats, or anything else that is a number


class NotHere(RuntimeError):
    """This place cannot be made ahead of the song. Says why."""


# ---- where ------------------------------------------------------------------------------------------------------------


@dataclass
class Place:
    """The beats that an edit changed. `everywhere`: it is heard in the whole song (a fader, a new device), and `begin`
    is where what was drawn leaves its first value, or only where the track that has it first plays. `spans`: each
    stretch of beats that it changed, in no order. `levels`: every device is set as it was, so only what goes into it
    can make it sound different."""

    begin: float
    end: float
    everywhere: bool = False
    levels: bool = field(default=False, compare=False)
    spans: list[tuple[float, float]] = field(default_factory=list, compare=False, repr=False)

    def parts(self, apart: float) -> list[Place]:
        """The same as places that are so many beats from each other, or more."""
        out = list[Place]()
        for a, b in sorted(self.spans or [(self.begin, self.end)]):
            if out and a - out[-1].end < apart:
                out[-1].end = max(out[-1].end, b)
            else:
                out.append(Place(a, b))
        return out


def _alike(one: Any, other: Any) -> bool:
    if isinstance(one, float | int) and isinstance(other, float | int):
        return abs(one - other) < SAME
    return bool(one == other)


def _sounds_as(one: Clip | None, other: Clip | None) -> bool:
    """Do two pieces of clips that lie on the same beats play the same?"""
    if one is None or other is None:
        return one is other
    names = ({*one} | {*other}) - {"edge_in", "edge_out", "fade_in", "fade_out", "id", "name", "color"}
    return all(_alike(one.get(name), other.get(name)) for name in names)


def _clips(before: Sequence[Clip], after: Sequence[Clip], tempo: float) -> list[tuple[float, float]]:
    """The beats on which two states of a track's audio clips do not play the same."""
    before, after = [c for c in before if c not in after], [c for c in after if c not in before]
    edges = sorted({edge for c in (*before, *after) for edge in (c["start"], c["end"])})
    out = []
    for a, b in pairwise(edges):
        if b - a > SAME:
            one, other = (
                next((edits.part(c, a, b, tempo) for c in clips if c["start"] < b - SAME and c["end"] > a + SAME), None)
                for clips in (before, after)
            )
            if not _sounds_as(one, other):
                out.append((a, b))
    return out


def _notes(before: Sequence[Clip], after: Sequence[Clip]) -> list[tuple[float, float]]:
    """The beats of the notes that only one of two states of a track plays."""
    from zpkt.daw.render import expand_notes

    def played(clips: Sequence[Clip]) -> set[tuple[float, ...]]:
        end = max((c["end"] for c in clips), default=0.0)
        return {tuple(round(value, 6) for value in note) for note in expand_notes(clips, 0.0, end)}

    return [(note[1], note[1] + note[2]) for note in played(before) ^ played(after)]


def _value(events: Sequence[Sequence[Any]], beat: float, after: bool) -> Any:
    """What an envelope holds right after a beat, or right before it."""
    past = [e for e in events if e[0] <= beat + SAME] if after else [e for e in events if e[0] < beat - SAME]
    rest = events[len(past) :]
    if not past or not rest:
        return (past[-1] if past else rest[0])[1]
    (t0, v0), (t1, v1) = past[-1], rest[0]
    if isinstance(v0, bool) or not isinstance(v0, float | int) or t1 <= t0:
        return v0
    return v0 + (v1 - v0) * (beat - t0) / (t1 - t0)


def _drawn(before: Sequence[Sequence[Any]], after: Sequence[Sequence[Any]], end: float) -> list[tuple[float, float]]:
    """The beats on which two envelopes of one thing are apart."""
    beats = sorted({0.0, end, *(float(e[0]) for e in (*before, *after) if 0 < e[0] < end)})
    return [
        (a, b)
        for a, b in pairwise(beats)
        if not _alike(_value(before, a, True), _value(after, a, True))
        or not _alike(_value(before, b, False), _value(after, b, False))
    ]


def _devices(devices: Iterable[Device]) -> Iterator[Device]:
    """A chain's devices, and after each Drum Rack those on its pads."""
    for device in devices:
        yield device
        yield from drumrack.devices(device["rack"]) if "rack" in device else ()


def _envelopes(track: Track) -> dict[str, list[list[Any]]]:
    """Every envelope of a track, by what it moves."""
    out = {f"mixer {what}": events for what, events in (track.get("moves") or {}).items()}
    out |= {f"send {what}": events for what, events in (track.get("send_moves") or {}).items()}
    for k, device in enumerate(_devices(track["devices"])):
        for move in device.get("moves") or []:
            out[f"{k} {move.get('param')} {move['path']}"] = move["events"]
        if device.get("switch"):
            out[f"{k} switch"] = device["switch"]
    return {what: events for what, events in out.items() if events}


def _leaves(events: Sequence[Sequence[Any]]) -> float | None:
    """The beat at which an envelope first leaves the value it starts with."""
    held = [e for e in events if _alike(e[1], events[0][1])]
    return None if len(held) == len(events) else next(float(e[0]) for e in events if not _alike(e[1], events[0][1]))


def _rest(track: Track) -> dict[str, Any]:
    """What else a track sounds by."""
    held = {k: v for k, v in track.items() if k in ("group", "out", "volume", "pan", "on", "sends", "pre")}
    drop = ("moves", "switch", "xml", "print", "drawn", "automated", "automation", "followed", "rack")
    devices = [{k: v for k, v in d.items() if k not in drop} for d in _devices(track["devices"])]
    return {**held, "devices": devices, "racks": [_bare(d["rack"]) for d in track["devices"] if "rack" in d]}


def _set_as(track: Track) -> tuple[Any, ...]:
    """What the devices of a track are, and how they are set as the song goes."""
    rest, moved = _rest(track), {k: v for k, v in _envelopes(track).items() if not k.startswith(("mixer ", "send "))}
    return rest["devices"], rest["racks"], moved


def _bare(rack: Rack) -> list[dict[str, Any]]:
    """A Drum Rack less the devices on its pads."""
    return [
        {**{k: v for k, v in pad.items() if k not in ("devices", "rack")}, "rack": _bare(pad["rack"])}
        if "rack" in pad
        else {k: v for k, v in pad.items() if k != "devices"}
        for pad in rack["pads"]
    ]


def place(before: Project, after: Project) -> Place | None:
    """Where the second state of a project sounds different from the first (None: nowhere)."""
    end = max(before.end_beat(), after.end_beat())
    was = {track["id"]: track for track in before.tracks}
    spans, everywhere, begins = list[tuple[float, float]](), list[Track](), list[float]()
    for track in after.tracks:
        old = was.get(track["id"])
        if old is None:
            everywhere.append(track)
            continue
        audio, midi = (
            [[c for c in t["clips"] if c["kind"] == kind] for t in (old, track)] for kind in ("audio", "midi")
        )
        spans += _clips(audio[0], audio[1], after.tempo)
        if midi[0] != midi[1]:
            spans += _notes(midi[0], midi[1])
        one, other = _envelopes(old), _envelopes(track)
        for what in ("volume", "pan", "on"):  # a fader that gets an envelope stood still until now
            name = f"mixer {what}"
            if name in {*one} ^ {*other}:
                one.setdefault(name, [[0.0, old[what]]])
                other.setdefault(name, [[0.0, track[what]]])
        if {*one} != {*other} or _rest(old) != _rest(track):
            everywhere.append(track)
            begins += [beat for what in {*other} - {*one} if (beat := _leaves(other[what])) is not None]
        for what in {*one} & {*other}:
            spans += _drawn(one[what], other[what], end) if one[what] != other[what] else []
    if everywhere:
        begins += [a for a, _b in spans]
        starts = [c["start"] for track in everywhere for c in track["clips"]]
        levels = all(track["id"] in was and _set_as(was[track["id"]]) == _set_as(track) for track in after.tracks)
        return Place(min(begins or starts, default=0.0), end, everywhere=True, levels=levels)
    return Place(min(a for a, _b in spans), max(b for _a, b in spans), spans=spans) if spans else None


def stretch(where: Place, hear: float | None = None) -> tuple[float, float, float]:
    """What of the song to listen to: from which beat, where in it the edit begins, and until which beat. It starts one
    to two bars before the edit, on a bar."""
    begin = where.begin if hear is None else hear
    long = min(max(where.end - begin, 0.0) if not where.everywhere else 2 * BAR, MOST_BARS * BAR)
    return max(0.0, (begin // BAR - 1) * BAR), begin, begin + long + BAR


# ---- the sound --------------------------------------------------------------------------------------------------------


class Onward(host.Hosted):
    """A device of Live's in our version, given the same stretch of a sound again and again, a little longer each time:
    it works out only what is new. The last `late` frames of what it is given are not the song's yet."""

    transport = True

    def __init__(self, fx: host.HostedNative, late: int) -> None:
        self.settings, self.rate, self.name, self.late = fx.device["native"], fx.rate, fx.name, max(late, AHEAD)
        self.key: np.ndarray | None = None
        self._memory = native.Memory()
        self._heard = self._at = 0  # so far what it was given is the song's, and so far its sound is
        self._made = host.Grown()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[host.Note] = ()
    ) -> np.ndarray:
        fed = host.seen(audio if audio is not None else np.zeros((2, frames), dtype=np.float32), 0, frames)
        key = host.seen(self.key, 0, frames) if self.key is not None else None
        made = self._made.room(frames)

        def play(begin: int, end: int, memory: native.Memory, last: bool) -> np.ndarray:
            heard = key[:, begin:end] if key is not None else None
            return native.run(self.settings, fed[:, begin:end], self.rate, heard, memory, last)

        sure = max(self._heard, frames - self.late)
        if sure > self._heard:
            piece = play(self._heard, sure, self._memory, False)
            made[:, self._at : self._at + piece.shape[1]] = piece
            self._heard, self._at = sure, self._at + piece.shape[1]
        if frames > sure:
            made[:, self._at : frames] = play(sure, frames, self._memory.copy(), True)
        return made[:, :frames]


class Beside(host.Hosted):
    """Chains side by side, or the pads of a drum rack, in the same way: only what is new is summed."""

    transport = True

    def __init__(self, fx: host.HostedParallel | host.HostedRack, late: int) -> None:
        self.fx, self.rate, self.name, self.is_instrument, self.late = fx, fx.rate, fx.name, fx.is_instrument, late
        self._made, self._done = host.Grown(), 0
        self._held: dict[Any, Any] = {}

    def inner(self) -> list[host.Hosted]:
        return self.fx.inner()

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[host.Note] = ()
    ) -> np.ndarray:
        made, at = self._made.room(frames), min(self._done, frames)
        new = self.fx.onward(at, self._held, audio, frames=frames, tempo=tempo, start_beat=start_beat, notes=notes)
        made[:, at:frames] = new
        self._done = max(self._done, frames - self.late)
        return made[:, :frames]


class First:
    """Some beats of the song as a render would make it, ahead of the render."""

    def __init__(
        self, render: Render, house: House, goals: Sequence[str], beats: tuple[float, float, float],
        everywhere: bool = False, was: Sequence[np.ndarray] = (), over: float = 0.0, rest: Sequence[Place] = (),
        levels: bool = False,
    ) -> None:  # fmt: skip
        """`beats`: a `stretch`. `everywhere`: the edit is heard before it too (`Place`). `was`: each goal's sound in the
        song before the edit, to come to `joined`; `over` is the beat at which the edit ends. `rest`: other places
        that it changes, further on. Where the song is as before until the next of them, it is `joined` without them, and
        they are left in `rest`."""
        self.render, self.house, self.goals, self.everywhere = render, house, list(goals), everywhere
        begin, edit, end = beats
        rate, spb = render.rate, 60.0 / render.tempo
        first = max(0, round((begin - render.start) * spb * rate))
        self.edit = max(first, round((edit - render.start) * spb * rate))
        self.end = min(round((end - render.start) * spb * rate), render.frames)
        self.first = first
        self.begin = max(0, first - int(LEAD_S * rate)) // host.BLOCK * host.BLOCK  # where making it begins
        self.beat = render.start + self.begin / rate / spb
        if first >= self.end:
            raise NotHere("the song ends before that place")
        self.was, self.over = list(was), max(self.end, round((over - render.start) * spb * rate))
        self.rest, self.levels = list(rest), levels
        self.joined: list[np.ndarray] = []  # each goal's sound in the whole song, once `pieces` has ended (or none)
        self.taken = False  # the plug-ins hold the joined song
        self.why = ""  # what kept it from being joined to the song of before, where something did
        self.jobs = self._needed()
        self._exacting = house.exacting(render.jobs)
        self._cached: dict[str, np.ndarray] = {}
        self._sounds: dict[str, np.ndarray] = {}  # what a job of `PIECEWISE` has made
        self._done: dict[str, int] = {}  # and so many frames of it are the song's
        self._opened: list[host.Hosted] = []
        self._chains: dict[str, list[host.Hosted]] = {}
        self._late: dict[str, int] = {}  # so many frames at the end of a job's sound are not made yet

    def _needed(self) -> list[Job]:
        """What has to be worked out, inputs before what hears them."""
        from zpkt.daw.keep import keepable
        from zpkt.daw.render import arithmetic

        out, seen = list[Job](), set[str]()

        def walk(fp: str) -> None:
            if fp in seen or self.render.have(fp):
                return
            seen.add(fp)
            job = self.render.jobs[fp]
            for dep in job["deps"]:
                walk(dep)
            if job["kind"] == "live":
                raise NotHere(f"{job['track_name']} has a stage that only Live can make")
            if job["kind"] == "ours" and not arithmetic(job) and not keepable(job["devices"]):
                raise NotHere(f"{job['track_name']} has a plug-in that cannot be kept open")
            out.append(job)

        for fp in self.goals:
            walk(fp)
        return out

    def _open(self) -> None:
        blobs = self.render.project.dir / "blobs"
        opened = {}
        for heavy in [job for job in self.jobs if job["kind"] == "ours"]:
            opened[heavy["fp"]] = self.house.open_chain(heavy["devices"], blobs, self.render.rate)
            self._opened += opened[heavy["fp"]]
        for job in self.jobs:
            late = max((self._late.get(dep, 0) for dep in job["deps"]), default=0)
            if job["kind"] == "ours" and job["fp"] in opened:
                self._chains[job["fp"]], late = self._ahead(opened[job["fp"]], late, job)
            self._late[job["fp"]] = late + AHEAD * (job["kind"] == "ours")

    def _ahead(
        self, chain: Sequence[host.Hosted], late: int, job: OursJob, inside: bool = False
    ) -> tuple[list[host.Hosted], int]:
        """A chain that is open, each plug-in in it as a `kept.Listening`, and how late its sound is."""
        from zpkt.daw.keep import Lent

        out, lag = list[host.Hosted](), 0
        for fx in chain:
            if isinstance(fx, Lent):
                notes = job["notes"] if not out and not inside else ()
                heed = self.begin if self.everywhere else self.first
                fx.fx.exacting = job["fp"] in self._exacting
                fx = kept.Listening(
                    fx.fx, fx.moves, 0 if inside else lag, notes, begin=self.begin, heed=heed,
                    frames=self.render.frames, start_beat=self.render.start, late=late,
                )  # fmt: skip
                lag, late = lag + fx.delay, late + fx.delay + host.BLOCK
            elif isinstance(fx, host.HostedParallel):
                fx = copy.copy(fx)
                made = [self._ahead(row, late, job, inside=True) for row in fx.opened]
                fx.opened, late = [row for row, _late in made], max(late for _row, late in made)
                fx = Beside(fx, late)
            elif isinstance(fx, host.HostedRack):
                fx = copy.copy(fx)
                fx.opened, late = self._pads(fx.opened, late, job)
                fx = Beside(fx, late)
            else:
                if isinstance(fx, host.HostedNative) and not (fx.device.get("moves") or fx.device.get("switch")):
                    fx = Onward(fx, late)
                late += AHEAD
            out.append(fx)
        return out, late

    def _pads(self, opened: list[dict[str, Any]], late: int, job: OursJob) -> tuple[list[dict[str, Any]], int]:
        out, latest = [], late
        for pad in opened:
            rack, after = self._pads(pad["rack"], late, job) if pad["rack"] else (None, late)
            devices, after = self._ahead(pad["devices"], after, job, inside=True)
            out.append({"devices": devices, "rack": rack})
            latest = max(latest, after)
        return out, latest

    @property
    def _opened_as(self) -> Iterator[host.Hosted]:
        return chain.from_iterable(self._chains.values())

    def _slice(self, fp: str) -> np.ndarray:
        """The stretch of a sound that is in the cache."""
        if fp not in self._cached:
            self._cached[fp] = self.render.piece(fp, self.begin, self._until)
        return self._cached[fp]

    def _work(
        self, job: Job, sound: dict[str, Future[np.ndarray]], before: Future[np.ndarray] | None, frames: int
    ) -> np.ndarray:
        """One job's sound, `frames` long from where making it begins."""

        def load(fp: str) -> np.ndarray:
            return sound[fp].result()[:, :frames] if fp in sound else self._slice(fp)[:, :frames]

        if before is not None:
            before.result()
        if job["fp"] not in self._chains and job["kind"] in PIECEWISE:
            return self._add(job, load, frames)
        if job["fp"] not in self._chains:
            return self.render.worked_out(job, load, self.beat, frames)
        assert job["kind"] == "ours"
        audio = load(job["input"]) if job["input"] else None
        gone = self.beat - self.render.start
        notes = [[pitch, at - gone, long, velocity] for pitch, at, long, velocity in job["notes"]]
        for k, (device, fx) in enumerate(zip(job["devices"], self._chains[job["fp"]], strict=True)):
            key = job["keys"].get(str(k))
            if device.get("switch") and isinstance(fx, Beside):  # it is given pieces then, not all of it each time
                fx = fx.fx
            if key and isinstance(fx, host.HostedNative | Onward):
                fx.key = load(key)
            audio = host.play(
                fx, device, audio, frames=frames, rate=self.render.rate, tempo=self.render.tempo, start_beat=self.beat,
                notes=notes if not k else (),
            )  # fmt: skip
        assert audio is not None
        return audio

    def _add(self, job: Job, load: Callable[[str], np.ndarray], frames: int) -> np.ndarray:
        """What a job that remembers nothing makes, as far as it has not made it in an earlier round."""
        fp, room = job["fp"], self._until - self.begin
        made, done = self._sounds.get(fp), self._done.get(fp, 0)
        if made is None or made.shape[1] < room:  # an earlier round may still be listened to: it keeps its own
            more = np.zeros((2, room), dtype=np.float32)
            if made is not None:
                more[:, :done] = made[:, :done]
            made = self._sounds[fp] = more
        at = max(0, done - int(PIECEWISE[job["kind"]] * self.render.rate))
        beat = self.beat + at / self.render.rate * self.render.tempo / 60.0
        new = self.render.worked_out(job, lambda dep: load(dep)[:, at:], beat, frames - at)
        made[:, done:frames] = new[:, done - at :]
        self._done[fp] = max(done, frames - self._late[fp])
        return made[:, :frames]

    def pieces(self) -> Iterator[list[np.ndarray]]:
        """The stretch in pieces, one after another, each a list with a sound for every goal."""
        rate = self.render.rate
        try:
            self._open()
            late = max((self._late.get(fp, 0) for fp in self.goals), default=0)
            ends, step = [min(self.edit + int(PIECE_S * rate), self.end)], int(PIECE_S * rate)
            while ends[-1] < self.end:
                step *= 2
                ends.append(min(ends[-1] + step, self.end))
            self._until = min(ends[-1] + late, self.render.frames)
            with ThreadPoolExecutor(64, thread_name_prefix="daw-first") as pool:
                going = dict[str, Future[np.ndarray]]()

                def begin(end: int) -> dict[str, Future[np.ndarray]]:
                    """Have every job go on until this frame."""
                    nonlocal going
                    frames, before, going = min(end + late, self._until) - self.begin, going, {}
                    for job in self.jobs:  # what it waits for has been handed to the pool before it
                        work = partial(self._work, job, dict(going), before.get(job["fp"]), frames)
                        going[job["fp"]] = pool.submit(work)
                    return going

                at = self.first
                for end, sound in zip(ends, [begin(end) for end in ends], strict=True):
                    yield [piece[:, at - self.begin : end - self.begin] for piece in self._made(sound)]
                    at = end
                new = [listening.name for listening in _listening(self._opened_as) if not listening.right()]
                if self.was and new:
                    self.why = f"{', '.join(new)} had to run in"
                elif self.was:
                    self._go_on(begin, late)
                    for listening in _listening(self._opened_as):
                        listening.stop()  # rounds that nobody waits for any more
                    if self.joined:
                        took = pool.map(kept.Listening.accept, _listening(self._opened_as))
                        self.taken = all([*took])
                    pool.shutdown(wait=False, cancel_futures=True)
        finally:
            for listening in _listening(self._opened_as):
                listening.close()
            for fx in self._opened:
                fx.close()

    def _made(self, sound: dict[str, Future[np.ndarray]]) -> list[np.ndarray]:
        return [sound[fp].result() if fp in sound else self._slice(fp) for fp in self.goals]

    def _go_on(self, begin: Callable[[int], dict[str, Future[np.ndarray]]], late: int) -> None:
        """From the end of the stretch on, until each goal is the song of before again, or else to the song's end. Both
        give the whole song (`joined`), but for what the `rest` changes in it."""
        rate, song, waiting = self.render.rate, self.render.frames, deque[tuple[int, dict[str, Future[np.ndarray]]]]()
        self._until = song
        self._cached.clear()
        for listening in _listening(self._opened_as):
            listening.settles, listening.over = True, self.end if self.levels else self.over
        ends, first, end = self._later(late), True, self.end
        while True:
            for end in islice(ends, ROUNDS - len(waiting)):
                waiting.append((end, begin(end)))
            if not waiting:  # the next place comes before it is as before: they are one
                at, self.over = max(end, self.end), max(self.over, self._frame(self.rest.pop(0).end))
                for listening in _listening(self._opened_as):
                    listening.over = self.over
                ends = self._later(late, at)
                continue
            end, sound = waiting.popleft()
            made = [piece[:, self.first - self.begin : end - self.begin] for piece in self._made(sound)]
            if first and not self._began_alike(made):
                return
            first = False
            if end == song or (end >= self.over + int(HOLD_S * rate) and self._goes_on(made)):
                for was, now in zip(self.was, made, strict=True):
                    whole = np.array(was)
                    whole[:, self.first : self.first + now.shape[1]] = now
                    self.joined.append(whole)
                return

    def _frame(self, beat: float) -> int:
        return round((beat - self.render.start) * 60.0 / self.render.tempo * self.render.rate)

    def _later(self, late: int, at: int | None = None) -> Iterator[int]:
        """Where the rounds after the stretch end: close together at first, since most edits are over soon. None goes
        into the next place of the `rest`."""
        at, step, rate = self.end if at is None else at, self.render.rate, self.render.rate
        until = self._frame(self.rest[0].begin) if self.rest else self.render.frames
        while at + step + late + rate < until:
            at += step
            yield at
            if at - self.end >= 8 * rate:
                step = min(2 * step, int(LONGEST_S * rate))
        if not self.rest:
            yield self.render.frames

    def _began_alike(self, made: Sequence[np.ndarray]) -> bool:
        """Is the stretch the song of before until shortly before the edit? If not, some device had not run in. (A device
        that looks ahead, and a plug-in with a delay, answer an edit before it comes.) Silence will do: nothing is left
        there of what a device would have to remember."""
        rate = self.render.rate
        long = min(self.edit - self.first - rate // 4, int(HOLD_S * rate))
        for was, now in zip(self.was, made, strict=True):
            before = was[:, self.first : self.first + long]
            if long > host.BLOCK and not kept.alike_for(before, now[:, :long], rate, silence=True):
                self.why = f"what comes before the edit is {_far(before, now[:, :long])}"
                return False
        return True

    def _goes_on(self, made: Sequence[np.ndarray]) -> bool:
        """Is this stretch of each goal the song of before again at its end, and every plug-in back where it was?"""
        long = int(HOLD_S * self.render.rate)
        for was, now in zip(self.was, made, strict=True):
            end = self.first + now.shape[1]
            before = was[:, self.first : end]
            if not kept.alike_for(before[:, -long:], now[:, -long:], self.render.rate) and not kept.gone_quiet(
                before, now, self.render.rate
            ):
                self.why = f"the song itself is {_far(before[:, -long:], now[:, -long:])}"
                return False
        for fx in _listening(self._opened_as):
            if not fx.goes_on(HOLD_S):
                self.why = f"{fx.name} is not as before"
                return False
        self.why = ""
        return True


def _far(was: np.ndarray, now: np.ndarray) -> str:
    far = kept.apart_db(was, now)
    return "silent, as before" if far is None else f"{far:.0f} dB from the one before"


_last: dict[str, Project] = {}  # each project's state as it was rendered last in this process, by its folder
_spot: dict[str, float] = {}  # and the beat that was listened to
joined: set[str] = set()  # the fingerprints of songs that were joined to the one of before
off: set[str] = set()  # the projects in which one of them turned out to be another (keep.Prover)


@dataclass
class Heard:
    """The edited place of one track, as a file."""

    name: str
    file: Path
    begin: float  # the beats it plays
    end: float
    seconds: float  # that making it took
    soon: float  # and its first piece


def hear(
    render: Render, house: House, names: Sequence[str], say: Callable[[str], None], *, at: float | None = None,
    play: bool = False, saved: Project | None = None, before: Project | None = None, apart: bool = False,
    tell: Callable[[Heard], object] = lambda _heard: None,
) -> list[Heard]:  # fmt: skip
    """Before `render` makes the song: a file with the edited place for each of these tracks, in the beats that were
    asked for. None where nobody knows of an edit there, or where it cannot be made; that is said. `at` is another
    beat to listen to. The edit is what is new since `before`; without that, since the last time here, and the first
    time since `saved`, the project without its edits.
    `apart`: each edit has a file of its own, for who shows more than the last one. `tell` gets each file as soon as it
    is there. After that the song may still be made from it (`First.joined`): `render` then has it."""
    began, project = time.perf_counter(), render.project
    folder = str(project.dir)
    before, _last[folder] = before or _last.get(folder, saved), project
    where = place(before, project) if before is not None else None
    if at is None and where is not None:
        at = _spot.get(folder, where.begin) if where.everywhere else where.begin
        if where.everywhere and not render.asked_start <= at < render.asked_end:
            at = render.asked_start
    if at is None or not render.asked_start <= at < render.asked_end:
        return []
    _spot[folder] = at
    goals = {name: fp for name in names if (fp := render.post(project.track(name)))}
    parts = [where or Place(at, at, everywhere=True)]
    if not parts[0].everywhere and at == parts[0].begin:
        parts = parts[0].parts(APART_S * project.tempo / 60.0)
    begin, at, end = stretch(parts[0], at)
    begin, end = max(begin, render.asked_start), min(end, render.asked_end)
    try:
        was, over = [], end
        if before is not None and where is not None and not where.everywhere and folder not in off:
            was, over = _before(render, before, list(goals)), parts[0].end
        made = First(
            render, house, list(goals.values()), (begin, at, end), where is None or where.everywhere, was, over,
            parts[1:],
        )  # fmt: skip
        if not made.jobs and not play:
            return []  # the song itself is there as soon
        pieces, soon, out = list[list[np.ndarray]](), 0.0, list[Heard]()
        for piece in made.pieces():
            took = time.perf_counter() - began
            soon = soon or took
            pieces.append(piece)
            if sum(p[0].shape[1] for p in pieces) < made.end - made.first:
                continue
            for k, (name, fp) in enumerate(goals.items()):
                sound = np.concatenate([p[k] for p in pieces], axis=1)
                file = render.write_first(name, sound, fp if apart else "")
                out.append(Heard(name, file, begin, end, took, soon))
                tell(out[-1])
                if play and not k:
                    _play(file)
        if before is not None and where is not None and where.levels and folder not in off:
            # All of the song is another now. A render cuts it into stretches for each plug-in, but not for one that is
            # never as before again (`kept.touchy`). There all plug-ins play at once, each a little behind the last.
            was = _before(render, before, list(goals)) if house.exacting(render.jobs) else []
            if was:
                spot = (render.asked_start, render.asked_start, min(render.asked_start + 2 * BAR, render.asked_end))
                made = First(render, house, list(goals.values()), spot, False, was, render.end, levels=True)
                for _piece in made.pieces():
                    pass
        while made.joined and made.rest:  # the song has the edit in its first place now, and so have the plug-ins
            following, held = made.rest[0], made.taken
            made = First(
                render, house, list(goals.values()), stretch(following), False, made.joined, following.end, made.rest[1:]
            )  # fmt: skip
            for _piece in made.pieces():
                pass
            made.taken = made.taken and held
        for fp, song in zip(goals.values(), made.joined, strict=False):
            render.join(fp, song)
            joined.add(fp)
            render.taken |= {fp} if made.taken else set()
    except Exception as exc:  # whatever it is, the song is still to be made
        why = exc if isinstance(exc, NotHere | host.HostError) else f"{type(exc).__name__}: {exc}"
        say(f"the edited place does not come before the song: {why}")
        return []
    there = f"{time.perf_counter() - began:.2f} s in"
    if made.joined and made.levels:
        say(f"the song was played by all plug-ins at once, and is there too, {there}")
    elif made.joined and not made.why:
        say(f"the song goes on as before after that: it is there too, {there}")
    elif made.joined:
        say(f"the song was played to its end, and is there too, {there}: {made.why}")
    elif made.why:
        say(f"the song is rendered after that: {made.why}")
    return out


def _before(render: Render, project: Project, names: Sequence[str]) -> list[np.ndarray]:
    """The sound of these tracks before the edit, where the cache has all of them."""
    state = render.fork(project)
    fps = [state.post(project.track(name)) for name in names]
    return [render.load(fp) for fp in fps if fp] if all(fp and render.have(fp) for fp in fps) else []


def _play(file: Path) -> None:
    player = shutil.which("afplay")
    if player:
        subprocess.Popen([player, str(file)])


def _listening(chain: Iterable[host.Hosted]) -> Iterator[kept.Listening]:
    for fx in chain:
        if isinstance(fx, kept.Listening):
            yield fx
        elif isinstance(fx, host.HostedParallel | host.HostedRack | Beside):
            yield from _listening(fx.inner())
