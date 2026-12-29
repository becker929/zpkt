"""How long an edit takes to hear: the same edits of a song, one after the other, each rendered and timed.

    .venv/bin/python scripts/time_edits.py song_HW003_drums kick --late "Kick bus" -- --substitutes
    .venv/bin/python scripts/time_edits.py song_HW003_drums kick --late "Kick bus" --kept -- --substitutes

TRACK is a track with clips early in the song's routing, `--late` one near its end. What follows `--` goes to `zpkt daw
render` as it is. `--kept` runs `zpkt daw keep` meanwhile. `--knob "kick/SSL Native FlexVerb.param0"` turns that one
too. The edits are variants, so the project stays as it is; its `renders` folder gets eight files, or ten. Run it
from the checkout to be timed (the script itself can lie in another one).

With `--kept` each edit is given the time to be proved (zpkt.daw.keep) before the next one. The keeper says how far off
the quick render was, and which plug-in was at fault. Two times are taken of each edit: until the edited place can be
heard (zpkt.daw.first), with how far that sound is from the song's own there, and until the song is done.

`--times-only` proves nothing, and takes a third of the time. The next edit comes half a second after the last one
(`--pause`). By then the plug-ins have mostly heard what was joined, and the proof has not begun (it waits for
`keep.PAUSE_S`). What they still have to hear is in the next edit's time, as for somebody who edits that quickly.

`--steps 3` ends after three edits, and `--only "first edit" --only knob` makes only the ones that are named so. Then
nothing is rendered from nothing. What each edit took is said as soon as it is over, with the least memory that was
unused meanwhile: a run that is stopped has said something too.

`--check` also plays each plug-in in one piece at the end, against what it holds (`zpkt daw keep --check`). That is for
one that was never checked, or where the way sound is joined has changed.

Other work on the computer slows an edit down. So a yardstick is taken before each step (scripts/yardstick.py), and the
table has what the song would have taken on a free computer: a rough span.

With `--kept` the song is rendered as it is first, so that its plug-ins are open. The first edit moves the track's
clip by a hair and copies it to the middle of the song. So no edit after it can be in the cache. The cuts are made
where notes play. At the end the song is rendered once from nothing and compared, but not with `--times-only`."""

from __future__ import annotations

import argparse
import os
import queue
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable

import numpy as np
import soundfile as sf
from yardstick import BUSY, Taken, Yard

from zpkt.daw import edits, keep, render, runs

try:
    from zpkt.daw import memory
except ImportError:  # a checkout from before it was looked at
    memory = None  # type: ignore[assignment]

os.environ["ZPKT_EDIT_MODEL_SHADOW"] = "false"  # the daw alone is timed
ZPKT = [os.environ.get("ZPKT_PROGRAM") or ".venv/bin/zpkt", "daw"]


def hits(song: str, track: str, made: list[str]) -> list[float]:
    """The beats at which the track plays something once these edits are made: its notes, or each beat of its audio."""
    project = edits.apply(runs.find(song), made)
    clips = project.track(track)["clips"]
    beats = {n[1] for n in render.expand_notes(clips, 0.0, project.end_beat())}
    for c in clips:
        beats |= set(np.arange(c["start"], c["end"]).tolist()) if c["kind"] == "audio" else set()
    return sorted(beats)


def apart(right: np.ndarray, other: np.ndarray) -> str:
    """How far a sound is from what it should be, against its level."""
    return f"{10 * np.log10(np.mean((right - other) ** 2) / max(float(np.mean(right**2)), 1e-20) + 1e-30):.1f} dB"


class Keeper:
    """`zpkt daw keep` while this script runs. What it prints is printed here."""

    def __init__(self) -> None:
        self._process = subprocess.Popen([*ZPKT, "keep"], stdout=subprocess.PIPE, text=True, start_new_session=True)
        self._said: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()
        try:
            self.wait("keeping plug-ins open")
            if keep._last().exists():  # it opens the plug-ins of the last render first
                self.wait("warm:", "the quick render could not")
        except BaseException:
            self.close()
            raise

    def _listen(self) -> None:
        for line in self._process.stdout or []:
            print(line, end="", flush=True)
            self._said.put(line)

    def wait(self, *starts: str) -> None:
        """Until it prints a line that starts with one of these."""
        line = "nothing"
        while not line.startswith(starts):
            try:
                line = self._said.get(timeout=180)
            except queue.Empty:
                sys.exit(f"zpkt daw keep did not say {' or '.join(starts)}. The last it said: {line}")

    def uses(self) -> str:
        """Its processes and their memory. What copies of a plug-in share is counted in each, so this is too much."""
        ran = subprocess.run(["ps", "-A", "-o", "pgid=,rss="], capture_output=True, text=True, check=False)
        rows = [[int(word) for word in line.split()] for line in ran.stdout.splitlines()]
        sizes = [size for group, size in rows if group == self._process.pid]
        free = f"; {memory.unused() / 2**30:.1f} GB of the computer's are unused" if memory else ""
        return f"the keeper has {len(sizes)} processes, {sum(sizes) / 2**20:.1f} GB at most{free}"

    def close(self) -> None:
        self._process.send_signal(signal.SIGTERM)
        self._process.wait()


