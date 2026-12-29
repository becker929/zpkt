"""One plug-in kept open between renders, so that an edit costs what it changes and not the song.

    fx = kept.KeptPlugin(device, blobs, rate, cores=10)     # a host.Hosted like any other; it opens in the background
    out = fx.run(audio, frames=n, tempo=153.0, start_beat=0.0)      # the first time: the song
    out = fx.run(edited, frames=n, tempo=153.0, start_beat=0.0)     # again: only where `edited` is another sound

The plug-in lives in a process of its own (its seat), opened, warm and never run there. What runs is a fork of that
process: a copy of the open plug-in, made in milliseconds, that starts from the same memory every time. So nothing
of one render is left in the next, and nothing is opened twice. Three things follow from it.

**Marks.** While a fork renders the song it forks again every `MARK_S` seconds. That copy stops there and waits: it
is the plug-in as it stands at that place of the song, with its tails, its envelopes and its slow motions.

**Only what changed.** The next render's input is compared with the last one's. Rendering starts from the last mark
before the first difference and goes on until the output is the old output again, after the last difference. The
rest is taken from before.

**Stretches.** Where much has changed (the first render, a fader before the plug-in), the changed part is cut into
one stretch a core, each played by a fork of its own. A stretch starts from a mark where there is one: a reverb whose
motion runs from when it was opened stands at the right point of it. Else it starts from the plug-in as it was opened.

**Joins.** Nothing of this is taken on trust. A stretch that starts in the middle of the song has not heard what came
before, so at first it sounds different. The stretch before it plays on into its place, and the two are compared all
the while. Where they have been the same for a second, to within float rounding (`JOIN_DB`), the later one takes
over. A new piece meets the old output the same way. Where two do not meet, the one before simply plays on through
the other's place, as in a render in one piece, and tries the next one. Some plug-ins only ever forget in a pause of
the music (Dist COLDFIRE), so stretches start in one where there is one near. What was learned is noted for the next
time (`plugins.json`).

**Silence.** A plug-in that is given nothing and has sounded no more for `QUIET_S` stays silent until it is given
something again. So the rest of a long pause is not played: a stretch goes on from a mark near its end. That mark has
heard the song as it was before, but nothing sounded of it any more either (`Seat._come_to_rest`). One that makes a
sound by itself, or whose echo lasts, is played through the pause.

An output that is the old one again to within `TRIM_DB` keeps the old samples, and an input that differs from the
last one by less than `HEARD_AS_ONE` is the last one. So a rounding of the last bit is not a change for every plug-in
after it.

**Where that is not exact enough.** Some distortions turn a change of the last bit into one of -50 dB, much later in
the song too (Dist COLDFIRE in HW003). In such a plug-in's chain and in all that comes before it nothing is rounded:
a stretch is joined only where it is the same to `EXACT_JOIN_DB` (`Seat.exacting`, `keep.House.exacting`), and the
rest plays on to the song's end. Which plug-ins do that is found out by the first proof that shows a difference
(`touchy`). Also, what is held after a render made of stretches is made once more in one piece while nobody waits
(`KeptPlugin.afresh`): the next edit starts from there, and what a join left would stay in every one after it.

**Knobs.** A parameter the song moves (`moves`, a set's envelopes; one that holds still is an envelope of one point)
is a change like any other: rendering starts at the mark before the first place where its value is another one, and a
copy that has heard the old value is told the new one. Nothing is opened again for it.

A join says nothing of what is asleep in the plug-in at that moment. That matters for an instrument: each of its
voices can have a motion of its own, and which voice plays a note depends on all the notes before it. So an
instrument is never cut into stretches. After an edit it plays from the mark before the first change to the song's
end, which is always right. Each time, the seat looks back at whether it could have stopped sooner: whether, once the
sound was the old one again for `SURE_S`, it stayed so to the end. After `PROOFS` times yes and never no, it stops
there.

When forks do not work for a plug-in, or its first render shows that a fork sounds different, its seat renders the
song in one piece and opens the plug-in again.
"""

from __future__ import annotations

import _posixshmem
import contextlib
import json
import mmap
import os
import select
import shutil
import signal
import sys
import tempfile
import threading
import time
import traceback
from bisect import bisect_left
from collections.abc import Callable, Sequence
from multiprocessing import get_context, resource_tracker
from multiprocessing.connection import Connection
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import host, rust_host, vst2, vst3
from zpkt.daw.model import Device, Move, sha

BLOCK = host.BLOCK
MARK_S = 8.0  # a mark every so many seconds of song; half of it for a slow plug-in, twice for a fast one
SLOW, FAST = 60.0, 400.0  # times real time
SEAM_S = 0.5  # two takes are compared in pieces of this length
JOIN_S = 1.0  # so much has to be the same before one takes over from the other
SURE_S = 8.0  # for an instrument
SPARED_S = 2.0  # a silence that spares no more than this is played
QUIET_S = 4.0  # or both have been silent for so long: a drum pad that is not hit any more never sounds the same again
RUN_IN_S = 4.0  # a first listen without a mark near it: the plug-in as it was opened hears so much of the song first
HOT = 6  # so many marks are kept where edits began
FAR_S = 20.0  # a mark further back than this is not near, unless the plug-in plays that
WAIT_S = 0.35  # in no longer than this
JOIN_DB = -100.0  # what counts as the same there: stricter than the whole has to be, since a piece can be lucky
WELL_DB, MORE_S = -130.0, 2.0  # and while it is not even that, it is given a little longer to get there
EXACT_JOIN_DB = float(os.environ.get("ZPKT_JOIN_DB", -200.0))  # and before one that makes much of it (`touchy`)
TRIM_DB = -120.0
REST_S = 2.0  # a plug-in that is listened to is as before again after so long: longer than an echo takes
HEARD_AS_ONE = 1e-7  # -140 dB of full scale: the last bit or two
LISTEN_S = 2.0  # who listens to an edit looks up from it this often: perhaps nobody wants more of it (`Listening.stop`)
HEAR_S = 4.0  # who hears the song while nobody waits looks up from it this often (`KeptPlugin._hear`)
LONGEST_S = 8.0  # nor is a stretch ever made longer than this for a plug-in that forgets slowly
TRIES = 3  # so many stretches that never met, and none that did: starting there is of no use
RULES = 2  # of this file: what was learned under others is not used
PROOFS = 3
PROOF_S = 10.0  # so much of its first render is played once more, by the plug-in itself and not a copy
SHORTEST_S = 2.0  # no stretch is shorter, nor than what the plug-in needs to forget
SAME_DB = -90.0  # zpkt.daw.validate.EXACT_DB
HEARD = 1e-5  # -100 dB: below it a seam is silent and proves nothing (host.SILENCE_PEAK)
STEP = 32 * BLOCK  # a fork looks up from its work this often
STALL_S = 15.0  # a fork that gets nowhere for so long is given up, and forks with it
STOP = -1
NOTHING = {"how": "nothing changed", "from": 0, "to": 0, "stretches": 0}


Piece = tuple[int, int, int, int]  # of a new sound: the fork that made it, the array it is in, from where, to where


class Stuck(RuntimeError):
    """A fork of the plug-in died or hangs."""


def apart_db(one: np.ndarray, other: np.ndarray) -> float | None:
    """How far two takes of one place are from each other, against the first's level. None: both are silent, and
    nothing is known."""
    level = float(np.sqrt(np.mean(np.square(one, dtype=np.float64))))
    left = float(np.sqrt(np.mean(np.square(one - other, dtype=np.float64))))
    if level <= HEARD:
        return None if left <= HEARD else 0.0
    return 20 * float(np.log10(max(left, 1e-15) / level))


def compared(right: np.ndarray, other: np.ndarray, rate: int) -> dict[str, Any]:
    """How far `other` is from `right` as a whole (`apart_db`), and where it is furthest: `worst_s` seconds in, half a
    second that is `worst_db` off."""
    size = int(SEAM_S * rate)
    left = np.square(right - other, dtype=np.float64).sum(axis=0)
    at = int(np.argmax(np.add.reduceat(left, np.arange(0, len(left), size)))) * size
    whole, there = apart_db(right, other), apart_db(right[:, at : at + size], other[:, at : at + size])
    return {
        "apart_db": None if whole is None else round(whole, 1),
        "worst_s": round(at / rate, 1),
        "worst_db": None if there is None else round(there, 1),
    }


def alike_for(
    one: np.ndarray, other: np.ndarray, rate: int, limit: float = JOIN_DB, silence: bool = False
) -> bool:  # fmt: skip
    """Are two takes the same here, in each `SEAM_S`? Silence proves nothing: some of it has to sound, but for one who
    asks for `silence` too."""
    size = max(1, int(SEAM_S * rate))
    found = [apart_db(one[:, at : at + size], other[:, at : at + size]) for at in range(0, one.shape[1], size)]
    known = [apart for apart in found if apart is not None]
    return max(known) < limit if known else silence


def gone_quiet(one: np.ndarray, other: np.ndarray, rate: int, exacting: bool = False) -> bool:
    """Have two takes come to rest: both silent for the last `QUIET_S`, and no further apart than that? Nothing sounds
    that could show it, but what a plug-in still remembers of an edit has died away with its tail."""
    long, least = int(QUIET_S * rate), 1e-9 if exacting else HEARD
    if one.shape[1] < long:
        return False
    one, other = one[:, -long:], other[:, -long:]
    loud = max(np.abs(one).max(initial=0), np.abs(other).max(initial=0))
    return bool(loud <= HEARD and np.abs(one - other).max(initial=0) <= least)


def sounding(events: Sequence[host.Event], frame: int) -> dict[int, bytes]:
    """The notes that are on when `frame` starts, each with the message that began it."""
    on: dict[int, bytes] = {}
    for at, data in events:
        if at >= frame:
            break
        if data[0] == 0x90:
            on[data[1]] = data
        else:
            on.pop(data[1], None)
    return on


def joined(events: Sequence[host.Event], before: Sequence[host.Event], frame: int) -> list[host.Event]:
    """`events` from `frame` on, for a plug-in that has played `before` until there: a note it holds that is not in
    `events` ends at `frame`, one it does not hold yet begins."""
    held, wanted = sounding(before, frame), sounding(events, frame)
    ends = [(frame, bytes([0x80, pitch, 64])) for pitch in held if pitch not in wanted]
    begins = [(frame, data) for pitch, data in wanted.items() if pitch not in held]
    return [*ends, *begins, *events[bisect_left(events, frame, key=lambda e: e[0]) :]]


