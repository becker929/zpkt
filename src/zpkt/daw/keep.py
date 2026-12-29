"""`zpkt daw keep`: a process that stays between renders, with the plug-ins open.

    zpkt daw render song_HW003_drums ...       # starts it, unseen; the render runs there, its lines are printed here
    zpkt daw keep --check                      # is what each plug-in holds of its song right?
    zpkt daw keep --stop                       # end it now: it ends by itself after 20 minutes without a render
    zpkt daw keep                              # in a terminal instead, to see what it does; ctrl-C ends it

Without it, each `zpkt daw render` starts Python, opens every plug-in it needs, warms them and renders whole songs
through them. With it, all of that is there already: each plug-in is kept open and renders only what an edit changed
(zpkt.daw.kept). Everything else is the same: the same jobs, the same cache, the same files.

With the quick door (`zpkt-daw/`, in Rust) in the place of the `zpkt` command, a render that finds this process starts
no Python at all: the door sends its arguments and its environment, and all the rest is done here, the edit model's
options of shadow mode too. What this process does not do, the door starts a Python for.

`zpkt daw render` looks for it by itself and starts one where there is none (`start`), or in the place of one that runs
other code (after a pull). It renders on its own when it is asked to (`--on-its-own`, or `ZPKT_DAW_KEEP=off` for every
render), when the render may go to Live, and when somebody has one of other code open in a terminal.

A process that stays anyway, such as the app, keeps its plug-ins itself (`at_home`).

What a plug-in kept open makes is joined to the sound of before, and each join is only checked where it is made. So
every render of this kind is quick (`render.Render(quick=True)`) and proved afterwards (`Prover`): the same song is
rendered whole while nobody waits, and its files take the place of the quick ones. Where the two are apart, the
plug-in at fault is found and never joined again.
"""

from __future__ import annotations

import atexit
import contextlib
import fcntl
import gc
import hashlib
import importlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import drumrack, host, kept, memory, render, runs, wav, workers
from zpkt.daw.jobs import Job, OursJob
from zpkt.daw.model import Device, Move

SEATS = 64  # so many plug-ins are kept open at most; the one not used for the longest is closed first
MARKS = 1000  # nor do they leave more marks in a song than this, all together: each is a process
SPARE = 1 / 16  # so much of the machine's memory is left unused
SEAT_B = 60 << 20  # a plug-in that is open, before it holds anything of a song
MARK_B = 8 << 20  # a mark: what the plug-in changes of its memory until the next one, 2 to 25 MB
LEAST = 3  # marks that each plug-in may leave all the same
PACE = 130.0  # times real time: a plug-in that nobody has timed yet
KINDS = ("vst2", "vst3")
_later: list[Callable[[], object]] | None = None  # in `serve`: what nobody has to wait for
_after: ThreadPoolExecutor | None = None  # who does it
READY_S = 0.15  # an edit that takes longer to begin should say why
_reached: list[tuple[str, float]] = []  # what the render under way here has done so far, and when
IDLE_S = 20 * 60.0  # the app closes a plug-in that nothing has asked for so long

_HOME = threading.Lock()
_house: House | None = None  # the one of this process
_say: Callable[[str], None] | None = None
DOOR = 1  # what the quick door says and is told (zpkt-daw/crates/zpkt-cli): another number is another door
END_S = 20.0  # closing the plug-ins takes no longer
PAUSE_S = 1.0  # so long after a render nothing else has been asked for: then it is proved


def code() -> str:
    """The code this process would render with, as one name."""
    files = sorted(Path(__file__).parent.glob("*.py"))
    return hashlib.sha256("".join(f"{f.name}{f.stat().st_mtime_ns}" for f in files).encode()).hexdigest()[:16]


def _refused(asked: dict[str, Any], mine: str) -> dict[str, str] | None:
    """Why who asks has to do it alone. A Python says which code it has. The quick door (zpkt-daw/) reads no Python and
    few settings, so what a Python looks at before it asks is looked at here."""
    if "door" not in asked:
        return None if asked.get("code") == mine else {"other": mine}
    if asked["door"] != DOOR or code() != mine or Path(asked["bin"]).resolve() != Path(sys.prefix, "bin").resolve():
        return {"other": mine}  # newer code here, another door, or a door of another checkout
    try:
        theirs, now = config.load(asked["env"]), config.load()
    except (ValueError, OSError) as exc:
        return {"yours": f"{exc}"}
    if theirs != now:
        return {"yours": "it has other settings in its environment"}
    if now != config.rig():  # rig.toml was changed since
        config.rig.cache_clear()
    return None


def _address() -> str:
    """The socket's path: short (a Mac allows 104 letters), the user's own, one for each data folder."""
    name = hashlib.sha256(str(runs.home().resolve()).encode()).hexdigest()[:12]
    return str(Path(tempfile.gettempdir()) / f"zpkt-{os.getuid()}-{name}.sock")


def say(line: str) -> None:
    """A line about what is done while nobody waits: in the terminal of `zpkt daw keep`, and nowhere in the app."""
    if _say is not None:
        _say(line)


def reached(what: str) -> None:
    """A render that somebody waits for has got so far."""
    _reached.append((what, time.perf_counter()))


