"""Worker processes that open a stage's plug-ins before the stage's input is there.

    crew = workers.Crew(10)
    crew.expect(fp, devices, blobs, rate)      # a process starts and opens the devices; the call returns at once
    future = crew.run(fp, job)                 # when the input is there: the chain runs in that process

A stage of a chain can only run when the stage before it is done, but opening its plug-ins needs nothing from
that stage, and opening is a large part of a render (half a second and more a plug-in). So a render names every
plug-in chain it will run when it starts, and each gets a process of its own that opens its devices and then
waits for word. No more than `size` processes are alive at a time; the chains named first go first.
"""

from __future__ import annotations

import contextlib
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from multiprocessing import get_context
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from zpkt.daw.jobs import Job
from zpkt.daw.model import Device

hired: Callable[[int], Any] | None = None  # who renders the chains of a quick render in this process (zpkt.daw.keep)
asker: Mapping[str, str] | None = None  # the environment of the quick door whose command runs here (zpkt.daw.keep)
last_word: Callable[[], str] | None = None  # what that command still has to print, once this has been waited for


class NotHere(Exception):
    """The quick door has to have this command run in a process of its own."""


def crew(size: int, quick: bool = False) -> Any:
    """Who renders a render's chains: `size` new processes at most, or for a quick one whoever is `hired` for them."""
    return hired(size) if quick and hired is not None else Crew(size)


def _serve(pipe: Connection, devices: Sequence[Device], blobs: str, rate: int) -> None:
    """A worker: open the devices, say so, wait for the job (None: not needed after all), run it, answer."""
    from zpkt.daw import host

    opened: list[host.Hosted] = []
    failed = ""
    began = time.time()
    try:
        opened = host.open_chain(devices, Path(blobs), rate)
    except Exception:
        failed = traceback.format_exc()
    with contextlib.suppress(Exception):
        import scipy.signal  # noqa: F401  what a device of Live's in our version runs on: loaded while waiting
    opening = round(time.time() - began, 3)
    try:
        pipe.send(("open", opening))
        job = pipe.recv()
        if job is None:
            return
        if failed:
            pipe.send(("failed", failed))
            return
        try:
            answer = host.run_chain(job, opened)
            pipe.send(("done", {**answer, "opening": opening}))
        except Exception:
            pipe.send(("failed", traceback.format_exc()))
    except (EOFError, OSError):
        pass  # the render is gone
    finally:
        for fx in opened:
            with contextlib.suppress(Exception):
                fx.close()


class Crew:
    """The worker processes of one render."""

    def __init__(self, size: int) -> None:
        self.size = max(1, size)
        self._ctx = get_context("spawn")
        self._waiting: list[tuple[str, Sequence[Device], str, int]] = []  # named, no process yet
        self._alive: dict[str, tuple[Any, Connection]] = {}
        self._lock = threading.Lock()

    def know(self, jobs: Mapping[str, Job], frames: int) -> None:
        """The whole render that the chains are of. New processes play a chain in one piece, and need not know."""

    def expect(self, name: str, devices: Sequence[Device], blobs: str | Path, rate: int) -> None:
        """This chain will run: open its devices as soon as a process is free for it."""
        with self._lock:
            if name not in self._alive and all(name != held[0] for held in self._waiting):
                self._waiting.append((name, devices, str(blobs), rate))
            self._fill()

    def _fill(self) -> None:
        while self._waiting and len(self._alive) < self.size:
            self._start(*self._waiting.pop(0))

    def _start(self, name: str, devices: Sequence[Device], blobs: str, rate: int) -> None:
        ours, theirs = self._ctx.Pipe()
        process = self._ctx.Process(target=_serve, args=(theirs, devices, blobs, rate), daemon=True)
        process.start()
        theirs.close()
        self._alive[name] = (process, ours)

    def run(self, name: str, job: dict[str, Any]) -> Future[dict[str, Any]]:
        """Run the job in the process that opened its devices (named by `expect`, or started now)."""
        with self._lock:
            if name not in self._alive:
                held = next((h for h in self._waiting if h[0] == name), None)
                if held is not None:
                    self._waiting.remove(held)
                self._start(name, job["devices"], str(job["blobs"]), int(job["rate"]))  # ahead of the line
            process, pipe = self._alive[name]
        future: Future[dict[str, Any]] = Future()

        def wait() -> None:
            try:
                pipe.send(job)
                while True:
                    word, what = pipe.recv()
                    if word == "done":
                        future.set_result(what)
                        break
                    if word == "failed":
                        raise RuntimeError(f"a plug-in chain failed in its worker:\n{what}")
            except (EOFError, OSError) as exc:
                future.set_exception(RuntimeError(f"a plug-in chain's worker died ({process.exitcode}): {exc!r}"))
            except BaseException as exc:
                future.set_exception(exc)
            finally:
                process.join(5)
                with self._lock:
                    self._alive.pop(name, None)
                    self._fill()

        threading.Thread(target=wait, name="daw-crew", daemon=True).start()
        return future

    def stop(self) -> None:
        """End every process at once, whatever it is doing: their `run`s fail."""
        with self._lock:
            self._waiting.clear()
            alive = list(self._alive.values())
        for process, _pipe in alive:
            process.kill()

    def close(self) -> None:
        """Send home whoever still waits."""
        with self._lock:
            self._waiting.clear()
            alive, self._alive = dict(self._alive), {}
        for process, pipe in alive.values():
            with contextlib.suppress(Exception):
                pipe.send(None)
            process.join(2)
            if process.is_alive():
                process.terminate()
                process.join(2)  # gone when `close` returns, not a moment later
            pipe.close()