def changed(events: Sequence[host.Event], before: Sequence[host.Event]) -> tuple[int, int] | None:
    """The first and the last frame at which the two differ."""
    apart = set(events) ^ set(before)
    return (min(at for at, _data in apart), max(at for at, _data in apart)) if apart else None


def told(changes: Sequence[host.Change], frame: int) -> dict[int, float]:
    """What each parameter has been told to be before `frame`."""
    return {param: value for _at, param, value in changes[: bisect_left(changes, frame, key=lambda c: c[0])]}


def turned(
    changes: Sequence[host.Change], before: Sequence[host.Change], frame: int, saved: dict[int, float | None]
) -> list[host.Change]:
    """`changes`, for a plug-in that was told `before` until `frame` and goes on there: a parameter that stands
    elsewhere than it should is set right at `frame`. One that `changes` leaves alone goes back to what it was `saved`
    as. (What lies before `frame` it is not told again: it says where the parameters stand.)"""
    has, wanted = told(before, frame), told(changes, frame)
    now = list[host.Change]()
    for param in sorted({*has, *wanted}):
        value = wanted.get(param, saved.get(param))
        if value is not None and value != has.get(param):
            now.append((frame, param, value))
    at = bisect_left(changes, frame, key=lambda c: c[0])
    return [*changes[:at], *now, *changes[at:]]


def come_in_with(changes: Sequence[host.Change], frame: int) -> list[host.Change]:
    """`changes` for a plug-in that starts at `frame` and was told in its lead-in what holds there (`_come_in`)."""
    return [(frame - 1 if at <= frame else at, param, value) for at, param, value in changes]


def moved(changes: Sequence[host.Change], before: Sequence[host.Change], total: int) -> tuple[int, int] | None:
    """The first frame at which a parameter is told another value than before, and the last."""
    spans = []
    for param in {c[1] for c in (*changes, *before)}:
        one, other = ({at: value for at, p, value in made if p == param} for made in (changes, before))
        now = then = None  # not told anything
        since = None
        for at in sorted({*one, *other}):
            now, then = one.get(at, now), other.get(at, then)
            if now != then and since is None:
                since = at
            elif now == then and since is not None:
                spans.append((since, at))
                since = None
        if since is not None:
            spans.append((since, total))
    return (min(a for a, _b in spans), max(b for _a, b in spans)) if spans else None


def _within(rows: Sequence[Any], begin: int, end: int) -> Sequence[Any]:
    """The events or changes of frames `begin` to `end`."""
    return rows[bisect_left(rows, begin, key=lambda r: r[0]) : bisect_left(rows, end, key=lambda r: r[0])]


def _shared(shape: tuple[int, ...], kind: type) -> np.ndarray:
    """An array that a process and its forks all see."""
    size = max(1, int(np.prod(shape)) * np.dtype(kind).itemsize)
    return np.frombuffer(mmap.mmap(-1, size), dtype=kind, count=int(np.prod(shape))).reshape(shape)


def _come_in(fx: host.Hosted, song: Song, first: int, changes: Sequence[host.Change]) -> None:
    """The silence Live runs a plug-in on before frame `first` (`host.lead_in`). In it the plug-in is told what its
    parameters are there."""
    beat = song.start_beat + max(0, first - song.pad) * song.tempo / 60.0 / song.rate
    lead, lead_beat = host.lead_in(song.tempo, beat, song.rate)
    if lead:
        values = [(lead - host.PARAM_AHEAD, param, value) for param, value in told(changes, first + 1).items()]
        fx.span(None, np.zeros((2, lead), dtype=np.float32), 0, lead, (), song.tempo, lead_beat, values)


def _span(
    fx: host.Hosted, song: Song, out: np.ndarray, begin: int, end: int, events: Sequence[host.Event],
    changes: Sequence[host.Change],
) -> None:  # fmt: skip
    """The plug-in over frames `begin` to `end` of the song's arrays. Their first `pad` frames are none of the song's:
    they make a block of the arrays one of the plug-in's, whose first can be a short one (`host.param_steps`)."""
    pad, begin = song.pad, max(begin, song.pad)
    if begin >= end:
        return
    rows = [[(row[0] - pad, *row[1:]) for row in _within(made, begin, end)] for made in (events, changes)]
    fed = song.input[:, pad:] if song.fed else None
    first = -begin % BLOCK
    fx.span(fed, out[:, pad:], begin - pad, end - pad, rows[0], song.tempo, song.start_beat, rows[1], first)


def _listen_for_quiet(made: np.ndarray, quiet: np.ndarray, first: int, last: int) -> None:
    """Which blocks of these frames of a plug-in's raw output are quiet?"""
    size = host.SILENCE_BLOCK
    a, b = first // size, min(-(-last // size), len(quiet))
    if a < b:
        piece = made[:, a * size : b * size]
        peaks = np.maximum.reduceat(np.abs(piece).max(axis=0), np.arange(0, piece.shape[1], size))
        quiet[a:b] = peaks < host.SILENCE_PEAK


def _pass_on(made: np.ndarray, quiet: np.ndarray, first: int, last: int, delay: int) -> np.ndarray:
    """A plug-in's raw output as the next device gets it: Live's silence in it (`host.live_silence`), its delay taken
    out. Only frames `first` to `last` are new, and `quiet` knows of each block of the others that it is quiet."""
    size = host.SILENCE_BLOCK
    _listen_for_quiet(made, quiet, first, last)
    before = np.concatenate([[True, True], quiet])
    silent = quiet & before[1:-1] & before[:-2]
    out = np.array(made[:, delay:])
    edges = np.flatnonzero(np.diff(np.concatenate([[0], silent.astype(np.int8), [0]])))
    for begin, end in edges.reshape(-1, 2) * size - delay:
        out[:, max(0, begin) : max(0, end)] = 0
    return out


def _attached(name: str) -> SharedMemory:
    """A block that a seat made. The seat ends it, and Python shall not try that too when this process ends."""
    if rust_host.program() is None:
        return SharedMemory(name=name)  # both processes are Python's, and it keeps one list for both
    if sys.version_info >= (3, 13):
        return SharedMemory(name=name, track=False)
    block = SharedMemory(name=name)
    resource_tracker.unregister(f"/{name}", "shared_memory")
    return block