def got_ready() -> float:
    """How long it took until the first plug-in could play for this render, in seconds. Where that was long, `say` which
    part of it was."""
    took = _reached[-1][1] - _reached[0][1]
    if took > READY_S:
        parts = [(now - before, what) for (_was, before), (what, now) in pairwise(_reached)]
        say(f"{took:.2f} s to get ready: {', '.join(f'{long:.2f} s {what}' for long, what in parts if long > 0.005)}")
    _reached.clear()
    return took


def later(work: Callable[[], object]) -> None:
    """Do this once who asked for the render has it, where a process stays to do it. Else now."""
    if _later is None or _after is None:
        work()
    elif wav.quiet.is_set():  # nobody waits now (`Prover`)
        _after.submit(work)
    else:
        _later.append(work)


def _by_and_by() -> None:
    wav.quiet.set()
    while _later and _after:
        _after.submit(_later.pop(0))


# ---- the plug-ins ----------------------------------------------------------------------------------------------------


def keepable(devices: Sequence[Device]) -> bool:
    """Can every plug-in of this chain be kept open? Not an Audio Unit (pedalboard has it), nor one with an envelope
    on its own switch: those chains are rendered by a process of their own, as without `zpkt daw keep`."""
    for device in devices:
        inside = [d for chain in device.get("parallel") or [] for d in chain]
        rack = device.get("rack")
        inside += list(drumrack.devices(rack)) if rack else []
        if not keepable(inside):
            return False
        if device["kind"] not in (*KINDS, "live", "parallel"):
            return False
        if device.get("switch") and device.get("native") is None:  # it is given pieces of the song, one after another
            return False
    return True


def _place(devices: Sequence[Device]) -> str:
    """A chain, as one name: its plug-ins with their settings, in order."""
    return json.dumps([kept.known_as(d) if d["kind"] in KINDS else d["name"] for d in devices])


def _shared(one: str, other: str) -> int:
    """How much two places have in common (`House.place`): the devices that stand in the same spot of both chains."""
    here, there = json.loads(one), json.loads(other)
    return sum(a == b for a, b in zip(here, there, strict=False)) - abs(len(here) - len(there))


class Lent(host.Hosted):
    """A kept plug-in while a chain has it: closing it gives it back."""

    transport = True

    def __init__(self, house: House, fx: kept.KeptPlugin, moves: Sequence[Move] = ()) -> None:
        self.house, self.fx, self.name, self.rate, self.moves = house, fx, fx.name, fx.rate, moves
        self.enough: threading.Event | None = None  # set: nobody wants to hear it any more (`House.warm`)
        self._turn, self._plays = threading.Lock(), False

    @property
    def delay(self) -> int:  # type: ignore[override]
        self.fx.wait()
        return self.fx.delay

    def run(self, audio: Any, **asked: Any) -> Any:
        self.fx.moves, self.fx.lag = self.moves, self.lag
        with self._turn:
            if self.enough is not None and self.enough.is_set():
                raise host.HostError(f"{self.name}: somebody waits for another render")
            self._plays = True
        try:
            return self.fx.run(audio, **asked)
        finally:
            with self._turn:
                self._plays = False

    def stop(self) -> None:
        """Once it is `enough`: end it if it plays. One that waits for its turn, or has played, stays open: whoever
        needs it next would have to open it again."""
        with self._turn:
            if self._plays:
                self.fx.stop()

    def did(self) -> dict[str, Any]:
        return self.fx.did()

    def close(self) -> None:
        self.house.back(self.fx)


def _plugins(devices: Sequence[Device]) -> Iterator[Device]:
    """The plug-ins of a chain, also those inside of racks."""
    for device in devices:
        yield from _plugins([d for chain in device.get("parallel") or [] for d in chain])
        rack = device.get("rack")
        yield from _plugins(list(drumrack.devices(rack))) if rack else ()
        if device["kind"] in KINDS:
            yield device


def _lent(chain: Sequence[host.Hosted]) -> Iterator[Lent]:
    """The kept plug-ins of a chain that is open."""
    for fx in chain:
        if isinstance(fx, Lent):
            yield fx
        yield from _lent(fx.inner())


