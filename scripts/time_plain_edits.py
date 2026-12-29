"""From Enter to the sound: how long an edit in plain words takes until its place can be heard, and until the song is done.

    .venv/bin/python scripts/time_plain_edits.py song_HW003_drums "lower the kick by {} dB" "kick down {} dB in bars 33 to 36"

Each sentence is given to `zpkt daw say` as somebody would type it, with a number for {} that no render had before, so
nothing of it comes from the cache. `zpkt daw keep` runs meanwhile. The sentences are done `--turns` times over. Three
times are taken of each: until the edit is understood, until its place is there to be heard, and until the song is.
Nothing is kept in the project; its `renders` folder gets a file per sentence. Where scripts/yardstick.py is there, it
says how busy the computer was, and what the times would be on a free one.
"""

from __future__ import annotations

import argparse
import os
import queue
import random
import signal
import subprocess
import threading
import time

from zpkt.daw import runs

os.environ["ZPKT_EDIT_MODEL_SHADOW"] = "false"  # the daw alone is timed
ZPKT = [".venv/bin/zpkt", "daw"]


class Keeper:
    """`zpkt daw keep` while this script runs. What it prints is printed here."""

    def __init__(self) -> None:
        self._ran = subprocess.Popen([*ZPKT, "keep"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self._said: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._listen, daemon=True).start()

    def _listen(self) -> None:
        for line in self._ran.stdout or []:
            print(f"  keep: {line[:200].rstrip()}", flush=True)
            self._said.put(line)

    def settle(self, seconds: float) -> None:
        """Until it has proved the last render, or this long."""
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            try:
                if self._said.get(timeout=left).startswith(("warm", "the quick render could not")):
                    return
            except queue.Empty:
                break
        print(f"  not settled after {seconds:g} s; going on", flush=True)

    def close(self) -> None:
        self._ran.send_signal(signal.SIGTERM)
        self._ran.wait()


def said(song: str, sentence: str, flags: list[str]) -> tuple[list[float | None], int]:
    """One sentence, and the seconds until it was understood, could be heard and was done."""
    began, at = time.perf_counter(), dict[str, float]()
    ran = subprocess.Popen(
        [*ZPKT, "say", song, sentence, *flags], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
    )
    print(f"== {sentence}", flush=True)
    for line in ran.stdout or []:
        now = time.perf_counter() - began
        if line.startswith("understood in"):
            at.setdefault("understood", now)
        elif line.startswith("first, beats"):
            at.setdefault("heard", now)
        print(f"  {now:6.2f} s  {line[:220].rstrip()}", flush=True)
    code = ran.wait()
    if not code:
        at["done"] = time.perf_counter() - began
    return [at.get(what) for what in ("understood", "heard", "done")], code


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("song")
    p.add_argument("sentence", nargs="+", help="{} is a number of dB that is new each time")
    p.add_argument("--turns", type=int, default=2)
    p.add_argument(
        "--settle", type=float, default=180, help="seconds to wait at most for the plug-ins between two edits"
    )
    p.add_argument("--device", default="", help="as for zpkt daw say")
    args = p.parse_args()
    try:
        from yardstick import Yard
    except ImportError:
        yard = None
    else:
        yard = Yard(runs.home() / "yardstick.json")
    flags, rows = ["--device", args.device] if args.device else [], []
    keeper = Keeper()
    try:
        keeper.settle(args.settle)
        said(args.song, args.sentence[0].format(f"{random.uniform(1, 2):.2f}"), flags)  # opens the plug-ins
        keeper.settle(args.settle)
        for _turn in range(args.turns):
            for sentence in args.sentence:
                stick = yard.take() if yard else None
                asked = sentence.format(f"{random.uniform(2, 4):.2f}")
                times, code = said(args.song, asked, flags)
                rows.append((asked, times, stick))
                if not code:
                    keeper.settle(args.settle)
    finally:
        keeper.close()

    def shown(seconds: float | None) -> str:
        return f"{seconds:9.2f} s" if seconds is not None else f"{'-':>11}"

    print(f"\n{'understood':>11}{'heard':>11}{'song done':>11}")
    for asked, times, stick in rows:
        free = ""
        if yard and stick and times[1] is not None:
            low, high = yard.free(times[1], [stick])
            free = f"   heard on a free computer: {low:.2f} to {high:.2f} s ({stick.told()})"
        print("".join(map(shown, times)) + f"  {asked}{free}")
    if yard:
        yard.close()


if __name__ == "__main__":
    main()