def _stereo_in(block: SharedMemory, frames: int) -> np.ndarray:
    assert block.buf is not None
    return np.frombuffer(block.buf, dtype=np.float32, count=2 * frames).reshape(2, frames)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class Song:
    """What a seat and its forks share about the song at hand: its shape, its sound, and the board on which each
    fork writes where it is. It is made once for a shape and stays while the song keeps it."""

    def __init__(self, shape: dict[str, Any], rate: int, cores: int, mark_s: float = MARK_S) -> None:
        self.total, self.tempo, self.start_beat = int(shape["total"]), float(shape["tempo"]), float(shape["start"])
        self.fed, self.pad = bool(shape["fed"]), int(shape["pad"])
        self.shape, self.rate, self.cores = shape, rate, cores
        self.grid = int(mark_s * rate) // BLOCK * BLOCK
        self.seam = int(SEAM_S * rate) // BLOCK * BLOCK
        size = 2 * self.total * 4
        self.blocks = [SharedMemory(create=True, size=size) for _ in range(2)]  # its client sees these two
        self.input, self.old = (_stereo_in(b, self.total) for b in self.blocks)
        self.slate: SharedMemory | None = None  # only while something is played (`room`)
        self.new, self.trial = np.zeros((2, 2, 0), dtype=np.float32), np.zeros((2, 0), dtype=np.float32)
        self.fed_by = self.input  # which of the two a copy hears is for its task to say
        self.left = _shared((1,), np.int64)  # where that listen has left a mark
        self.at = _shared((cores,), np.int64)  # the frame each fork has come to
        self.until = _shared((cores,), np.int64)  # the frame each may go to; STOP sends it home
        self.gone = _shared((cores,), np.int64)
        self.into = _shared((cores,), np.int64)  # which of the two arrays of `new` each writes to
        self.board = _shared((cores, self.total // self.grid + 2), np.int64)  # 1: that fork left a mark there
        self.folder = Path(tempfile.mkdtemp(prefix="zpkt-kept-"))
        self.home = os.getpid()
        self.done = False  # `old` holds a finished render
        self.events: list[host.Event] = []
        self.changes: list[host.Change] = []

    def room(self) -> str:
        """Room to play into, unless there is some: three times the song's own sound, so it is let go of again
        (`clear`). Answers its name."""
        if self.slate is None:
            self.slate = SharedMemory(create=True, size=6 * self.total * 4)
            self._write_to(self.slate.buf)
        return self.slate.name

    def enter(self, name: str) -> None:
        """The same in a copy of a mark that was left before there was this room. Not as a `SharedMemory`: that would
        end it for all when the copy ends."""
        door = _posixshmem.shm_open(f"/{name}", os.O_RDWR, mode=0o600)
        try:
            self._write_to(mmap.mmap(door, 6 * self.total * 4))
        finally:
            os.close(door)

    def _write_to(self, room: Any) -> None:
        whole, size = np.frombuffer(room, dtype=np.float32, count=6 * self.total), 4 * self.total
        self.new = whole[:size].reshape(2, 2, self.total)  # stretches write by turns into one or the other
        self.trial = whole[size:].reshape(2, self.total)  # the input of a first listen (`Seat.listen`)

    def clear(self) -> None:
        """Let go of that room, and in the seat for good. A mark that kept it would hold all of it."""
        slate, self.slate = self.slate, None
        self.new, self.trial = np.zeros((2, 2, 0), dtype=np.float32), np.zeros((2, 0), dtype=np.float32)
        if self.input is not self.fed_by:
            self.input = self.fed_by
        if slate is None:
            return
        with contextlib.suppress(OSError, BufferError):
            slate.close()
        if os.getpid() == self.home:
            with contextlib.suppress(OSError):
                slate.unlink()

    def close(self) -> None:
        self.clear()
        shutil.rmtree(self.folder, ignore_errors=True)
        self.input = self.fed_by = self.old = np.zeros((2, 0), dtype=np.float32)
        for block in self.blocks:
            with contextlib.suppress(OSError, BufferError):
                block.close()
            with contextlib.suppress(OSError):
                block.unlink()


class Fork:
    """The work of one fork: the plug-in, from `first` on, as far as the board lets it."""

    def __init__(
        self, fx: host.Hosted, song: Song, task: dict[str, Any], events: list[host.Event], changes: list[host.Change]
    ) -> None:
        self.fx, self.song, self.task, self.changes = fx, song, task, changes
        self.heard = events  # the song's notes as the plug-in has heard them
        self.events = joined(events, [], int(task["first"]))  # and what it still has to be told of them
        self.k = int(task["k"])

    def run(self) -> None:
        song, k = self.song, self.k
        trial = bool(self.task.get("trial"))
        song.input = song.trial if trial else song.fed_by  # in this process alone
        leave = int(self.task["leave"]) if trial else -1
        at = int(self.task["first"])
        looked = time.monotonic()
        while True:
            until = int(song.until[k])
            if until == STOP:
                return
            if at >= until:
                time.sleep(0.0003)
                if time.monotonic() - looked > 2:
                    looked = time.monotonic()
                    if not _alive(song.home):
                        return
                continue
            stop = min(until, at + STEP, (at // song.grid + 1) * song.grid, leave if leave > at else until)
            _span(self.fx, song, song.new[int(song.into[k])], at, stop, self.events, self.changes)
            at = stop
            song.at[k] = at
            here = at == leave or (at % song.grid == 0 and at < song.total and not (trial and leave < 0))
            if here and self._leave_mark(at):
                return self.run()

    def _leave_mark(self, at: int) -> bool:
        """Leave a copy waiting here. Answers False at once to who goes on, and True, whenever the copy is wanted,
        to a copy of it with a task of its own."""
        # Its line is there before the mark is announced. Opened to read and write, it has no end to run into.
        line = _line(self.song, self.task["take"], self.k, at)
        # Open before there are two of them: a word that comes while nobody has it open is lost.
        os.mkfifo(line)
        ear = os.open(line, os.O_RDWR)
        try:
            copy = os.fork()
        except OSError:  # so many processes are not allowed: the song goes on without this mark
            os.close(ear)
            return False
        if copy:
            os.close(ear)
            if at == self.task.get("leave"):
                self.song.left[0] = at
            else:
                self.song.board[self.k, at // self.song.grid] = 1
            return False
        self.song.clear()
        while True:
            if not select.select([ear], [], [], 5.0)[0]:
                self._reap()
                if not _alive(self.song.home):
                    os._exit(0)
                continue
            word = _hear(ear)
            if not word:
                os._exit(0)
            if os.fork() == 0:
                self.task = word["task"]
                self.k = int(self.task["k"])
                self.song.enter(self.task["room"])
                before, self.heard = self.heard, [(int(f), bytes(d)) for f, d in word["events"]]
                self.events = joined(self.heard, before, at)
                heard, now = self.changes, [(int(f), int(p), float(v)) for f, p, v in word["changes"]]
                self.changes = turned(now, heard, at, {int(p): v for p, v in word["saved"].items()})
                return True
            self._reap()

    @staticmethod
    def _reap() -> None:
        with contextlib.suppress(OSError):
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass


def _line(song: Song, take: int, k: int, at: int) -> str:
    return str(song.folder / f"{take}-{k}-{at}")


def _hear(ear: int) -> dict[str, Any]:
    """One message: its length in 8 bytes, then itself as JSON."""

    def read(count: int) -> bytes:
        got = b""
        while len(got) < count:
            got += os.read(ear, count - len(got))
        return got

    return dict(json.loads(read(int.from_bytes(read(8), "big"))))


def _tell(line: str, word: dict[str, Any]) -> None:
    data = json.dumps(word).encode()
    with open(os.open(line, os.O_RDWR), "wb") as f:
        f.write(len(data).to_bytes(8, "big") + data)


class Seat:
    """The process that holds the open plug-in, and what it knows of the song."""

    def __init__(
        self, device: Device, blobs: Path, rate: int, cores: int, book: Path | None,
        loaded: vst2.Vst2 | vst3.Vst3 | None = None,
    ) -> None:  # fmt: skip
        self.device, self.blobs, self.rate, self.cores = device, blobs, rate, max(1, cores)
        self.book = book
        self.name = known_as(device)
        self.fx = self._open(loaded)
        self.song: Song | None = None
        self.marks: dict[int, tuple[str, bool]] = {}  # frame: its line, and whether its sound is that of `old`
        self.take = 0
        self.worst = 0.0
        self.pids: dict[int, int] = {}
        self.exacting = False  # is there a plug-in after it that makes much of the last bit? Then nothing is rounded
        self.used = False  # `fx` has played and is not fresh any more
        self.trying: dict[str, Any] | None = None  # the first listen that goes on (`listen`)
        self.unmoved = False  # that one was the song that is held all along
        self.tried: dict[str, Any] | None = None  # the last one, until something else is played (`_adopt`)
        self.hot: list[int] = []  # the marks that first listens left where an edit began, the latest last
        self.saved: dict[int, float | None] = {}  # each parameter that was ever moved, as the saved state has it
        known = {**alike(book, self.name), **noted(book).get(self.name, {})}
        self.forks = known.get("copies") is not False
        self.proven = known.get("copies") is True  # see `_prove`
        self.meets = float(known.get("meets", 0.0))  # after so many seconds a stretch sounded like the one before
        self.jumps = bool(known.get("jumps", True))  # does it ever, when it starts far into the song as it was opened?
        self.proofs = int(known.get("proofs", 0 if self.fx.is_instrument else PROOFS))  # see `_look_back`
        self.pace = float(known.get("pace", 0.0))  # times real time
        self.lost = int(known.get("lost", 0))  # renders in a row in which no stretch from a mark met the one before

    @property
    def least(self) -> float:
        """A change of the input that is no larger is none."""
        return 0.0 if self.exacting else HEARD_AS_ONE

    @property
    def join_db(self) -> float:
        return EXACT_JOIN_DB if self.exacting else JOIN_DB

    def _open(self, loaded: vst2.Vst2 | vst3.Vst3 | None = None) -> host.Hosted:
        fx = host.load_device(self.device, self.blobs, self.rate, loaded)
        host.settle([fx])
        if isinstance(fx, host.HostedVst3):
            fx.delay = fx.fx.latency  # as its `run` takes it: some plug-ins know it only once they have been run
        return fx

    def _write_book(self) -> None:
        if self.book is not None:
            learned = {"meets": self.meets, "jumps": self.jumps, "lost": self.lost}
            note(self.book, self.name, proofs=self.proofs, pace=self.pace, **learned)

    def shape(self, asked: tuple[dict[str, Any], int]) -> list[str]:
        """Make room for a song of this shape, with so many marks at most. Answers the names of the two arrays its
        client uses."""
        self.hush()
        shape, most = asked
        if self.song is None or self.song.shape != shape:
            self._forget()
            often = 0.5 if 0 < self.pace < SLOW else 2.0 if self.pace > FAST else 1.0
            apart = max(MARK_S * often, int(shape["total"]) / self.rate / most)
            self.song = Song(shape, self.rate, self.cores, apart)
        return [block.name for block in self.song.blocks]

    def _forget(self) -> None:
        self._let_go()
        for at in list(self.marks):
            self._dismiss(at)
        if self.song is not None:
            self.song.close()
        self.song = None

    def _dismiss(self, at: int) -> None:
        line, _exact = self.marks.pop(at)
        with contextlib.suppress(OSError):
            _tell(line, {})

    def run(self, asked: dict[str, Any]) -> dict[str, Any]:
        """Render the song whose input is in the shared array, given where that input changed."""
        self.hush()
        song, self.exacting = self.song, bool(asked.get("exacting"))
        assert song is not None
        events = [(int(frame), bytes(data)) for frame, data in asked["events"]]
        changes = self._changes(song, asked["moves"], asked["lag"])
        spans = [tuple(asked["changed"])] if asked["changed"] else []
        if song.done:
            notes, knobs = changed(events, song.events), moved(changes, song.changes, song.total)
            spans += [span for span in (notes, knobs) if span]
        song.events, song.changes = events, changes
        if asked.get("afresh") and (found := self._adopt(song, 0, song.total)):
            return found
        if song.done and not spans:
            return dict(NOTHING)
        low = min(s[0] for s in spans) // BLOCK * BLOCK if song.done else 0
        high = max(s[1] for s in spans) if song.done else song.total
        if low >= song.total:
            return dict(NOTHING)
        if found := self._adopt(song, low, high):
            return found
        self._let_go()
        if self.forks:
            try:
                answer = self._render(song, low, min(high, song.total))
                if self.forks:
                    return answer
                raise Stuck(f"a copy of {self.name} sounds different")
            except (Stuck, OSError) as exc:
                self.forks = False
                self._send_home(song)
                for at in list(self.marks):
                    self._dismiss(at)
                return {**self._whole(song), "forks": str(exc) or type(exc).__name__}
        return self._whole(song)

    def _changes(self, song: Song, moves: Sequence[Move], lag: int) -> list[host.Change]:
        """The song's parameter envelopes as what the plug-in is told, in the frames of the song's arrays."""
        made = host.param_changes(
            self.fx.played(moves), song.total - song.pad, song.rate, song.tempo, song.start_beat, lag
        )
        params = {param for _at, param, _value in made}
        gone = [param for param, value in self.saved.items() if param not in params and value is None]
        if gone:  # nobody can say what it was, so no copy that has heard it moved is of use
            for at in list(self.marks):
                self._dismiss(at)
            for param in gone:
                del self.saved[param]
        self.saved.update({param: self.fx.saved(param) for param in params if param not in self.saved})
        return [(at + song.pad if at else 0, param, value) for at, param, value in made]

    def _whole(self, song: Song) -> dict[str, Any]:
        """The song in one piece by the plug-in itself, which is then opened anew: it is not fresh any more."""
        self._play(song, song.old, song.total)
        song.done = True
        return {"how": "in one piece", "from": 0, "to": song.total, "stretches": 1}

    def _play(self, song: Song, out: np.ndarray, end: int) -> None:
        self.renew()
        self.used = True
        _come_in(self.fx, song, 0, song.changes)
        _span(self.fx, song, out, 0, end, song.events, come_in_with(song.changes, 0))

    def tidy(self) -> None:
        """What was played is the song's now, or nobody's."""
        self.renew()
        if self.song is not None and self.trying is None and self.tried is None:
            self.song.clear()

    def renew(self) -> None:
        """Open the plug-in anew if it has played."""
        if self.used:
            self.fx.close()
            self.fx = self._open()
            self.used = False

    def _own_take(self, song: Song) -> np.ndarray:
        """What the plug-in itself, and not a copy, plays as far as `PROOF_S` past the first sound that goes into it.
        The copies are at work meanwhile, so nobody waits for this."""
        first = min((at for at, _data in song.events), default=0)
        if song.fed:
            heard = np.flatnonzero(np.abs(song.input).max(axis=0) > 100 * HEARD)
            first = int(heard[0]) if len(heard) else 0
        end = min(song.total, (first + int(PROOF_S * song.rate)) // BLOCK * BLOCK)
        own = np.zeros((2, song.total), dtype=np.float32)
        self._play(song, own, end)
        return own[:, :end]

    def _prove(self, song: Song, own: np.ndarray) -> None:
        """Does a copy of the plug-in sound like the plug-in (`own`)? Asked once for a plug-in as it is set, of its
        first render that sounds. A copy has no threads but its own, and no plug-in was made with that in mind."""
        apart = apart_db(own, song.old[:, : own.shape[1]])
        if apart is None:
            return
        self.proven = self.forks = apart < SAME_DB
        if self.book is not None:
            note(self.book, self.name, copies=self.proven)

    def check(self, who: bool = True) -> dict[str, Any]:
        """The song once more, by the plug-in itself and in one piece: how far what is held of it lies from that. A
        plug-in that turns out to be wrong is never cut or joined again: it plays from an edit to the song's end. Only
        this plug-in's own part is in it, since both heard the same input. `rounding_db` is how far two whole renders of
        it are apart when their inputs differ in the last bit or two (`HEARD_AS_ONE`): some plug-ins answer that with a
        million times as much (Dist COLDFIRE in HW003: -50 dB), and then nothing before them can be exact enough. What
        is no further off than that is not `at_fault`. `who`: with what is off by itself (`_who_differs`)."""
        self.hush()
        song = self.song
        if song is None or not song.done:
            return {}
        own = np.zeros((2, song.total), dtype=np.float32)
        self._play(song, own, song.total)
        apart = apart_db(own, song.old)
        if apart is None:
            return {}
        found = compared(own, song.old, song.rate)
        if song.fed:
            found |= self._of_nothing(song, own)
            if self.book is not None:
                note(self.book, self.name, rounding=found["rounding_db"])
        if apart >= JOIN_DB and who:
            found |= self._who_differs(song, own)
        found["at_fault"] = apart >= SAME_DB and apart > found.get("rounding_db", -400.0)
        if found["at_fault"]:  # a join held where it was made, and what the plug-in kept to itself came out later
            self.proofs = -1
            self._write_book()
            self._forget()
        return found

    def _of_nothing(self, song: Song, own: np.ndarray) -> dict[str, float]:
        """How far the plug-in's sound is from `own` when its input changes in the last bit or two, and where most."""
        fed, other = song.input, np.zeros((2, song.total), dtype=np.float32)
        bits = np.random.default_rng(1).uniform(-HEARD_AS_ONE, HEARD_AS_ONE, fed.shape)
        try:
            song.input = np.asarray(np.where(fed == 0, 0, fed + bits), dtype=np.float32)
            self._play(song, other, song.total)
        finally:
            song.input = fed
        found = compared(own, other, song.rate)
        return {"rounding_db": found["apart_db"] or 0.0, "rounding_s": found["worst_s"]}

    def _who_differs(self, song: Song, own: np.ndarray) -> dict[str, Any]:
        """What is held of the song is not what the plug-in itself plays (`own`). Is that the plug-in, the copies or the
        joins? `repeat_db`: how far a second render of its own is from the first one. `copy_db`: how far one copy is that
        plays the song from its start in one piece, most at `copy_s`."""
        again = np.zeros((2, song.total), dtype=np.float32)
        self._play(song, again, song.total)
        found = {"repeat_db": round(apart_db(own, again) or 0.0, 1)}
        if not self.forks:
            return found
        self.renew()
        song.room()
        song.trial[:] = song.input
        try:
            self.take += 1
            self._start(song, 0, {"first": 0, "from_mark": False, "trial": True, "leave": -1}, song.total)
            self._await(song, 0, song.total)
            self._stop(song, [0])
        except (Stuck, OSError):
            self._send_home(song)
            return found
        copied = compared(own, song.new[0], song.rate)
        return {**found, "copy_db": copied["apart_db"], "copy_s": copied["worst_s"]}

    # ---- the edited place first --------------------------------------------------------------------------------------

    def listen(self, asked: dict[str, Any]) -> np.ndarray | None:
        """The next frames of a stretch of the song as an edit has it, before the song itself is rendered again
        (zpkt.daw.first). `piece` is what goes into the plug-in from where the last call ended (at first: `begin`) to
        `until`. A copy of the plug-in plays it, from the last mark before the first change. None of what is held of
        the song is touched. Before frame `heed` a change of the input is none: a device before this one was still
        running in. To `settle`, what is the same as before but for its last bits counts as the same: some plug-ins make
        a lot of those (`check`), and would never sound as before again. `afresh`: from the song's start in one piece,
        whatever is held of it (`KeptPlugin.afresh`). Answers None where the plug-in cannot be copied."""
        song = self.song
        assert song is not None
        until = int(asked["until"])
        if "begin" in asked:
            self.hush()
            self._let_go()
            self.exacting = bool(asked.get("exacting"))
            events = [(int(frame), bytes(data)) for frame, data in asked["events"]]
            changes = self._changes(song, asked["moves"], asked["lag"])
            begin = int(asked["begin"])
            self.trying = {"events": events, "changes": changes, "from": None, "at": begin, "begin": begin}
            self.trying["heed"] = max(begin, int(asked["heed"])) if song.done else begin
            self.trying["afresh"] = bool(asked.get("afresh"))
        new = self.trying
        if not self.forks or new is None or (new["afresh"] and not self.proven):
            return None
        at, new["at"] = new["at"], until
        song.room()
        if song.fed:
            song.trial[:, at:until] = song.input[:, at:until]
            _put(song.trial[:, at:until], asked["piece"], known=bool(asked["settle"]) and song.done, least=self.least)
        if new["from"] is None:
            first = at if new["afresh"] else self._first_change(song, new, at, until)
            if first is None:
                return np.array(song.old[:, at:until])
            new["from"] = first
        try:
            if new["from"] >= at:
                self._go_from(song, new, until)
            song.until[0] = until
            self._await(song, 0, until)
        except (Stuck, OSError):
            self._send_home(song)
            self.trying = None
            return None
        out = np.array(song.new[0][:, at:until])
        if new["from"] > at:
            out[:, : new["from"] - at] = song.old[:, at : new["from"]]
        return out

    def is_right(self, _asked: None = None) -> bool:
        """Is what is listened to what a render makes, and not only close (a plug-in that had to run in)?"""
        new, song = self.trying, self.song
        return song is not None and song.done and new is not None and (new["from"] is None or bool(new["right"]))

    def _first_change(self, song: Song, new: dict[str, Any], at: int, until: int) -> int | None:
        """The first frame in these at which a first listen can be another sound than what is held of the song: the
        start of the plug-in's block, since it is given a block at once."""
        if not song.done:
            return at

        def apart(begin: int, end: int) -> list[int]:
            """The first frame of these in which the input is another one."""
            differs = np.abs(song.trial[:, begin:end] - song.input[:, begin:end]).max(axis=0) > self.least
            return [begin + int(at) for at in np.flatnonzero(differs)[:1]]

        found = []
        if song.fed:
            run_in, heed = max(at, new["heed"] - song.seam), max(at, new["heed"])
            # The devices have run in by then, so this is no edit: it is another song than the one that is held.
            other = run_in < heed and bool(apart(run_in, heed))
            found = [at] if other else apart(heed, until)
        for span in (changed(new["events"], song.events), moved(new["changes"], song.changes, song.total)):
            found += [span[0]] if span else []
        first = max(at, min(found, default=until) // BLOCK * BLOCK)
        return first if first < until else None

    def _go_from(self, song: Song, new: dict[str, Any], until: int) -> None:
        """Send off the copy that plays a first listen: from a mark, or as it was opened and a little earlier."""
        first = new["from"]
        marks = [at for at, (_line, good) in self.marks.items() if good and at <= first]
        start = max(marks, default=0)
        near = first - start <= max(FAR_S, WAIT_S * self.pace) * song.rate
        marked = bool(marks) and near
        if not marked:
            start = max(0, first - int(RUN_IN_S * song.rate)) // BLOCK * BLOCK if song.done else new["begin"]
            if song.done and near and not marks:
                start = 0  # before the song's first mark: it hears all there is
        if song.done:
            song.trial[:, start:first] = song.input[:, start:first]
        self.take += 1
        song.board[:] = 0
        # Where the edit begins it leaves a mark: whoever tries something there tries the next thing there too. Not if
        # it has only run in: a render goes on from a mark as if the plug-in had heard the whole song.
        right = marked or start == 0
        new["right"] = right and (song.done or new["afresh"])
        song.left[0] = -1
        task = {"first": start, "from_mark": marked, "trial": True, "leave": first if new["right"] else -1}
        self._start(song, 0, task, until, new["events"], new["changes"])

    def hush(self, _asked: None = None) -> None:
        """End a first listen."""
        new, self.trying, song = self.trying, None, self.song
        if new is not None:
            self.unmoved = new["from"] is None
        if new is None or new["from"] is None or song is None:
            return
        try:
            self._stop(song, [0])
        except Stuck:
            return self._send_home(song)
        self.tried = new
        at = int(song.left[0])
        if at < 0:
            return
        if at in self.marks:
            self._dismiss(at)
        self.marks[at] = (_line(song, self.take, 0, at), True)
        self.hot = [*(m for m in self.hot if m in self.marks and m != at), at]
        if len(self.hot) > HOT:
            self._dismiss(self.hot.pop(0))

    def accept(self, _asked: None = None) -> dict[str, Any] | None:
        """What was listened to last is the song now, and what comes after it is as before, also where another change
        waits there (`first.First.rest`). Answers what `run` would have for that song, or None where it has to be asked:
        then nothing has changed here."""
        new, song = self.tried, self.song
        if song is None or not song.done:
            return None
        if new is None:
            return dict(NOTHING) if self.unmoved else None
        first, last = int(new["from"]), int(new["at"])
        new["events"] = [*_within(new["events"], 0, last), *_within(song.events, last, song.total + 1)]
        new["changes"] = [*_within(new["changes"], 0, last), *_within(song.changes, last, song.total + 1)]
        spans = [changed(new["events"], song.events), moved(new["changes"], song.changes, song.total)]
        if song.fed:
            other = np.flatnonzero((song.trial[:, first:last] != song.input[:, first:last]).any(axis=0))
            spans += [(first + int(other[0]), first + int(other[-1]) + 1)] if len(other) else []
        found = [span for span in spans if span]
        if not found:
            self._let_go()
            return dict(NOTHING)
        held, events, changes = np.array(song.input[:, first:last]), song.events, song.changes
        song.input[:, first:last] = song.trial[:, first:last]
        song.events, song.changes = new["events"], new["changes"]
        did = self._adopt(song, min(a for a, _b in found) // BLOCK * BLOCK, max(b for _a, b in found))
        if did is None:
            song.input[:, first:last], song.events, song.changes = held, events, changes
        return did

    def _adopt(self, song: Song, low: int, high: int) -> dict[str, Any] | None:
        """The song has changed between these frames. Is that what was listened to last? Then it has been played."""
        new, self.tried = self.tried, None
        if new is None:
            return None
        self.tried = new  # until it is known to be of use: its marks are let go of otherwise
        first, last = int(new["from"]), int(new["at"])
        if (
            not new["right"]
            or first > low
            or last < high
            or (new["events"], new["changes"]) != (song.events, song.changes)
        ):
            return None
        if song.fed and np.abs(song.trial[:, first:last] - song.input[:, first:last]).max(initial=0) > self.least:
            return None
        if last < song.total:  # it has to have come back to the song of before
            if self.fx.is_instrument and self.proofs < PROOFS:
                return None
            long = int((SURE_S if self.fx.is_instrument else JOIN_S) * self.rate)
            old, now = song.old[:, high:last], song.new[0][:, high:last]
            alike = last - long >= high and alike_for(old[:, -long:], now[:, -long:], self.rate, self.join_db)
            if not alike and not gone_quiet(old, now, self.rate, self.exacting):
                return None
        self.tried = None
        if last == song.total and self.fx.is_instrument and not new["afresh"]:
            self._look_back(song, song.new[0], high)
            self._write_book()
        self._settle(song, [(0, 0, first, last)], first, last, anew=bool(new["afresh"]))
        return {"sure": self.proofs >= PROOFS, "how": "listened to", "from": first, "to": last, "stretches": 1}

    def _let_go(self) -> None:
        """What was listened to last is not the song: nobody goes on from the marks that it left on the way."""
        if self.tried is None or self.song is None:
            return
        self.tried = None
        for cell in np.flatnonzero(self.song.board[0]):
            with contextlib.suppress(OSError):
                _tell(_line(self.song, self.take, 0, int(cell) * self.song.grid), {})
        self.song.board[0] = 0

    def thin(self, least: int) -> int:
        """Let go of every second mark, for want of memory, but not of the last `least`, nor of those where an edit
        began. Answers how many it has."""
        plain = sorted(at for at in self.marks if at not in self.hot)
        for at in plain[1::2][: max(0, len(plain) - least)]:
            self._dismiss(at)
        return len(self.marks)

    # ---- with forks --------------------------------------------------------------------------------------------------

    def _start(
        self, song: Song, k: int, task: dict[str, Any], until: int, notes: list[host.Event] | None = None,
        knobs: list[host.Change] | None = None,
    ) -> None:  # fmt: skip
        """Send a fork off: from a mark, or from the plug-in as it was opened. It plays the song's notes and knobs, or
        these."""
        notes, knobs = song.events if notes is None else notes, song.changes if knobs is None else knobs
        song.at[k], song.until[k], song.gone[k], song.into[k] = task["first"], until, 0, k % 2
        task = {**task, "k": k, "take": self.take, "room": song.room()}
        line = self.marks[task["first"]][0] if task["from_mark"] else None
        if line is not None:
            events = [[at, list(data)] for at, data in notes]
            _tell(line, {"task": task, "events": events, "changes": knobs, "saved": self.saved})
            return
        pid = os.fork()
        if pid:
            self.pids[k] = pid
            return
        fork = None
        try:
            first = int(task["first"])
            _come_in(self.fx, song, first, knobs)
            fork = Fork(self.fx, song, task, notes, come_in_with(knobs, first))
            fork.run()
        finally:  # whoever comes back here is this fork, or one of a mark it left: `fork.k` says which
            song.gone[fork.k if fork else k] = 1
            os._exit(0)

    def _await(self, song: Song, k: int, frame: int) -> None:
        """Wait until fork `k` has come to `frame`."""
        seen, since = -1, time.monotonic()
        while song.at[k] < frame:
            if song.at[k] != seen:
                seen, since = int(song.at[k]), time.monotonic()
            if song.gone[k] or time.monotonic() - since > STALL_S:
                raise Stuck(f"a copy of {self.name} {'ended' if song.gone[k] else 'hangs'} at frame {seen}")
            if k in self.pids and os.waitpid(self.pids[k], os.WNOHANG)[0]:
                del self.pids[k]
                raise Stuck(f"a copy of {self.name} ended at frame {seen}")
            time.sleep(0.0003)

    def _stop(self, song: Song, ks: Sequence[int]) -> None:
        for k in ks:
            song.until[k] = STOP
        began = time.monotonic()
        while not all(song.gone[k] for k in ks):
            if time.monotonic() - began > STALL_S:
                raise Stuck(f"a copy of {self.name} does not stop")
            time.sleep(0.0002)
        for k in ks:
            pid = self.pids.pop(k, None)
            if pid is not None:
                with contextlib.suppress(OSError):
                    os.waitpid(pid, 0)

    def _send_home(self, song: Song) -> None:
        song.until[:] = STOP
        for pid in self.pids.values():
            with contextlib.suppress(OSError):
                os.kill(pid, 9)
                os.waitpid(pid, 0)
        self.pids.clear()

    def _render(self, song: Song, low: int, high: int) -> dict[str, Any]:
        self.take += 1
        self.worst = -400.0  # the join that held least well, in dB
        song.board[:] = 0
        exact = [at for at, (_line, good) in self.marks.items() if good and at <= low]
        begin, sure = max(exact, default=0), self.proofs >= PROOFS
        place = min(-(-high // BLOCK) * BLOCK, song.total) if song.done and sure else song.total
        free = sure and not self.fx.is_instrument
        rests = self._rests(song, low, place) if free and song.done else {}
        tail = rests.pop(song.total, None)  # it need not play the silence at the song's end either
        falls = {at: pause for at, pause in rests.items()}  # a stretch after a silence, and where that begins
        cuts = list[tuple[int, bool]]()
        parts = sorted({low, *falls})
        for first, last in zip(parts, [*(falls[at] for at in parts[1:]), tail or place], strict=True):
            share = 1 + (song.cores - len(parts)) * (last - first) // max(1, place - low)
            cuts += [(first, True)] if first in falls else []
            cuts += self._cuts(song, first, last, share) if free else []
        starts = [begin, *(at for at, _marked in cuts)]
        tasks = [{"first": begin, "from_mark": bool(exact)}, *({"first": a, "from_mark": m} for a, m in cuts)]
        ends = [*starts[1:], place]  # where each one's own place ends
        soon = int((QUIET_S + 1) * song.rate)  # by then it is mostly known that it rests
        began = time.monotonic()
        for k, task in enumerate(tasks):
            if k + 1 == len(tasks):
                until = song.total if tail is None else min(song.total, tail + soon)
            elif starts[k + 1] in falls:
                until = min(starts[k + 1], falls[starts[k + 1]] + soon)
            else:
                until = min(ends[k + 1], starts[k + 1] + self._ahead(song))
            self._start(song, k, task, until)
        own = None if self.proven else self._own_take(song)
        # The first is right: it goes on from what was right. Each next one takes over where it sounds the same.
        on, since, pieces = 0, low, list[Piece]()
        gaps, joins, rested = list[tuple[int, int]](), 0, 0
        for k in range(1, len(tasks)):
            if starts[k] in falls and (rest := self._come_to_rest(song, on, falls[starts[k]], starts[k])):
                self._stop(song, [on])
                pieces.append((on, int(song.into[on]), since, max(since, self._hush(song, on, rest, starts[k]))))
                gaps.append((rest[1], starts[k]))
                rested += starts[k] - rest[0]
                on, since = k, starts[k]
                continue
            met = self._meet(song, on, song.new[k % 2], starts[k], ends[k], JOIN_S, k)
            if met is not None:
                self._stop(song, [on])
                self.meets = max(self.meets, (met - starts[k]) / song.rate)
                pieces.append((on, int(song.into[on]), since, met))
                on, since, joins = k, met, joins + 1
                continue
            # It has played through all of the other's place, and goes on into the next one's: in the array that the
            # other has left, since the next one writes into its own.
            song.until[on] = ends[k]
            self._await(song, on, ends[k])
            self._stop(song, [k])
            pieces.append((on, int(song.into[on]), since, ends[k]))
            since, song.into[on] = ends[k], k % 2
            if not pieces[-1][0] and k == TRIES and not falls:
                self._stop(song, range(k + 1, len(tasks)))
                break
        self._learn([task for task in tasks[1:] if task["first"] not in falls], joins > 0)
        stop = None
        if tail is not None and (rest := self._come_to_rest(song, on, max(tail, since), song.total)):
            self._stop(song, [on])
            stop = self._hush(song, on, rest, song.total)
            gaps.append((rest[1], song.total))
            rested += stop - rest[0]
        if stop is None and song.done and sure:
            at = max(place, since)
            stop = self._meet(song, on, song.old, at, song.total, SURE_S if self.fx.is_instrument else JOIN_S)
        if stop is None:
            stop = song.until[on] = song.total
            self._await(song, on, stop)
            if stop - begin > 10 * song.rate and not cuts and tail is None:
                self.pace = round((stop - begin) / song.rate / (time.monotonic() - began), 1)
        self._stop(song, [on])
        pieces.append((on, int(song.into[on]), since, stop))
        back = self._look_back(song, song.new[0], high) if song.done and self.fx.is_instrument else {}
        self._settle(song, pieces, low, stop, gaps=gaps)
        if own is not None:
            self._prove(song, own)
        self._write_book()
        return {"sure": self.proofs >= PROOFS, "how": "from marks" if exact else "from the start", "from": begin, "to": stop,
                "stretches": len({piece[0] for piece in pieces}), "cut": len(cuts), "seam_db": round(self.worst, 1),
                "rested": rested,
                **back}  # fmt: skip

    def _rests(self, song: Song, low: int, place: int) -> dict[int, int]:
        """The long silences of the song that need not be played between these frames: the mark near the end of each, and
        where nothing goes into the plug-in any more. A silence that lasts until `song.total` ends there and has no mark.
        The mark has heard the song as it was before, but nothing for a while (`_come_to_rest`)."""
        least, long = 1e-9 if self.exacting else HEARD, int(QUIET_S * song.rate)
        quiet = np.append(self._level(song) <= least, False)
        if not len(quiet) > 1:
            return {}
        edges = np.flatnonzero(np.diff(np.concatenate([[False], quiet]).astype(np.int8)))
        found = dict[int, int]()
        for a, b in zip(edges[::2] * song.seam, edges[1::2] * song.seam, strict=True):
            begin, end = max(int(a), low), int(b)
            if end + song.seam > song.total:
                if place > begin + long:
                    found[song.total] = begin
                continue
            marks = [
                at
                for at, (_line, good) in self.marks.items()
                if good and begin + long + SPARED_S * song.rate < at <= end
            ]
            if marks and end < place and np.abs(song.old[:, max(marks) - long : max(marks)]).max() <= HEARD:
                found[max(marks)] = begin
        longest = sorted((at for at in found if at < song.total), key=lambda at: found[at] - at)
        return {at: pause for at, pause in found.items() if at not in longest[song.cores - 1 :]}

    def _come_to_rest(self, song: Song, on: int, pause: int, end: int) -> tuple[int, int] | None:
        """Let fork `on` play from where the song pauses until nothing sounds any more. All that follows until `end`,
        where the pause is over or a mark waits, is silence then and need not be played. Answers where that was, and
        from where on the marks there are good: the song as it was before may have had more sound there, which is taken
        out. None: not before `end`."""
        loud = np.flatnonzero(np.abs(song.old[:, pause:end]).max(axis=0) > HEARD)
        long, into = int(QUIET_S * song.rate), song.new[int(song.into[on])]
        at, after, least = pause + long, pause + int(loud[-1]) + 1 if len(loud) else 0, 1e-9 if self.exacting else HEARD
        while at < end:
            if at > song.until[on]:
                song.until[on] = min(end, at + self._ahead(song))
            self._await(song, on, at)
            if at >= after and gone_quiet(song.old[:, pause:at], into[:, pause:at], song.rate, self.exacting):
                return at, at
            if np.abs(into[:, at - long : at]).max() <= least:
                return at, max(at, after + long)
            at += song.seam
        return None

    def _hush(self, song: Song, on: int, rest: tuple[int, int], end: int) -> int:
        """Fork `on` has come to rest and is stopped. Answers how far its sound counts: where the song had more sound
        before, its silence takes the place of that."""
        at, good = rest
        if good == at:
            return at
        song.new[int(song.into[on])][:, at:end] = 0
        return end

    def _learn(self, tried: list[dict[str, Any]], met: bool) -> None:
        """What the stretches of a render say of the plug-in, whether any of them met the one before or none."""
        if met:
            self.lost = 0
        elif tried and len(tried) >= min(TRIES, self.cores - 1):
            if all(task["from_mark"] for task in tried):
                self.lost += 1
            else:
                self.jumps = False  # perhaps a motion that runs from when it was opened: now only from marks

    def _ahead(self, song: Song) -> int:
        """How far a stretch is sent into the next one's place without being asked."""
        return int(min(max(2 * JOIN_S, self.meets), LONGEST_S) * song.rate) // BLOCK * BLOCK

    def _cuts(self, song: Song, first: int, last: int, cores: int) -> list[tuple[int, bool]]:
        """Where the stretches after the first one start, and whether from a mark: evenly, one for each of so many cores,
        but rather in a pause of the music or shortly before one."""
        if self.lost >= 2:
            return []
        shortest = int(min(max(SHORTEST_S, 1.25 * self.meets), LONGEST_S) * song.rate)
        count, found = min(cores, (last - first) // shortest), list[tuple[int, bool]]()
        near = (last - first) // max(count, 1) // 2
        pauses, wakes = self._pauses(song)
        for k in range(1, count):
            even = first + k * (last - first) // count

            def far(mark: int, even: int = even) -> float:
                """How little a mark is worth here: how long until the music has paused, and how far off it is."""
                after = wakes[np.searchsorted(wakes, mark)] - mark if len(wakes) and mark <= wakes[-1] else 2 * near
                return min(float(after), 2 * near) + abs(mark - even) / 4

            at = min((m for m in self.marks if abs(m - even) <= max(near, song.grid // 2)), key=far, default=-1)
            marked = at >= 0
            if not marked:
                if not self.jumps:
                    continue
                quiet = pauses[np.abs(pauses - even) <= near]
                at = int(quiet[np.argmin(np.abs(quiet - even))]) if len(quiet) else even // BLOCK * BLOCK
            if at - (found[-1][0] if found else first) >= shortest // 2 and last - at >= shortest // 2:
                found.append((at, marked))
        return found

    @staticmethod
    def _level(song: Song) -> np.ndarray:
        """The loudest sample that goes into the plug-in in each `SEAM_S` (none, if it is not fed)."""
        count = song.total // song.seam if song.fed else 0
        fed = np.abs(song.input[:, : count * song.seam])
        return np.asarray(fed.reshape(2, count, song.seam).max(axis=(0, 2), initial=0))

    @staticmethod
    def _pauses(song: Song) -> tuple[np.ndarray, np.ndarray]:
        """The pieces of the song in which nothing goes into the plug-in, and where sound comes back after them."""
        quiet = Seat._level(song) < HEARD
        return np.flatnonzero(quiet) * song.seam, (np.flatnonzero(quiet[:-1] & ~quiet[1:]) + 1) * song.seam

    def _meet(
        self, song: Song, on: int, other: np.ndarray, start: int, end: int, long_s: float, by: int | None = None
    ) -> int | None:
        """Let fork `on` play from `start` until it has been the same as `other` (which fork `by` is writing) for
        `long_s` seconds that sound. Answers where that was, or None: not before `end`."""
        at, held, quiet = start, 0, 0
        mine = song.new[int(song.into[on])]
        while at + song.seam <= end:
            stop = at + song.seam
            if stop > song.until[on]:
                song.until[on] = min(end, at + self._ahead(song))
            for k in (on, by):
                if k is not None:
                    self._await(song, k, stop)
            apart = apart_db(other[:, at:stop], mine[:, at:stop])
            at = stop
            if apart is None:
                quiet += 1
                if by is None and quiet * SEAM_S >= QUIET_S and gone_quiet(
                    other[:, start:at], mine[:, start:at], song.rate, self.exacting
                ):  # fmt: skip
                    return at
                continue
            quiet, held = 0, held + 1 if apart < self.join_db else 0
            long = held * SEAM_S
            if long >= long_s and (apart < WELL_DB or long >= long_s + MORE_S or at + song.seam > end):
                self.worst = max(self.worst, apart)
                return at
        return None

    def _look_back(self, song: Song, new: np.ndarray, high: int) -> dict[str, Any]:
        """An instrument has played to the song's end: would it have been right to stop where it sounded as before
        for `SURE_S`? Counts the proofs, and answers after how many seconds that was."""
        if self.proofs < 0 or self.proofs >= PROOFS:
            return {}
        met, held, after = -1, 0, 0
        for at in range(-(-high // BLOCK) * BLOCK, song.total - song.seam + 1, song.seam):
            apart = apart_db(song.old[:, at : at + song.seam], new[:, at : at + song.seam])
            if apart is None:
                continue
            same = apart < JOIN_DB
            if met < 0:
                held = held + 1 if same else 0
                met = at + song.seam if held * SEAM_S >= SURE_S else -1
            elif same:
                after += 1
            else:
                self.proofs = -1  # never: something was asleep
                return {"met_s": round((met - high) / song.rate, 1), "kept_to_it": False}
        if after * SEAM_S >= SURE_S:
            self.proofs += 1
        return {"met_s": round((met - high) / song.rate, 1), "kept_to_it": True} if met >= 0 else {"met_s": None}

    def _settle(
        self, song: Song, pieces: list[Piece], low: int, stop: int, anew: bool = False,
        gaps: Sequence[tuple[int, int]] = (),
    ) -> None:  # fmt: skip
        """The new sound becomes the song's, and the marks left on the way take the place of the old ones there. `anew`:
        to its last bit. `gaps`: what was not played, since it is silence as before. The marks there are still good."""
        begin, end = (
            self._news(song, pieces, low, stop, min(TRIM_DB, self.join_db)) if song.done and not anew else (low, stop)
        )
        for _k, into, a, b in pieces:
            a, b = max(a, begin), min(b, end)
            if a < b:
                song.old[:, a:b] = song.new[into][:, a:b]
        song.done = True
        for k in range(song.cores):
            for cell in np.flatnonzero(song.board[k]):
                at = int(cell) * song.grid
                line = _line(song, self.take, k, at)
                if any(k == by and a <= at <= b for by, _into, a, b in pieces):
                    if at in self.marks:
                        self._dismiss(at)
                    self.marks[at] = (line, True)
                else:
                    with contextlib.suppress(OSError):
                        _tell(line, {})
        for at, (line, exact) in list(self.marks.items()):
            if any(a < at <= b for a, b in gaps):
                continue
            if exact and low < at < stop and not line.startswith(str(song.folder / f"{self.take}-")):
                self.marks[at] = (line, False)  # it has heard the song as it was before

    @staticmethod
    def _news(song: Song, pieces: list[Piece], low: int, stop: int, limit: float = TRIM_DB) -> tuple[int, int]:
        """From where to where the new sound is another than the old: what lies around that keeps its old samples."""

        def same(at: int) -> bool:
            for _k, into, a, b in pieces:
                a, b = max(a, at), min(b, at + song.seam, stop)
                if a < b:
                    old, now = song.old[:, a:b], song.new[into][:, a:b]
                    apart = apart_db(old, now)
                    if apart is None:  # as good as silent, but a distortion after it can make much of that
                        apart = limit if np.abs(old - now).max() > HEARD_AS_ONE else limit - 1
                    if apart >= limit:
                        return False
            return True

        begin, end = low, stop
        while begin < stop and same(begin):
            begin += song.seam
        while end > begin and same(end - song.seam):
            end -= song.seam
        return min(begin, stop), end

    def close(self) -> None:
        self.hush()
        self._forget()


def _serve(pipe: Connection, device: Device, rate: int, cores: int) -> None:
    """The seat's process: load the plug-in, be told its settings, then answer one request at a time until the pipe
    closes."""
    seat: Seat | None = None
    loaded = None
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # ctrl-C in the terminal is for who asks, who then closes the pipe
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        with contextlib.suppress(Exception):  # the seat tries once more, and says why it cannot be
            loaded = host.blank(device, rate)
        device, blobs, book = pipe.recv()
        seat = Seat(device, Path(blobs), rate, cores, Path(book) if book else None, loaded)
        pipe.send(("open", {"delay": seat.fx.delay, "instrument": seat.fx.is_instrument, "name": seat.fx.name}))
        while True:
            word, what = pipe.recv()
            asks: dict[str, Callable[[Any], Any]] = {
                "shape": seat.shape, "run": seat.run, "check": seat.check, "listen": seat.listen, "hush": seat.hush,
                "right": seat.is_right, "thin": seat.thin, "accept": seat.accept,
            }  # fmt: skip
            pipe.send(("done", asks[word](what)))
            seat.tidy()  # who asked has gone on by now
    except (EOFError, OSError, KeyboardInterrupt):
        pass
    except Exception:
        with contextlib.suppress(OSError):
            pipe.send(("failed", traceback.format_exc()))
    finally:
        if seat is not None:
            seat.close()
        os._exit(0)  # some plug-ins crash while a process that held them is taken down


class KeptPlugin(host.Hosted):
    """A plug-in in a seat, used like one that is open here. Without `blobs` it is a spare: loaded and with no settings
    yet, which `be` gives it. That is most of the way of opening it, made before anyone waits for it."""

    transport = True

    def __init__(self, device: Device, blobs: Path | None, rate: int, cores: int = 1, book: Path | None = None) -> None:
        self.rate, self.name = rate, device["name"]
        self._pipe: Any
        self._process: Any
        if rust_host.program():
            self._process = rust_host.Process("--seat")
            self._pipe = rust_host.SeatLine(self._process.end)
            self._pipe.say({"blank": {"device": device, "rate": rate, "cores": cores}})
        else:
            self._pipe, theirs = get_context("spawn").Pipe()
            self._process = get_context("spawn").Process(target=_serve, args=(theirs, device, rate, cores), daemon=True)
            self._process.start()
            theirs.close()
        self._open = False
        self.broken = False  # its process has ended: nothing more comes from it
        self._names: list[str] = []
        self._blocks: list[SharedMemory] = []
        self._quiet = np.zeros(0, dtype=bool)  # which blocks of its raw output are quiet (`_pass_on`)
        self._lock = threading.Lock()
        self.last: dict[str, Any] = {}  # how the last render was made
        self.afresh: threading.Event | None = None  # see `_hear`
        self.exact = False  # is what it holds of the song what one piece makes, and not stretches put together?
        self.exacting = False  # see `Seat.exacting`
        self.most = 64  # marks that it may leave in a song: each is a process (`keep.House.marks`)
        self.sure = False  # has it been seen to sound as before again for good? (`Seat._look_back`)
        self.holds = 0  # bytes of sound: the song as it goes in and as it comes out
        if blobs is not None:
            self.be(device, blobs, book)

    def be(self, device: Device, blobs: Path, book: Path | None = None) -> None:
        """Take this device's settings, once."""
        self.moves = device.get("moves") or ()
        opened = {key: value for key, value in device.items() if key != "moves"}
        with contextlib.suppress(OSError):  # it has ended: `wait` says so
            self._pipe.send((opened, str(blobs), str(book) if book else None))

    def lives(self) -> bool:
        return self._process.is_alive()

    def _answer(self) -> Any:
        # The copies that it left behind hold the pipe open too, and stay for as long as its process is not taken away,
        # which is what asking whether it lives does. So the pipe alone would never say that it has ended.
        while not self._pipe.poll(0.25) and self._process.is_alive():
            pass
        try:
            if not self._pipe.poll():
                raise EOFError
            word, what = self._pipe.recv()
        except (EOFError, OSError) as exc:
            self.broken = True
            raise host.HostError(f"{self.name}: its process ended ({self._process.exitcode})") from exc
        if word == "failed":
            self.broken = True
            raise host.HostError(f"{self.name} failed in its process:\n{what}")
        return what

    def is_open(self) -> bool:
        """Is `wait` over at once?"""
        return self._open or self._pipe.poll() or not self.lives()

    def wait(self) -> None:
        """Until the plug-in is open and warm."""
        if not self._open:
            found = self._answer()
            self.delay, self.is_instrument, self.name = found["delay"], found["instrument"], found["name"]
            self._open = True

    def _ask(self, word: str, what: Any) -> Any:
        with contextlib.suppress(OSError):  # it has ended: `_answer` says so
            self._pipe.send((word, what))
        return self._answer()

    def _attach(self, names: list[str]) -> bool:
        """Look at the seat's two arrays. Answers whether they are the ones of before."""
        if names == self._names:
            return True
        self._let_go()
        self._names, self._blocks = names, [_attached(name) for name in names]
        return False

    def _let_go(self) -> None:
        for block in self._blocks:
            with contextlib.suppress(OSError, BufferError):
                block.close()
        self._names, self._blocks = [], []

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[host.Note] = ()
    ) -> np.ndarray:
        with self._lock:
            self.wait()
            began = time.perf_counter()
            pad = self.lag % BLOCK if self.moves else 0
            total = frames + self.delay + pad
            self.holds = 2 * 2 * total * 4
            shape = {"total": total, "tempo": tempo, "start": start_beat, "fed": audio is not None, "pad": pad}
            known = self._attach(self._ask("shape", (shape, self.most)))
            held, made = (_stereo_in(b, total)[:, pad:] for b in self._blocks)
            fed = host._stereo(audio, total - pad) if audio is not None else None
            events = [[at + pad, list(data)] for at, data in host._events(notes, tempo, self.rate)]
            asked = {"events": events, "moves": list(self.moves), "lag": self.lag, "exacting": self.exacting}
            heard = self.afresh is not None and self._hear(asked, fed, total, pad, self.afresh)
            span = (
                _put(held, fed, known and not heard, 0.0 if self.exacting else HEARD_AS_ONE)
                if fed is not None
                else None
            )
            answer = self._ask("run", {**asked, "changed": span and [at + pad for at in span], "afresh": heard})
            self.sure = bool(answer.pop("sure", self.sure))
            whole = answer["from"] == 0 and answer["to"] == total
            self.exact = answer["stretches"] <= 1 and (self.exact or whole)
            if audio is None:
                out = np.array(made[:, self.delay :])
            else:
                blocks = -(-made.shape[1] // host.SILENCE_BLOCK)
                if not known or len(self._quiet) != blocks:
                    self._quiet, answer = np.zeros(blocks, dtype=bool), {**answer, "from": 0, "to": total}
                out = _pass_on(made, self._quiet, max(0, answer["from"] - pad), max(0, answer["to"] - pad), self.delay)
            del held, made
            self.last = {**answer, "seconds": round(time.perf_counter() - began, 4)}
            return out

    def _hear(
        self, asked: dict[str, Any], fed: np.ndarray | None, total: int, pad: int, enough: threading.Event
    ) -> bool:  # fmt: skip
        """With `afresh`, nobody waits for this render: play the song in one piece from its start, so that what is held
        of it is exact to the last bit. A render that somebody waits for is made of stretches, and they are not. What is
        held already stays as it is until that is done, and also where it is `enough` before."""
        step = int(HEAR_S * self.rate) // BLOCK * BLOCK
        first = {**asked, "begin": 0, "heed": 0, "afresh": True}
        for at in range(0, total, step):
            until = min(at + step, total)
            if enough.is_set():
                self._ask("hush", None)
                raise host.HostError(f"{self.name}: somebody waits for another render")
            piece = np.zeros((2, until - at), dtype=np.float32)
            if fed is not None:
                piece[:, max(0, pad - at) :] = fed[:, max(0, at - pad) : max(0, until - pad)]
            if self._ask("listen", {**first, "until": until, "piece": piece, "settle": False}) is None:
                return False
            first = {}
        return True

    def accept(self, total: int, pad: int) -> bool:
        """What was listened to last is the song now (`Seat.accept`). Answers whether the seat holds it."""
        with self._lock:
            answer = self._ask("accept", None)
            if answer is None:
                return False
            self.sure = bool(answer.pop("sure", self.sure))
            self.exact = answer["stretches"] <= 1 and self.exact
            made = _stereo_in(self._blocks[1], total)[:, pad:]
            _listen_for_quiet(made, self._quiet, max(0, answer["from"] - pad), max(0, answer["to"] - pad))
            self.last = {**answer, "seconds": 0.0}
            return True

    def did(self) -> dict[str, Any]:
        return {"kept": self.last}

    def shape(self, shape: dict[str, Any]) -> None:
        """Have the seat make room for a song of this shape, if it has not (`Seat.shape`)."""
        with self._lock:
            self.wait()
            self._attach(self._ask("shape", (shape, self.most)))

    def listen(self, asked: dict[str, Any]) -> np.ndarray | None:
        with self._lock:
            made = self._ask("listen", asked)
            return None if made is None else np.asarray(made)

    def hush(self) -> None:
        with self._lock:
            self._ask("hush", None)

    def thin(self, least: int) -> int:
        """`Seat.thin`."""
        with self._lock:
            self.wait()
            return int(self._ask("thin", least))

    def check(self, who: bool = True) -> dict[str, Any]:
        """How far what it holds of its song is from a render in one piece (`Seat.check`)."""
        with self._lock:
            self.wait()
            return dict(self._ask("check", who))

    def stop(self) -> None:
        """End its process, whatever it is doing: who waits for it gets a `host.HostError`."""
        self.broken = True
        self._process.terminate()

    def close(self) -> None:
        self._let_go()
        with contextlib.suppress(OSError):
            self._pipe.close()
        self._process.join(5)
        if self._process.is_alive():
            self._process.kill()


class Listening(host.Hosted):
    """A kept plug-in while a stretch of the song is listened to before the song is rendered (zpkt.daw.first): each
    `run` is given that stretch from its first frame, a little longer each time, and only the new end of it is played.

    `begin` is the stretch's first frame in the song, whose render is `frames` long and starts at `start_beat`. The
    last `late` frames of what it is given are not the song's yet: the plug-ins before it still hold them back."""

    transport = True

    def __init__(
        self, fx: KeptPlugin, moves: Sequence[Move], lag: int, notes: Sequence[host.Note], *, begin: int, heed: int,
        frames: int, start_beat: float, late: int,
    ) -> None:  # fmt: skip
        fx.wait()
        self.over = frames  # where in the song the edit has ended, for `goes_on`
        self.settles = False  # what comes now is no more for listening, but to come back to the song of before
        self.fx, self.moves, self.lag, self.notes, self.late = fx, moves, lag, notes, late
        self.name, self.rate, self.delay, self.is_instrument = fx.name, fx.rate, fx.delay, fx.is_instrument
        self.begin, self.heed, self.frames, self.start_beat = begin, heed, frames, start_beat
        self.pad = lag % BLOCK if moves else 0
        self.at = -1  # in the frames of the seat's arrays
        self._raw, self._out = host.Grown(), host.Grown()  # its sound as it makes it, and as the next device gets it
        self._same = True  # so far that is what the seat holds of the song, to the last bit
        self._over = False  # nobody wants any more of it (`stop`)
        self._fed = -1  # what the seat has played; the rest is known without it (`_rests`)
        self._other = 0  # so far what goes into it is not what the seat holds of the song
        self._back = False  # it is as before since then, and rests
        self._turn = threading.Lock()  # `goes_on` is asked while a later round is under way

    def run(
        self, audio: np.ndarray | None, *, frames: int, tempo: float, start_beat: float, notes: Sequence[host.Note] = ()
    ) -> np.ndarray:
        with self._turn:
            return self._run(audio, frames, tempo)

    def _run(self, audio: np.ndarray | None, frames: int, tempo: float) -> np.ndarray:
        shift, total = self.begin + self.pad, self.frames + self.delay + self.pad
        whole = self.begin + frames >= self.frames  # the song's end: nobody holds anything back any more
        until = total if whole else min((shift + frames - self.late) // BLOCK * BLOCK, total)
        asked: dict[str, Any] = {"until": until, "settle": self.settles, "exacting": self.fx.exacting}
        if self.at < 0:
            shape = {"total": total, "tempo": tempo, "start": self.start_beat, "fed": audio is not None}
            self.fx.shape({**shape, "pad": self.pad})
            self.at = self._fed = -(-shift // BLOCK) * BLOCK
            events = [[at + self.pad, list(data)] for at, data in host._events(self.notes, tempo, self.rate)]
            asked |= {"begin": self.at, "heed": self.heed + self.pad, "events": events}
            asked |= {"moves": list(self.moves), "lag": self.lag}
        while self.at < until:
            if self._over:
                raise host.HostError(f"{self.name} is not listened to any more")
            to = min(until, self.at + int(LISTEN_S * self.rate) // BLOCK * BLOCK)
            if self._rests(audio, shift, to, total):
                piece = self._old(total)[:, self.at : to]
            else:
                piece = self._listen(audio, asked, shift, to)
                asked = {"settle": self.settles, "exacting": self.fx.exacting}
                self._same = self._same and np.array_equal(self._old(total)[:, self.at : to], piece)
            self._raw.room(to - shift)[:, self.at - shift : to - shift] = piece
            self._pass_on(self.at - shift, to - shift)
            self.at = to
        return self._out.room(frames)[:, :frames]

    def _listen(self, audio: np.ndarray | None, asked: dict[str, Any], shift: int, to: int) -> np.ndarray:
        """What the seat plays from `at` to `to`, and what it was spared before that if it has to go on after all."""
        while True:
            end = min(self.at, self._fed + int(LISTEN_S * self.rate) // BLOCK * BLOCK) if self._fed < self.at else to
            if audio is not None:
                asked["piece"] = np.ascontiguousarray(host.seen(audio, self._fed - shift, end - shift))
            piece = self.fx.listen({**asked, "until": end})
            if piece is None:
                raise host.HostError(f"{self.name} cannot be copied")
            self._fed = end
            if end == to:
                return np.asarray(piece)
            asked = {"settle": self.settles, "exacting": self.fx.exacting}

    def _rests(self, audio: np.ndarray | None, shift: int, to: int, total: int) -> bool:
        """Is what comes until `to` known, since the plug-in is back at what it holds of the song and so is what goes
        into it? Then it is not played: the next plug-in need not wait for it, and rests sooner itself."""
        if audio is None or self.is_instrument:
            return False
        fed = host.seen(audio, self.at - shift, to - shift)
        held = _stereo_in(self.fx._blocks[0], total)[:, self.at : to]
        other = np.abs(fed - held).max(axis=0) > (0.0 if self.fx.exacting else HEARD_AS_ONE)
        if other.any():
            self._other, self._back = self.at + int(np.flatnonzero(other)[-1]) + 1, False
        elif self.settles and not self._back:
            since = self.at - max(self._other, self.over + self.pad)
            # Also in the last `JOIN_S` alone, which may be silent: only then does the seat take the song as it is now.
            back = since >= int(REST_S * self.rate) and self._is_back(REST_S)
            self._back = back and self._is_back(JOIN_S)
        return self._back

    def _old(self, total: int) -> np.ndarray:
        """What the seat holds of the song."""
        return _stereo_in(self.fx._blocks[1], total)

    def _pass_on(self, begin: int, end: int) -> None:
        """These frames are new: what is Live's silence in them (it looks two blocks back) and the delay taken out."""
        begin = begin // host.SILENCE_BLOCK * host.SILENCE_BLOCK
        back = max(0, begin - 2 * host.SILENCE_BLOCK)
        piece = host.live_silence(self._raw.sound[:, back:end])[:, begin - back :]
        begin, end = begin - self.delay, end - self.delay
        if end > 0:
            self._out.room(end)[:, max(0, begin) : end] = piece[:, max(0, -begin) :]

    def stop(self) -> None:
        """Whoever is still at a later round of it need not finish."""
        self._over = True

    def accept(self) -> bool:
        """The song goes on as before after this: have the plug-in hold it as it is now."""
        self.stop()
        self.close()
        return self.at < 0 or self.fx.accept(self.frames + self.delay + self.pad, self.pad)

    def right(self) -> bool:
        with self.fx._lock:
            return self.at < 0 or bool(self.fx._ask("right", None))

    def goes_on(self, long_s: float) -> bool:
        """Is the plug-in back at what it holds of the song: the same all the time, or again for `long_s`? An instrument
        takes longer to show it, and is only believed once it has kept to that (`Seat._look_back`)."""
        with self._turn:
            # At first: a drum pad that is not hit is not played either.
            return self.at < 0 or self._back or self._is_back(long_s)

    def _is_back(self, long_s: float) -> bool:
        if self._same:
            return True
        shift = self.begin + self.pad
        old = self._old(self.frames + self.delay + self.pad)[:, shift : self.at]
        made = self._raw.sound[:, : self.at - shift]
        if self.is_instrument and not self.fx.sure:
            return False
        long = int((SURE_S if self.is_instrument else long_s) * self.rate)
        after = max(0, self.over - self.begin)
        if gone_quiet(old[:, after:], made[:, after:], self.rate, self.fx.exacting):
            return True
        return made.shape[1] >= long and alike_for(
            old[:, -long:], made[:, -long:], self.rate, EXACT_JOIN_DB if self.fx.exacting else JOIN_DB
        )

    def close(self) -> None:
        with contextlib.suppress(host.HostError):  # its process has ended, and `run` has said so
            self.fx.hush()


def _put(held: np.ndarray, fed: np.ndarray, known: bool, least: float = HEARD_AS_ONE) -> tuple[int, int] | None:
    """Write `fed` over `held` and answer the first and last frame where they differed (None: nowhere)."""
    if not known:
        held[:] = fed
        return 0, held.shape[1]
    whole = held.shape[1] // BLOCK * BLOCK
    other = np.abs(held - fed) > least
    apart = np.flatnonzero(np.append(other[:, :whole].reshape(2, -1, BLOCK).any(axis=(0, 2)), other[:, whole:].any()))
    if not len(apart):
        return None
    first, last = int(apart[0]) * BLOCK, min((int(apart[-1]) + 1) * BLOCK, held.shape[1])
    held[:, first:last] = fed[:, first:last]
    return first, last


_books: dict[Path, tuple[tuple[int, int, int], dict[str, Any]]] = {}  # as they were read, each with the file's stamp


def noted(book: Path | None) -> dict[str, Any]:
    """What is known of each plug-in as it is set (`known_as`): what a Seat learned."""
    if book is None:
        return {}
    try:
        found = book.stat()
        stamp = found.st_mtime_ns, found.st_size, found.st_ino
        if (read := _books.get(book)) is None or read[0] != stamp:
            held = json.loads(book.read_text())
            known = held.items() if isinstance(held, dict) else ()
            read = stamp, {n: what for n, what in known if isinstance(what, dict) and what.get("rules") == RULES}
            _books[book] = read
    except (OSError, ValueError):
        return {}
    return {name: dict(what) for name, what in read[1].items()}


def alike(book: Path | None, name: str) -> dict[str, Any]:
    """What a plug-in may be expected to do because it did so with other settings. Only what cannot make a sound wrong
    is taken over: how fast it is and how soon it forgets."""
    kind = name.rsplit(" ", 1)[0]
    others = [what for other, what in noted(book).items() if other.rsplit(" ", 1)[0] == kind and "pace" in what]
    if not others:
        return {}
    paces = sorted(what["pace"] for what in others)
    return {"meets": max(what["meets"] for what in others), "pace": paces[len(paces) // 2]}


def touchy(book: Path | None, name: str) -> bool:
    """Does this plug-in turn a change in the last bit of its input into one that counts (`Seat.check`)? With settings
    that nobody has asked about yet: does it with any others?"""
    known, kind = noted(book), name.rsplit(" ", 1)[0]
    asked = {other: what["rounding"] for other, what in known.items() if "rounding" in what}
    if name in asked:
        return bool(asked[name] >= SAME_DB)
    return any(found >= SAME_DB for other, found in asked.items() if other.rsplit(" ", 1)[0] == kind)


def note(book: Path, name: str, **values: Any) -> None:
    held = noted(book)
    held[name] = {**held.get(name, {}), **values, "rules": RULES}
    book.parent.mkdir(parents=True, exist_ok=True)
    tmp = book.with_name(f"{book.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(held, indent=1, sort_keys=True))
    tmp.replace(book)


def known_as(device: Device) -> str:
    """One name for a plug-in as it is set: the same settings are the same name."""
    said = [device.get(what) for what in ("path", "state", "program", "state_kind", "pdc_rate")]
    return f"{device['name']} ({device['kind']}) {sha(json.dumps(said).encode())[:12]}"
