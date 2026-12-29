"""After how long does a plug-in that starts in the middle of a song sound as if it had played all of it?

    .venv/bin/python scripts/how_soon_alike.py song_HW003_drums "kick group" --after "kick.volume=-2dB" --substitutes

`zpkt daw keep` plays a changed song in stretches, side by side (zpkt.daw.kept). A stretch is of use only once it sounds
like the one before it that has heard the whole song. So this says how much two of them have to overlap. Each plug-in of
the track is played on what the edit sends into it, from a few places of the song on, in one of two ways:

mark     it has heard the song as it was before the edit until there, as a mark has
opened   it is as it was opened, and starts in a pause of the music where there is one

Each number is the seconds after which it stays within that many dB of a render in one piece. "-" is not within
`--long` seconds. `--before` are edits that both songs have."""

from __future__ import annotations

import argparse
import os
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np
from plugin_takes import Took, quietly, sent

from zpkt.daw import edits, first, host, kept, runs, substitute

NEAR = (-100, -140, -200)  # dB


def _moves(before: Took, after: Took, beat: float) -> list[dict[str, Any]]:
    """The plug-in's envelopes as they were before the edit until this beat, and as they are after it from there."""
    held = {(m.get("param"), m["path"]): m for m in before["device"].get("moves") or ()}
    out = []
    for move in after["device"].get("moves") or ():
        now = move["events"]
        was = held.get((move.get("param"), move["path"]), move)["events"]
        at = [[beat, first._value(was, beat, False)], [beat, first._value(now, beat, True)]]
        out.append({**move, "events": [*(e for e in was if e[0] < beat), *at, *(e for e in now if e[0] > beat)]})
    return out


def _run(took: Took, fed: np.ndarray, moves: Any, start_beat: float) -> np.ndarray:
    fx = host.load_device({**took["device"], "moves": moves}, Path(took["blobs"]), took["rate"])
    host.settle([fx])
    fx.lag = took["lag"]
    return fx.run(fed, frames=fed.shape[1], tempo=took["asked"]["tempo"], start_beat=start_beat)


def whole(took: Took, to: str) -> float:
    """The song in one piece, into a file. Answers how many times faster than the song that was."""
    fed, began = np.load(took["input"]), time.perf_counter()
    np.save(to, _run(took, fed, took["device"].get("moves") or (), took["asked"]["start_beat"]))
    return float(fed.shape[1] / took["rate"] / (time.perf_counter() - began))


def soon(before: Took, after: Took, right: str, at: int, how: str, long_s: float) -> list[float | None]:
    """For each of `NEAR`: the seconds after which it is that near for good."""
    rate, begin = after["rate"], after["asked"]["start_beat"]
    beat = begin + at / rate * after["asked"]["tempo"] / 60.0
    song, was = np.load(after["input"], mmap_mode="r"), np.load(before["input"], mmap_mode="r")
    end = min(song.shape[1], at + int(long_s * rate))
    if how == "mark":
        fed = np.concatenate([was[:, :at], song[:, at:end]], axis=1)
        made = _run(after, fed, _moves(before, after, beat), begin)[:, at:]
    else:
        made = _run(after, np.array(song[:, at:end]), after["device"].get("moves") or (), beat)
    true, step = np.load(right, mmap_mode="r")[:, at:end], int(kept.SEAM_S * rate)
    far = [kept.apart_db(true[:, a : a + step], made[:, a : a + step]) for a in range(0, end - at - step + 1, step)]
    out: list[float | None] = []
    for near in NEAR:
        bad = [k for k, apart in enumerate(far) if apart is not None and apart > near]
        last = bad[-1] + 1 if bad else 0
        out.append(None if last == len(far) else last * kept.SEAM_S)
    return out


def places(fed: np.ndarray, rate: int, count: int) -> tuple[list[int], list[int]]:
    """Frames spread over what the plug-in hears, and for each the nearest one in a pause."""
    step = int(kept.SEAM_S * rate)
    loud = np.abs(fed[:, : fed.shape[1] // step * step]).reshape(2, -1, step).max(axis=(0, 2)) >= kept.HEARD
    heard, quiet = np.flatnonzero(loud), np.flatnonzero(~loud)
    if not len(heard):
        return [], []
    spread = [int(a) for a in np.linspace(heard[0], heard[-1], count + 2)[1:-1]]
    pauses = [int(quiet[np.argmin(np.abs(quiet - a))]) if len(quiet) else a for a in spread]
    blocks = [[a * step // host.BLOCK * host.BLOCK for a in row] for row in (spread, pauses)]
    return blocks[0], sorted({a for a in blocks[1] if a})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("song")
    parser.add_argument("tracks", nargs="+", metavar="track")
    parser.add_argument("--before", action="append", default=[], metavar="LINE")
    parser.add_argument("--after", action="append", default=[], metavar="LINE", help="the edit", required=True)
    parser.add_argument("--places", type=int, default=6)
    parser.add_argument("--long", type=float, default=60.0)
    parser.add_argument(
        "--slower-than", type=float, default=200.0, help="leave out plug-ins that play faster than that"
    )
    parser.add_argument("--substitutes", action="store_true")
    args = parser.parse_args()
    song = runs.find(args.song)
    if args.substitutes:
        song = substitute.applied(song)
    folder = Path(tempfile.mkdtemp(prefix="zpkt-soon-"))
    before = sent(edits.apply(song, args.before), args.tracks, folder)
    after = sent(edits.apply(song, [*args.before, *args.after]), args.tracks, folder)
    size = max(2, (os.cpu_count() or 4) - 4)
    with ProcessPoolExecutor(size, get_context("spawn"), initializer=quietly, max_tasks_per_child=1) as pool:
        for k, (was, now) in enumerate(zip(before, after, strict=True)):
            name = f"{now['track']}: {now['device']['name']} ({now['device']['kind']})"
            if now["input"] is None:
                continue
            fed, old = np.load(now["input"]), np.load(was["input"])
            if np.array_equal(fed, old) and now["device"].get("moves") == was["device"].get("moves"):
                continue
            pace = pool.submit(whole, now, right := str(folder / f"right-{k}.npy")).result()
            if pace > args.slower_than:
                continue
            print(f"\n{name}: {pace:.0f} times real time", flush=True)
            for how, at in zip(("mark", "opened"), places(fed, now["rate"], args.places), strict=True):
                rows = [pool.submit(soon, was, now, right, a, how, args.long) for a in at]
                each = list(zip(*(row.result() for row in rows), strict=True))
                said = " ".join(f"{a / now['rate']:6.1f}" for a in at)
                print(f"  {how:6} from {said} s", flush=True)
                for near, found in zip(NEAR, each, strict=False):
                    said = " ".join(f"{'-' if s is None else format(s, '.1f'):>6}" for s in found)
                    print(f"  {near:5} dB {said} s", flush=True)


if __name__ == "__main__":
    main()