class House:
    """The plug-ins that are open, and who has them."""

    def __init__(self, cores: int, seats: int = SEATS, book: Path | None = None) -> None:
        self.cores, self.seats, self.book = cores, seats, book
        self._lock = threading.RLock()
        self._free: dict[kept.KeptPlugin, tuple[str, str, float]] = {}  # settings, the place it was last in, when
        self._out: dict[kept.KeptPlugin, tuple[str, str]] = {}
        self._asked: dict[str, set[str]] = {}  # each plug-in, and the settings it has been asked for with
        self._spares: dict[str, kept.KeptPlugin] = {}  # one with no settings yet, for a plug-in that gets new ones
        self._like: dict[str, tuple[Device, int]] = {}
        self._most: dict[str, int] = {}  # how many marks each plug-in of the song may leave (`plan`)
        self.left_out = 0  # plug-ins that `warm` has not opened, for want of memory
        self.place = ""  # the chain that is being opened, by its devices
        self._warming: list[Lent] = []

    def open_chain(self, devices: Sequence[Device], blobs: Path, rate: int) -> list[host.Hosted]:
        """A chain's devices as host.open_chain gives them, its plug-ins kept ones."""
        with self._lock:
            self.place = _place(devices)
            host.lender = self.lend
            try:
                return host.open_chain(devices, blobs, rate)
            finally:
                host.lender = None

    def lend(self, device: Device, blobs: Path, rate: int) -> host.Hosted:
        """The plug-in with these settings: the one that was last in this place (it holds that song), or any, or
        a new one."""
        with self._lock:
            settings, plug = f"{kept.known_as(device)} {rate}", f"{device['path']} {device['name']} {rate}"
            self._asked.setdefault(plug, set()).add(settings)
            self._like[plug] = (device, rate)
            for gone in [fx for fx in self._free if not fx.lives()]:  # a plug-in may crash while nobody uses it
                del self._free[gone]
                gone.close()
            found = [fx for fx, (what, _place, _at) in self._free.items() if what == settings]
            fx = max(found, key=lambda f: _shared(self._free[f][1], self.place), default=None)
            spare = self._spares.pop(plug, None) if fx is None else None
            if fx is None:
                self._make_room()
                fx = spare if spare and spare.lives() else kept.KeptPlugin(device, None, rate, self.cores)
                fx.be(device, blobs, self.book)
            else:
                del self._free[fx]
            self._out[fx] = (settings, self.place)
            fx.most = self._most.get(kept.known_as(device)) or self.marks()
            return Lent(self, fx, device.get("moves") or ())

    def exacting(self, jobs: Mapping[str, Job]) -> set[str]:
        """The jobs of a render that a plug-in comes after which makes much of the last bit, and the chains it is in: a
        join that is good enough anywhere else is not good enough there."""
        found = set[str]()
        for fp, job in reversed(list(jobs.items())):  # what goes into a job comes before it
            touchy = job["kind"] == "ours" and any(
                kept.touchy(self.book, kept.known_as(device)) for device in _plugins(job["devices"])
            )
            if fp in found or touchy:
                found |= {fp, *job["deps"]}
        return found

    def marks(self) -> int:
        """How many marks each plug-in may leave: a user may have only so many processes, and others need some too."""
        return max(LEAST, min(MARKS, os.sysconf("SC_CHILD_MAX") // 3) // (len(self._free) + len(self._out)))

    def _settings(self) -> list[str]:
        return [*(what for what, _place, _at in self._free.values()), *(what for what, _place in self._out.values())]

    def _to_open(self, devices: Iterable[Device]) -> list[str]:
        """Those of these plug-ins that are not open."""
        there = Counter(what.rsplit(" ", 1)[0] for what in self._settings())
        names = [kept.known_as(device) for device in devices]
        return list((Counter(names) - there).elements())

    def _paces(self, names: Sequence[str]) -> list[float]:
        """How many times faster than the song each of these plays, as far as anybody has timed it."""
        known = kept.noted(self.book)
        kinds: dict[str, float] = {
            name.rsplit(" ", 1)[0]: what["pace"] for name, what in known.items() if what.get("pace")
        }
        return [known.get(name, {}).get("pace") or kinds.get(name.rsplit(" ", 1)[0]) or PACE for name in names]

    def plan(self, jobs: Mapping[str, Job], frames: int) -> None:
        """How many marks may each plug-in of this render leave? Half of the memory that nobody uses, less what they
        need anyway, is for marks: while a song is played again its old marks are still there. A slow plug-in gets more
        of them: with n marks an edit waits for 1/n of what it takes to play the song, and the least all together comes
        of n that goes by the root of that."""
        chains = {job.get("slot", fp): job["devices"] for fp, job in jobs.items() if job["kind"] == "ours"}
        devices = [device for chain in chains.values() if keepable(chain) for device in _plugins(chain)]
        with self._lock:
            new = self._to_open(devices)
        if not new:
            return
        room = memory.unused() - SPARE * memory.total() - len(new) * (SEAT_B + 16 * frames)
        marks = min(MARKS, os.sysconf("SC_CHILD_MAX") // 3, max(0, int(room / 2 / MARK_B)))
        say(f"room for {marks} marks of {len(new)} plug-ins: nobody uses {memory.unused() / 2**30:.1f} GB")
        slow = [pace**-0.5 for pace in self._paces(new)]
        self._most |= {name: max(LEAST, int(marks * by / sum(slow))) for name, by in zip(new, slow, strict=True)}

    def ease(self) -> int:
        """Is memory short although nothing is played? Then every second mark goes. Answers how many are left."""
        left = 0
        for _ in range(3):
            with self._lock:
                resting = [] if self._out else [fx for fx in self._free if fx.holds]
            if not resting or memory.unused(0.0) > SPARE * memory.total() / 2:
                break
            with contextlib.suppress(host.HostError):
                left = sum(fx.thin(LEAST) for fx in resting)
        return left

    def _stock(self) -> None:
        """Have a spare of each plug-in that has been asked for with more than one setting: a knob turned in Live is
        a new one each time. Only while nothing is rendered."""
        for plug, settings in self._asked.items():
            if len(settings) > 1 and plug not in self._spares and not self._out:
                self._spares[plug] = kept.KeptPlugin(self._like[plug][0], None, self._like[plug][1], self.cores)

    def _make_room(self) -> None:
        """For one more: close those that nothing has asked for the longest."""
        short = memory.unused() < SPARE * memory.total()
        while self._free and (short or len(self._free) + len(self._out) + len(self._spares) >= self.seats):
            oldest = min(self._free, key=lambda fx: self._free[fx][2])
            del self._free[oldest]
            oldest.close()
            short = False  # one for one: what it held is not back at once

    def back(self, fx: kept.KeptPlugin) -> None:
        with self._lock:
            held = self._out.pop(fx, None)
            if held is None:
                return
            if fx.broken:
                fx.close()
            else:
                self._free[fx] = (*held, time.monotonic())
            self._stock()

    def rest(self, idle_s: float) -> None:
        """Close the plug-ins that nothing has asked for in so many seconds."""
        with self._lock:
            old = [fx for fx, (_what, _place, at) in self._free.items() if time.monotonic() - at > idle_s]
            for fx in old:
                del self._free[fx]
                fx.close()
            if not self._free and not self._out:
                self._drop_spares()

    def _drop_spares(self) -> None:
        for fx in self._spares.values():
            fx.close()
        self._spares.clear()
        self._asked.clear()

    def check(self) -> list[str]:
        """What each open plug-in holds of its song against a render of it in one piece, a line each, the furthest
        first (`zpkt daw keep --check`)."""

        def one(fx: kept.KeptPlugin) -> tuple[float, str]:
            found = fx.check()
            if not found:
                return -400.0, f"{fx.name}: nothing to compare"
            said = f"{fx.name}: {found['apart_db']} dB from a render in one piece, most at {found['worst_s']:.0f} s"
            if "rounding_db" in found:
                said += f"; it answers a change of the last bit with {found['rounding_db']} dB"
            if "repeat_db" in found:
                said += f"; a second render of its own is {found['repeat_db']} dB from the first"
            if "copy_db" in found:
                said += f", and a copy's in one piece {found['copy_db']} dB, most at {found['copy_s']:.0f} s"
            return found["apart_db"], said

        with self._lock, ThreadPoolExecutor(self.cores) as pool:
            return [said for _apart, said in sorted(pool.map(one, list(self._free)), reverse=True)]

    def doubt(self, chains: Sequence[Sequence[Device]], enough: threading.Event) -> tuple[list[str], list[str]]:
        """These chains turned out to be off. Answers which of their plug-ins are at fault (each has noted that), and
        which make so much of the last bit of what they hear that no join before them can be exact enough."""
        places = {_place(chain) for chain in chains}
        with self._lock:
            asked = [fx for fx, (_what, place, _at) in self._free.items() if place in places]
        faults, touchy = [], []
        for fx in asked:
            if enough.is_set():
                break
            found = fx.check(who=False)
            with contextlib.suppress(host.HostError):
                fx.hush()  # answered once it is open again: the next render shall not wait for that
            if found.get("rounding_db", -400.0) >= kept.SAME_DB:
                touchy.append(f"{fx.name} ({found['rounding_db']} dB, most at {found['rounding_s']:.0f} s)")
            if found.get("at_fault"):
                faults.append(f"{fx.name} ({found['apart_db']} dB, most at {found['worst_s']:.0f} s)")
        return faults, touchy

    def warm(self, made: render.Render, enough: threading.Event) -> int:
        """Have the plug-ins of every chain of this song open, and holding the song: then the first edit of a track is
        as quick as the next one. The song's sound is in the cache. Those that take longest come first, since memory may
        not be enough for all. Answers how many chains it played."""
        slots = {job.get("slot", fp): job for fp, job in made.jobs.items() if job["kind"] == "ours"}
        jobs = [job for job in slots.values() if not render.arithmetic(job) and keepable(job["devices"])]
        self.plan(made.jobs, made.frames)
        took = {
            job["fp"]: sum(1 / pace for pace in self._paces([kept.known_as(d) for d in _plugins(job["devices"])]))
            for job in jobs
        }
        chains, self.left_out = [], 0
        left = memory.unused() - SPARE * memory.total()
        for job in sorted(jobs, key=lambda job: -took[job["fp"]]):
            with self._lock:
                room = self.seats - len(self._free) - len(self._out) - len(self._spares)
                new = len(self._to_open(_plugins(job["devices"])))
            if enough.is_set() or not all(made.have(fp) for fp in job["deps"]):
                continue
            takes = new * (SEAT_B + 16 * made.frames)
            if new and (new > room or takes > left):
                self.left_out += new
                continue
            left -= takes
            with contextlib.suppress(host.HostError):
                chains.append((job, self.open_chain(job["devices"], made.project.dir / "blobs", made.rate)))

        def play(job: OursJob, chain: list[host.Hosted]) -> int:
            lent = list(_lent(chain))
            try:
                if any(fx.fx.holds for fx in lent):  # a drum pad without notes holds nothing
                    return 0
                self._warming += lent
                for one in lent:
                    one.enough = enough
                    while not one.fx.is_open():  # it goes on opening, whoever waits for something else
                        if enough.wait(0.01):
                            return 0
                with tempfile.TemporaryDirectory(prefix="zpkt-warm-") as folder:
                    asked = made.asks(job)
                    host.run_chain({**asked, "before": None, "output": f"{folder}/heard.npy"}, chain)
                return 1
            except host.HostError:
                return 0  # stopped, or it cannot be kept: whoever needs it says so
            finally:
                self._warming = [fx for fx in self._warming if fx not in lent]
                for fx in chain:
                    fx.close()

        made.settle({fp for job, _chain in chains for fp in job["deps"]})
        with ThreadPoolExecutor(3, thread_name_prefix="daw-warm") as pool:
            return sum(pool.map(lambda both: play(*both), chains))

    def hear_again(self, made: render.Render, off: set[str], enough: threading.Event) -> int:
        """Have the plug-ins hear this song once more, each in one piece: all that hold a sound made of stretches, those
        of the chains that were `off`, and all that come after them. A stretch is as good as exact where it is joined,
        but a distortion further on can lift what is left of a difference by 50 dB (HW003), and every edit that goes on
        from there would have it too. Answers how many chains did."""
        with self._lock:
            held = {place: list[kept.KeptPlugin]() for _what, place, _at in self._free.values()}
            for fx, (_what, place, _at) in self._free.items():
                held[place] += [fx] if fx.holds else []
        again, chains = set[str](), []
        for job in made.jobs.values():  # what goes into a job is made before it
            fed = any(fp in again for fp in job["deps"])
            if job["kind"] == "ours" and not render.arithmetic(job) and all(made.have(fp) for fp in job["deps"]):
                there = held.get(_place(job["devices"]), [])
                if there and (fed or job["fp"] in off or not all(fx.exact for fx in there)):
                    chains.append(job)
                    fed = True
            if fed:
                again.add(job["fp"])

        def play(job: OursJob) -> int:
            if enough.is_set():
                return 0
            chain = self.open_chain(job["devices"], made.project.dir / "blobs", made.rate)
            lent = [fx.fx for fx in _lent(chain)]
            try:
                for fx in lent:
                    fx.afresh = enough
                with tempfile.TemporaryDirectory(prefix="zpkt-again-") as folder:
                    host.run_chain({**made.asks(job), "before": None, "output": f"{folder}/heard.npy"}, chain)
                return 1
            except host.HostError:
                return 0  # somebody waits for another render: what they hold is as it was
            finally:
                for fx in lent:
                    fx.afresh = None
                for one in chain:
                    one.close()

        with ThreadPoolExecutor(3, thread_name_prefix="daw-again") as pool:
            return sum(pool.map(play, chains))

    def cool(self) -> None:
        """Somebody waits for a render: the plug-ins that are still playing for `warm` end."""
        for fx in list(self._warming):
            fx.stop()

    def close(self) -> None:
        with self._lock:
            for fx in [*self._free, *self._out]:
                fx.close()
            self._free.clear()
            self._out.clear()
            self._drop_spares()


class Crew:
    """What renders a render's chains here (as workers.Crew does): threads that borrow the house's plug-ins."""

    def __init__(self, house: House, size: int) -> None:
        self.house, self.size = house, size
        self._opened: dict[str, list[host.Hosted]] = {}
        self._pool = ThreadPoolExecutor(max(1, size), thread_name_prefix="daw-keep")
        self._others: workers.Crew | None = None
        self._exacting: set[str] = set()

    def _other(self) -> workers.Crew:
        self._others = self._others or workers.Crew(self.size)
        return self._others

    def know(self, jobs: Mapping[str, Job], frames: int) -> None:
        self._exacting = self.house.exacting(jobs)
        self.house.plan(jobs, frames)

    def expect(self, name: str, devices: Sequence[Device], blobs: str | Path, rate: int) -> None:
        if not keepable(devices):
            self._other().expect(name, devices, blobs, rate)
        elif name not in self._opened:
            with contextlib.suppress(Exception):  # said when the chain is run
                self._opened[name] = self.house.open_chain(devices, Path(blobs), rate)

    def run(self, name: str, job: dict[str, Any]) -> Future[dict[str, Any]]:
        if not keepable(job["devices"]):
            return self._other().run(name, job)
        return self._pool.submit(self._run, name, job)

    def _run(self, name: str, job: dict[str, Any]) -> dict[str, Any]:
        opened = self._opened.pop(name, None)
        try:
            opened = opened or self.house.open_chain(job["devices"], Path(job["blobs"]), int(job["rate"]))
            for one in _lent(opened):
                one.fx.exacting = name in self._exacting
            # Each plug-in finds what changed in its own input, and has the song's marks to start from: a stretch
            # chosen for the chain as a whole (zpkt.daw.ranges) would only be in the way.
            return host.run_chain({**job, "before": None}, opened)
        except host.HostError:  # a plug-in that cannot be kept: once more, as without `zpkt daw keep`
            return self._other().run(name, job).result()
        finally:
            for fx in opened or []:
                fx.close()

    def stop(self) -> None:
        """Somebody else is asked for: only a process of its own ends in the middle. A kept plug-in is soon done."""
        if self._others is not None:
            self._others.stop()

    def close(self) -> None:
        self._pool.shutdown()
        for chain in self._opened.values():
            for fx in chain:
                fx.close()
        self._opened.clear()
        if self._others is not None:
            self._others.close()


# ---- what was quick is proved ----------------------------------------------------------------------------------------


class Prover:
    """Renders again, whole and by new plug-ins, what a quick render has just answered: one song at a time, and only
    while no other render is asked for."""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._enough = threading.Event()
        self._render: render.Render | None = None

    def make_way(self) -> None:
        """A render is asked for: stop proving the one before. What it made stays marked as only close."""
        self._enough.set()
        if (current := self._render) is not None:  # it may end just now
            current.halt()
        if _house is not None:
            _house.cool()
        if self._thread is not None:
            self._thread.join()
        self._thread = self._render = None

    def prove(
        self, make: Callable[[], render.Render], run: Callable[[render.Render], object], say: Callable[[str], None],
        last: Callable[[], object] = lambda: None, quick: render.Render | None = None,
    ) -> None:  # fmt: skip
        """Once it has been quiet for `PAUSE_S`: `run` the render that `make` answers, and `say` how far off the quick
        one was. `last` is done when all of that is, if nothing else was asked for meanwhile. The plug-ins of the
        `quick` render hear it first if they have not yet (`catch_up`)."""
        self.make_way()
        enough = self._enough = threading.Event()

        def work() -> None:
            from zpkt.daw import first

            if quick is not None and self._catch_up(quick, say):
                return
            if enough.wait(PAUSE_S):
                return
            exact = self._render = make()
            if enough.is_set():
                return
            try:
                run(exact)
                wrong = [row for row in exact.proven if (row["apart_db"] or -400) >= kept.SAME_DB]
                off = [row["devices"] for row in wrong if row["devices"]]
                faults, touchy = _house.doubt(off, enough) if off and _house is not None else ([], [])
                for fault in faults:
                    say(f"at fault: {fault}. From now on it plays from an edit to the song's end")
                for name in touchy:
                    say(f"no fault: {name} is what it makes of a change in the last bit, and joins are not that exact")
                if not touchy and any(row["fp"] in first.joined for row in wrong):  # rendered from now on, not joined
                    first.off.add(str(exact.project.dir))
            except Exception as exc:
                if not enough.is_set():
                    say(f"the quick render could not be proved: {type(exc).__name__}: {exc}")
                return
            say(told(exact.proven))
            if _house is not None:
                count = _house.warm(exact, enough)
                once_more = _house.hear_again(exact, {row["fp"] for row in wrong}, enough)
                if not enough.is_set():
                    last()
                    told_so = f"{count} chains just now, {once_more} once more in one piece"
                    closed = _house.left_out
                    who = f"all plug-ins but {closed}, for want of memory, have" if closed else "every plug-in has"
                    say(f"warm: {who} heard the song ({told_so})")
                self._render = None
                del exact
                gc.collect()  # a render refers to itself, and holds sound until somebody looks for such circles
                _house.ease()

        self._start(work)

    def catch_up(self, quick: render.Render, say: Callable[[str], None]) -> None:
        """An edit was heard and its song joined (zpkt.daw.first): have the plug-ins hear it too, while nobody waits."""
        self.make_way()
        self._enough = threading.Event()
        self._start(lambda: self._catch_up(quick, say))

    def _catch_up(self, quick: render.Render, say: Callable[[str], None]) -> bool:
        """`render.Render.catch_up`. Where the plug-ins hold the song already, it only makes the sound of each chain, for
        the proof: that waits for `PAUSE_S`, and the next render or edit does not wait for it. Else they do: they go on
        from there. Answers whether they came."""
        enough = self._enough
        quick.settle()
        if quick.joined and quick.joined <= quick.taken:
            if enough.wait(PAUSE_S):
                return True
            self._render = quick
        try:
            if not enough.is_set() or self._render is None:
                quick.catch_up()
        except Exception as exc:  # they play it when it is asked for
            if not enough.is_set():
                say(f"the plug-ins have not heard the last edit yet: {type(exc).__name__}: {exc}")
        self._render = None
        return enough.is_set()

    def _start(self, work: Callable[[], object]) -> None:
        self._thread = threading.Thread(target=work, name="daw-prover", daemon=True)
        self._thread.start()

    def wait(self) -> None:
        if self._thread is not None:
            self._thread.join()


def told(proven: Sequence[dict[str, Any]]) -> str:
    """What a proof found, as a line."""
    off = [row for row in proven if (row["apart_db"] or -400) >= kept.SAME_DB]
    if not off:
        chains = sum(bool(row["devices"]) for row in proven)
        return f"proved: {chains} chains rendered whole, and the quick render was the same sound"
    each = (
        f"{row['track']} by {row['apart_db']} dB (most at {row['worst_s']:.0f} s: {row['worst_db']} dB)" for row in off
    )
    return f"corrected: the quick render was off in {'; '.join(each)}. Its files hold the exact sound now"


prover = Prover()


def check() -> list[str]:
    """What the plug-ins kept open in this process hold, against renders in one piece (`House.check`)."""
    return _house.check() if _house else []


def house() -> House | None:
    """The plug-ins that this process keeps open."""
    return _house


def at_home(idle_s: float = IDLE_S) -> None:
    """From now on this process keeps the plug-ins of its renders open. Asked again, it changes nothing."""
    global _house
    with _HOME:
        if workers.hired is not None:
            return
        found = _house = House(max(1, (os.cpu_count() or 4) - 2), book=runs.home() / "plugins.json")
        workers.hired = lambda size: Crew(found, size)
    atexit.register(found.close)

    def look() -> None:
        while True:
            time.sleep(min(60.0, idle_s))
            found.rest(idle_s)

    threading.Thread(target=look, name="daw-keep-idle", daemon=True).start()


# ---- the door --------------------------------------------------------------------------------------------------------


class _Wire(io.TextIOBase):
    """What the render prints, sent to who asked, a message a line."""

    def __init__(self, line: socket.socket, name: str) -> None:
        self.line, self.name = line, name

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        with contextlib.suppress(OSError):  # who asked has gone: the render goes on, its files are kept
            self.line.sendall((json.dumps({self.name: text}) + "\n").encode())
        return len(text)


def serve(
    command: Callable[[list[str]], None], cores: int, say: Callable[[str], None], idle_s: float | None = None
) -> None:
    """Take renders until ctrl-C: `command` is run with each one's arguments, one at a time. With `idle_s` it was
    started for a render that waits already (`start`), and ends once nobody has asked for one for so long."""
    global _after, _later, _house, _say
    address = _address()
    if _call({"code": "?"}, address) is not None:
        raise RuntimeError("zpkt daw keep is running already")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(address)
    house = _house = House(cores, book=runs.home() / "plugins.json")
    door = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    was = os.umask(0o177)  # the user's alone
    try:
        door.bind(address)
    finally:
        os.umask(was)
    door.listen(8)
    mine, home = code(), os.getcwd()
    workers.hired = lambda size: Crew(house, size)
    _later, _say = [], say
    after = _after = ThreadPoolExecutor(1, thread_name_prefix="daw-later")
    wav.later = later
    runs.write_behind(True)
    say(f"keeping plug-ins open for zpkt daw render, {cores} cores; ctrl-C ends it")
    threading.Thread(target=_load, name="daw-load", daemon=True).start()
    try:
        if idle_s is None:
            _again(command)
            os.chdir(home)
        door.settimeout(min(5.0, idle_s or 5.0))
        since = time.monotonic()
        while True:
            try:
                line, _who = door.accept()
            except TimeoutError:
                house.ease()
                if idle_s is not None and time.monotonic() - since > idle_s:
                    break
                continue
            with line, line.makefile() as said:
                try:
                    line.settimeout(None)
                    asked = json.loads(said.readline() or "{}")
                    if asked.get("end") and (asked["end"] == "now" or idle_s is not None):
                        line.sendall((json.dumps({"exit": 0, "pid": os.getpid()}) + "\n").encode())
                        break
                    door_env = asked["env"] if "door" in asked else None
                    refused = _refused(asked, mine)
                    if refused:
                        line.sendall((json.dumps(refused) + "\n").encode())
                        continue
                    if asked.get("is"):
                        line.sendall((json.dumps({"exit": 0}) + "\n").encode())
                        continue
                    began = time.perf_counter()
                    _reached[:] = [("", began)]
                    os.chdir(asked["cwd"])
                    wav.quiet.clear()
                    out, err = _Wire(line, "out"), _Wire(line, "err")
                    workers.asker, workers.last_word = door_env, None
                    try:
                        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                            answer = _run(command, asked["argv"])
                    except workers.NotHere as no:
                        line.sendall((json.dumps({"yours": f"{no}"}) + "\n").encode())
                        continue
                    finally:
                        workers.asker = None
                    if workers.last_word is not None:
                        ends = threading.Thread(target=_end_with, args=(line.dup(), workers.last_word, answer))
                        ends.start()
                    else:
                        line.sendall((json.dumps({"exit": answer}) + "\n").encode())
                    if not answer and asked["argv"][:1] == ["render"]:
                        said_last = json.dumps({"cwd": asked["cwd"], "argv": asked["argv"]})
                        later(partial(_last().write_text, said_last))
                    _by_and_by()  # only now: the render has written all of its own
                    say(f"{time.perf_counter() - began:.2f} s  {' '.join(asked['argv'])}")
                except OSError:
                    continue  # who asked has gone
                finally:
                    _by_and_by()
                    since = time.monotonic()
                    os.chdir(home)
    except KeyboardInterrupt:
        say("closing the plug-ins")
    finally:
        prover.make_way()
        workers.hired = None
        wav.ending.set()
        after.shutdown()
        _after = _later = _house = None
        wav.later = None
        wav.finish()
        runs.write_behind(False)
        door.close()
        with contextlib.suppress(OSError):
            os.unlink(address)
        house.close()


def _end_with(line: socket.socket, last_word: Callable[[], str], answer: int) -> None:
    """The end of a command that somebody still waits for, while the next one may begin."""
    with line, contextlib.suppress(OSError):  # who asked has gone
        try:
            line.sendall((json.dumps({"out": last_word()}) + "\n").encode())
        finally:
            line.sendall((json.dumps({"exit": answer}) + "\n").encode())


def _load() -> None:
    """What only an edit needs of this process, loaded before there is one: a second or two on a Mac that has not used
    it for a while."""
    for name in ("scipy.signal", "soundfile", "zpkt.audio.audiolog", "zpkt.audio.brief", "zpkt.daw.say"):
        with contextlib.suppress(ImportError):
            importlib.import_module(name)


def _last() -> Path:
    """Where the last render that was asked for is written down."""
    return runs.home() / "kept-last.json"


def _again(command: Callable[[list[str]], None]) -> None:
    """Render again what was rendered last, for nobody. It comes from the cache, and proving it opens every plug-in of
    the song and lets it hear the song (`House.warm`): so the day's first edit is as quick as the next one."""
    try:
        asked = json.loads(_last().read_text())
        argv = [word for word in asked["argv"] if word != "--play"]
    except (OSError, ValueError, KeyError):
        return
    with contextlib.suppress(OSError, KeyError):  # a folder that is gone: a render of a project needs none
        os.chdir(asked["cwd"])
    say(f"warming up with the last render: {' '.join(argv)}")
    with open(os.devnull, "w") as nowhere, contextlib.redirect_stdout(nowhere), contextlib.redirect_stderr(nowhere):
        failed = _run(command, argv)
    if failed:
        say("warm: with nothing, since the last render cannot be made again")


def _run(command: Callable[[list[str]], None], argv: list[str]) -> int:
    try:
        command(argv)
    except workers.NotHere:
        raise
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
            return 1
        return int(exc.code or 0)
    except Exception:
        traceback.print_exc()
        return 1
    return 0


def _call(asked: dict[str, Any], address: str) -> dict[str, Any] | None:
    """Ask who keeps the plug-ins, print what is printed there, and answer its last word (None: nobody is there)."""
    line = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with line:
        try:
            line.connect(address)
            line.sendall((json.dumps(asked) + "\n").encode())
        except OSError:
            return None
        with line.makefile() as said:
            for row in said:
                word = dict(json.loads(row))
                if "out" in word:
                    print(word["out"], end="", flush=True)
                elif "err" in word:
                    print(word["err"], end="", file=sys.stderr, flush=True)
                else:
                    return word
    return {"lost": True}


def ask(argv: Sequence[str]) -> int | None:
    """Have the command run where the plug-ins are kept. Answers its exit code, or None: run it here."""
    if workers.hired is not None:
        return None  # this is that process
    word = _call({"code": code(), "cwd": os.getcwd(), "argv": list(argv)}, _address())
    if word is None:
        return None
    if "other" in word:
        print("zpkt daw keep runs other code than this: start it again. Rendering without it.", file=sys.stderr)
        return None
    if "exit" in word:
        return int(word["exit"])
    print("zpkt daw keep ended in the middle of the render", file=sys.stderr)
    return 1


def end() -> bool:
    """End the one that runs, also where somebody has it in a terminal, and wait until it is gone. Answers whether there
    was one."""
    found = _call({"end": "now"}, _address())
    until = time.monotonic() + END_S
    while found and "pid" in found and time.monotonic() < until:
        with contextlib.suppress(OSError):
            os.waitpid(found["pid"], os.WNOHANG)  # this process may have started it
        try:
            os.kill(found["pid"], 0)
        except OSError:
            break
        time.sleep(0.02)
    return found is not None


def start() -> None:
    """Have a process that keeps the plug-ins, unless one runs this code already or `ZPKT_DAW_KEEP` is off. One that was
    started here and runs other code ends. It is nobody's child, and it says what it does in `keep.log`."""
    if workers.hired is not None or os.environ.get("ZPKT_DAW_KEEP", "").lower() in ("off", "0", "no", "false"):
        return
    asks = {"code": code(), "argv": ["?"], "is": True}
    if (_call(asks, _address()) or {}).get("exit") == 0:
        return  # as nearly always: before anything is written
    home = runs.home()
    home.mkdir(parents=True, exist_ok=True)
    with open(home / "keep.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # of two renders at once, one starts it
        found = _call(asks, _address())
        if found is not None and "other" not in found:
            return
        if found is not None:
            if "exit" not in (_call({"end": "for a newer one"}, _address()) or {}):
                return  # in somebody's terminal, or older than this: `ask` says so
            until = time.monotonic() + 10
            while Path(_address()).exists() and time.monotonic() < until:
                time.sleep(0.05)
        with open(home / "keep.log", "w") as log:
            made = subprocess.Popen(
                [sys.executable, "-m", "zpkt.cli", "daw", "keep", "--idle", str(IDLE_S / 60)], cwd=home,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
            )  # fmt: skip
        until = time.monotonic() + 20
        while made.poll() is None and time.monotonic() < until:
            if _call(asks, _address()) is not None:
                minutes = f"{IDLE_S / 60:.0f} minutes"
                print(f"the plug-ins stay open now, until nothing was rendered for {minutes}", file=sys.stderr)
                return
            time.sleep(0.05)
