"""Does a plug-in make the same sound however it is played? Each plug-in of a track, on what the song sends into it.

    .venv/bin/python scripts/plugin_takes.py song_HW003_drums kick "kick group" --edit "kick: cut 7.95 8.95" --substitutes

`zpkt daw keep` plays a plug-in in ways that a plain render does not (zpkt.daw.kept). Each line here is one of these
ways, against a new process that plays the song in one piece: how far it is off, and where most.

new      another new process: what the plug-in does by chance alone
again    opened a second time in a process that has played it before
copy     a copy (a fork) of the plug-in as it was opened
kept     as `zpkt daw keep` does it: the song, then the song with the edit
heard    the same, with the edited place listened to in between
waited   the same, and the copy that waits where the edit begins has waited for 3 s
nudged   the input changed in its last bit: how much the plug-in makes of nothing
"""

from __future__ import annotations

import argparse
import atexit
import os
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import edits, host, kept, render, runs, substitute
from zpkt.daw.model import Project

Took = dict[str, Any]  # a plug-in, and what one render sent into it


def sent(project: Project, tracks: list[str], folder: Path) -> list[Took]:
    """Every plug-in of these tracks, in order, with what the song sends into it. New plug-ins play all of it."""
    made = render.Render(project, whole=True)
    made.run()
    found: list[Took] = []
    load = host.load_device

    def loaded(device: Any, blobs: Path, rate: int, *more: Any) -> host.Hosted:
        fx = load(device, blobs, rate, *more)
        play = fx.run
        if device["kind"] in ("vst2", "vst3"):

            def run(audio: np.ndarray | None, **asked: Any) -> np.ndarray:
                file = folder / f"{time.monotonic_ns()}.npy"
                if audio is not None:
                    np.save(file, audio)
                found.append({
                    "device": device, "blobs": blobs, "rate": rate, "input": file if audio is not None else None,
                    "asked": asked, "lag": fx.lag,
                })  # fmt: skip
                return play(audio, **asked)

            fx.run = run  # type: ignore[method-assign]
        return fx

    host.load_device = loaded
    try:
        for job in made.jobs.values():
            if job["kind"] == "ours" and job["track_name"] in tracks:
                began = len(found)
                host.run_chain({**made.asks(job), "before": None, "output": str(folder / "out.npy")})
                for took in found[began:]:
                    took["track"] = job["track_name"]
    finally:
        host.load_device = load
    return found


def _fed(took: Took) -> np.ndarray | None:
    return np.load(took["input"]) if took["input"] else None


def _plain(took: Took, how: str = "") -> np.ndarray:
    """The plug-in in this process, which is a new one."""

    def opened() -> host.Hosted:
        fx = host.load_device(took["device"], took["blobs"], took["rate"])
        host.settle([fx])
        fx.lag = took["lag"]
        return fx

    fed, fx = _fed(took), opened()
    if how == "again":
        fx.run(fed, **took["asked"])
        fx.close()
        fx = opened()
    if how == "nudged" and fed is not None:
        bits = np.random.default_rng(1).uniform(-kept.HEARD_AS_ONE, kept.HEARD_AS_ONE, fed.shape)
        fed = np.asarray(np.where(fed == 0, 0, fed + bits), dtype=np.float32)
    if how != "copy":
        return fx.run(fed, **took["asked"])
    file = Path(tempfile.mkdtemp()) / "copy.npy"
    pid = os.fork()
    if not pid:
        try:
            np.save(file, fx.run(fed, **took["asked"]))
        finally:
            os._exit(0)
    os.waitpid(pid, 0)
    return np.asarray(np.load(file))


def _kept(took: Took, before: Took, how: str) -> np.ndarray:
    """A kept plug-in, which has played the song as it was before the edit."""
    fx = kept.KeptPlugin(took["device"], took["blobs"], took["rate"], max(1, (os.cpu_count() or 4) - 2))
    try:
        fed, was = _fed(took), _fed(before)
        fx.wait()
        fx.lag = before["lag"]
        fx.run(was, **before["asked"])
        if how != "kept" and fed is not None and was is not None:
            differs = np.flatnonzero(np.abs(fed - was).max(axis=0) > kept.HEARD_AS_ONE)
            if len(differs):
                asked = {k: v for k, v in took["asked"].items() if k in ("tempo", "start_beat")}
                first = max(0, int(differs[0]) - took["rate"]) // host.BLOCK * host.BLOCK
                more = {"begin": first, "heed": first, "frames": fed.shape[1], "late": 0}
                heard = kept.Listening(fx, took["device"].get("moves") or (), took["lag"], (), start_beat=asked["start_beat"], **more)  # fmt: skip
                piece = fed[:, first : first + 5 * took["rate"]]
                heard.run(piece, frames=piece.shape[1], **asked)
                fx.hush()
        if how == "waited":
            time.sleep(3)
        return fx.run(fed, **took["asked"])
    finally:
        fx.close()


WAYS: dict[str, Callable[..., np.ndarray]] = {
    "new": _plain, "again": _plain, "copy": _plain, "kept": _kept, "heard": _kept, "waited": _kept, "nudged": _plain,
}  # fmt: skip


def one(took: Took, before: Took, how: str) -> np.ndarray | str:
    """The plug-in's sound, played this way in a process of its own, or what went wrong."""
    try:
        return _kept(took, before, how) if WAYS[how] is _kept else _plain(took, how)
    except (host.HostError, OSError) as exc:
        return f"{type(exc).__name__}: {exc}"


def quietly() -> None:
    """Some plug-ins crash while a process that held them is taken down: it ends without that."""
    atexit.register(os._exit, 0)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("song")
    parser.add_argument("tracks", nargs="+", metavar="track")
    parser.add_argument(
        "--edit", required=True, metavar="LINE", help="an edit, as `zpkt daw render --variant` takes it"
    )
    parser.add_argument("--substitutes", action="store_true")
    args = parser.parse_args()
    song = runs.find(args.song)
    if args.substitutes:
        song = substitute.applied(song)
    folder = Path(tempfile.mkdtemp(prefix="zpkt-takes-"))
    befores, tooks = sent(song, args.tracks, folder), sent(edits.apply(song, [args.edit]), args.tracks, folder)
    # One new process for each: a process that has played a plug-in may play the next one differently.
    with ProcessPoolExecutor(
        max(2, (os.cpu_count() or 4) // 3), get_context("spawn"), initializer=quietly, max_tasks_per_child=1
    ) as pool:
        waiting = [
            (took, pool.submit(one, took, before, "new"), {how: pool.submit(one, took, before, how) for how in WAYS})
            for before, took in zip(befores, tooks, strict=True)
        ]
        for took, first, others in waiting:
            right = first.result()
            print(f"\n{took['track']}: {took['device']['name']} ({took['device']['kind']})", flush=True)
            for how, other in others.items():
                got = other.result()
                if isinstance(right, str) or isinstance(got, str):
                    print(f"  {how:7} {right if isinstance(right, str) else got}", flush=True)
                    continue
                found = kept.compared(right, got, took["rate"])
                print(
                    f"  {how:7} {found['apart_db']} dB, most at {found['worst_s']} s: {found['worst_db']} dB",
                    flush=True,
                )


if __name__ == "__main__":
    main()