class Lowest:
    """The least memory that nobody used, and the most that was swapped out, since this was made."""

    def __init__(self) -> None:
        self._free, self._swap, self._end = float("inf"), 0.0, threading.Event()
        threading.Thread(target=self._look, daemon=True).start()

    def _look(self) -> None:
        while not self._end.is_set():
            self._free = min(self._free, memory.unused() if memory else self._free)
            said = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, check=False).stdout
            used = re.search(r"used = ([\d.]+)M", said)
            self._swap = max(self._swap, float(used[1]) if used else 0.0)
            self._end.wait(0.25)

    def told(self) -> str:
        self._end.set()
        return f"{self._free / 2**30:.1f} GB unused at least, {self._swap / 1024:.1f} GB swapped at most"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("song")
    p.add_argument("track")
    p.add_argument("--late", required=True)
    p.add_argument("--kept", action="store_true")
    p.add_argument("--times-only", action="store_true", help="wait for no proof, and compare nothing")
    p.add_argument("--pause", type=float, default=0.5, help="seconds before the next edit, with --times-only")
    p.add_argument("--steps", type=int, help="only so many edits, from the first on")
    p.add_argument("--only", action="append", metavar="WORDS", help="only edits with these words in their name")
    p.add_argument("--check", action="store_true", help="also play each plug-in in one piece, with --kept")
    p.add_argument("--knob", help="a plug-in's parameter to turn as well: <track>/<device>.param<N> (host.PARAMS)")
    p.add_argument("--with", dest="first", default="", help="edits that every render has, split by ;")
    p.add_argument("flags", nargs="*")
    args = p.parse_args()
    track, made = args.track, [line.strip() for line in args.first.split(";") if line.strip()]
    base, took = len(made), list[tuple[str, float | None, str, float, str]]()

    def hear(what: str, *lines: str, fresh: bool = False) -> str:
        made.extend(lines)
        more = ["--fresh"] if fresh else []
        sticks.append(yard.take())
        print(sticks[-1].told(), flush=True)
        low = Lowest()
        began = time.perf_counter()
        asked = [*ZPKT, "render", args.song, *args.flags, *more, "--variant", "; ".join(made)]
        ran = subprocess.Popen(asked, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        said, sooner, at = "", None, list[float]()
        for line in ran.stdout or []:
            at.append(time.perf_counter() - began)
            if " first, beats" in line or line.startswith("first, beats"):
                sooner = sooner or time.perf_counter() - began
            said += line
        ran.wait()
        seconds = time.perf_counter() - began
        rows = [line.replace("; ".join(made[:base]) or "\0", "...")[:900] for line in said.splitlines()]
        shown = "\n".join(f"{second:6.2f} s  {line}" for second, line in zip(at, rows, strict=True))
        print(f"== {what}: {seconds:.2f} s\n{shown}", flush=True)
        if ran.returncode:
            sys.exit(f"{what}: it failed, so there is nothing to time")
        file, there, song = str(re.findall(r": (/.*\.wav)", said)[-1]), "", ""
        if args.times_only:
            time.sleep(args.pause)
        elif keeper and not fresh:
            shutil.copy(file, quick)
            keeper.wait("warm:", "the quick render could not")
            song = apart(sf.read(file)[0], sf.read(quick)[0]) + (", joined" if "goes on as before" in said else "")
        place = re.search(r"first, beats ([\d.]+) to .*?: (/.*?\.wav)", said)
        if place and not args.times_only:
            heard, rate = sf.read(place[2])
            at, whole = round(float(place[1]) * 60 / project.tempo * rate), sf.read(file)[0]
            there = f"{apart(whole[at : at + len(heard) - rate // 50], heard[: len(heard) - rate // 50])}"
        took.append((what, sooner, there, seconds, song))
        far = "; ".join(x for x in (there and f"place {there}", song) if x)
        heard_at = f"the place after {sooner:.2f} s, " if sooner else ""
        print(f"-> {what}: {heard_at}the song after {seconds:.2f} s; {far or 'not proved'}; {low.told()}", flush=True)
        return file

    def cut(begin: float, beats: int) -> list[str]:
        played = hits(args.song, track, made)[2:]
        at = next((h for h in played if h >= begin), played[-1]) - 0.05
        return [f"{track}: cut {at:.3f} {at + beats:.3f}"]

    project = runs.find(args.song)
    clip = min(project.track(track)["clips"], key=lambda c: c["start"])
    start, end, middle = clip["start"], clip["end"], round(project.end_beat() / 8) * 4
    hair, level = random.randint(1, 4000) / 65536, random.uniform(1, 3)
    moved = [
        f"{track}: move {start:g} {end:g} to {start + hair:.6f}",
        f"{track}: copy {start + hair:.6f} {end:g} to {middle + hair:.6f}",
    ]
    dip = f"{middle}:-{level:.3f}dB {middle}:-9dB {middle + 4}:-9dB {middle + 4}:-{level:.3f}dB"
    steps: list[tuple[str, Callable[[], list[str]]]] = [
        ("first edit", lambda: moved),
        ("cut a beat, early", lambda: cut(start, 1)),
        ("cut a bar, middle", lambda: cut(middle, 4)),
        ("cut a beat, middle", lambda: cut(middle, 1)),
        ("fader, early in the routing", lambda: [f"{track}.volume=-{level:.3f}dB"]),
        ("fader, one bar in the middle", lambda: [f"{track}.volume@ 0:-{level:.3f}dB {dip}"]),
    ]
    if args.knob:
        low, high = random.uniform(0.3, 0.4), random.uniform(0.5, 0.6)
        bar = f"{middle}:{low:.4f} {middle}:{high:.4f} {middle + 4}:{high:.4f} {middle + 4}:{low:.4f}"
        steps += [
            ("knob, all song", lambda: [f"{args.knob}@ 0:{low:.4f}"]),
            ("knob, one bar in the middle", lambda: [f"{args.knob}@ 0:{low:.4f} {bar}"]),
        ]
    steps.append(("fader, late in the routing", lambda: [f"{args.late}.volume=-{random.uniform(1, 3):.3f}dB"]))
    if args.only:
        steps = [step for step in steps if any(words in step[0] for words in args.only)]
    yard, sticks = Yard(runs.home() / "yardstick.json"), list[Taken]()
    keeper = Keeper() if args.kept else None
    quick = f"{tempfile.mkdtemp()}/quick.wav"  # the last quick render as it was answered: proving it replaces it
    try:
        if keeper:  # as somebody has it who has rendered the song before
            as_is = ["--variant", "; ".join(made)] if made else []
            subprocess.run([*ZPKT, "render", args.song, *args.flags, *as_is], check=True, stdout=subprocess.DEVNULL)
            keeper.wait("warm:", "the quick render could not")
            print(keeper.uses(), flush=True)
        for what, lines in steps[: args.steps]:
            last = hear(what, *lines())
        if keeper:
            print(keeper.uses(), flush=True)
        if keeper and args.check:  # which plug-in's joins are the least exact
            print("== what each plug-in holds, against itself in one piece", flush=True)
            subprocess.run([*ZPKT, "keep", "--check"], check=True)
        whole = "" if args.times_only or args.steps or args.only else hear("the last one from nothing", fresh=True)
        sticks.append(yard.take())
    finally:
        yard.close()
        if keeper:
            keeper.close()

    far = "not proved: only times" if args.times_only else "how far each was from the song once it was proved"
    if any(stick.gpu is not None and stick.gpu >= BUSY for stick in sticks):
        print("the graphics processor was busy: these are loaded times, and the last columns do not know of that")
    print(f"\n the song   the place   both on a free computer, about   {far}")
    for k, (what, sooner, there, seconds, song) in enumerate(took):
        ahead = f"{sooner:9.2f} s" if sooner else " " * 11
        spans = [yard.free(s, sticks[k : k + 2], w) for s, w in ((seconds, "song"), (sooner, "place")) if s]
        free = "; ".join(f"{low:.1f} to {high:.1f}" for low, high in spans)
        far = "; ".join(x for x in (there and f"place {there}", song) if x)
        print(f"{seconds:7.2f} s {ahead}   {free:>26} s   {what}: {far}")
    if not whole:
        proved = "not proved" if args.times_only else "proved"
        print(f"the sound was {proved}, and not compared with a render from nothing")
        return
    right = sf.read(whole)[0]
    print(f"the last edit's file and a render from nothing are {apart(right, sf.read(last)[0])} apart")
    if args.kept:
        print(f"before it was proved: {apart(right, sf.read(quick)[0])}")


if __name__ == "__main__":
    main()
