"""One line for Live: whoever wants Live to play something for a lab puts a job here, and one worker feeds Live.

    job = queue.add(project, cases, inputs={"case": Path("in.wav")})   # anyone, any process: returns at once
    done = queue.wait(job)                                             # {"files": {case: path}} or {"error": ...}
    queue.work()                                                       # the one worker (`zpkt daw queue work`)

Live does one thing at a time and a trip costs about 20 s whatever it carries, so the worker takes every job that is
waiting for the same project and rate and plays them in one set, a track a case. A job is a lab's cases (zpkt.daw.lab:
devices of Live's with chosen settings, or a song's own device by track and index) and, per case, a sound file to play
instead of the lab's probe. Everything is files under <data>/daw/queue: waiting/, done/, and each job's folder of
Live's answers. Many agents can add and wait at once; only the worker talks to Live.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from zpkt.daw import runs
from zpkt.daw.model import Project

BATCH_CASES = 48  # tracks in one lab set: Live exports them in one go


def home() -> Path:
    return runs.home() / "queue"


def add(
    project: Project,
    cases: dict[str, list[dict[str, Any]]],
    rate: int = 44100,
    inputs: dict[str, Path] | None = None,
    who: str = "",
) -> str:
    """Put a job in the line; answers its id."""
    for name in cases:
        if not name.isidentifier():
            raise ValueError(f"a case's name becomes a track's and a file's: {name!r} has to be letters and digits")
    job = f"{time.strftime('%m%d-%H%M%S')}-{os.getpid()}-{os.urandom(2).hex()}"
    waiting = home() / "waiting"
    waiting.mkdir(parents=True, exist_ok=True)
    body = {
        "id": job,
        "project": project.data["name"],
        "rate": rate,
        "cases": cases,
        "inputs": {name: str(path) for name, path in (inputs or {}).items()},
        "who": who,
        "added": time.time(),
    }
    part = waiting / f"{job}.json.part"
    part.write_text(json.dumps(body))
    part.rename(waiting / f"{job}.json")
    return job


def result(job: str) -> dict[str, Any] | None:
    try:
        answer: dict[str, Any] = json.loads((home() / "done" / f"{job}.json").read_text())
    except (OSError, ValueError):
        return None
    return answer


def wait(job: str, timeout_s: float = 3600.0) -> dict[str, Any]:
    """Block until the worker has answered `job`."""
    until = time.time() + timeout_s
    while time.time() < until:
        answer = result(job)
        if answer is not None:
            return answer
        time.sleep(1.0)
    raise TimeoutError(f"job {job} was not answered in {timeout_s:.0f} s: is `zpkt daw queue work` running?")


def waiting() -> list[dict[str, Any]]:
    jobs = []
    for file in sorted((home() / "waiting").glob("*.json")):
        try:
            jobs.append(json.loads(file.read_text()))
        except (OSError, ValueError):
            continue
    return sorted(jobs, key=lambda j: j["added"])


def _answer(job: dict[str, Any], **answer: Any) -> None:
    done = home() / "done"
    done.mkdir(parents=True, exist_ok=True)
    body = {"id": job["id"], "who": job.get("who", ""), "cases": len(job["cases"]), "ended": time.time(), **answer}
    (done / f"{job['id']}.json").write_text(json.dumps(body, indent=1))
    (home() / "waiting" / f"{job['id']}.json").unlink(missing_ok=True)


def _play(jobs: list[dict[str, Any]], log: Any) -> None:
    """One trip to Live for these jobs (one project, one rate); each job gets its answer."""
    import soundfile as sf

    from zpkt.daw import lab

    project = runs.find(jobs[0]["project"])
    rate = int(jobs[0]["rate"])
    out = home() / "trips" / f"{time.strftime('%Y%m%d-%H%M%S')}-{jobs[0]['id'][-4:]}"
    cases, inputs, names = {}, {}, {}
    for n, job in enumerate(jobs):
        for name, chain in job["cases"].items():
            track = f"q{n}_{name}"
            cases[track], names[(job["id"], name)] = chain, track
            if name in job["inputs"]:
                audio, file_rate = sf.read(job["inputs"][name], dtype="float32", always_2d=True)
                if file_rate != rate:
                    raise ValueError(f"{job['inputs'][name]} is at {file_rate} Hz, the job asks for {rate}")
                inputs[track] = audio.T[:2] if audio.shape[1] > 1 else audio.T.repeat(2, axis=0)
    began = time.time()
    files = lab.run(project, cases, out, rate=rate, inputs=inputs)
    log(f"live  {len(cases)} cases of {len(jobs)} jobs in {time.time() - began:.1f} s")
    for job in jobs:
        _answer(job, files={name: str(files[names[(job["id"], name)]]) for name in job["cases"]}, folder=str(out))


def step(log: Any = print) -> int:
    """Play what is waiting: the oldest job and every other one for its project and rate, as far as one set holds.
    Answers how many jobs it finished. A set Live refuses is played again a job at a time, to find the one."""
    line = waiting()
    if not line:
        return 0
    first = line[0]
    batch, held = [], 0
    for job in line:
        if (job["project"], job["rate"]) == (first["project"], first["rate"]) and held + len(job["cases"]) <= max(
            BATCH_CASES, len(first["cases"])
        ):
            batch.append(job)
            held += len(job["cases"])
    try:
        _play(batch, log)
    except Exception as exc:  # one job's case can spoil the set for all: each alone, and the bad one hears why
        if len(batch) == 1:
            _answer(batch[0], error=f"{type(exc).__name__}: {exc}")
            log(f"failed {batch[0]['id']}: {type(exc).__name__}: {str(exc)[:200]}")
        else:
            log(f"a set of {len(batch)} jobs failed ({type(exc).__name__}): playing each alone")
            for job in batch:
                try:
                    _play([job], log)
                except Exception as inner:
                    _answer(job, error=f"{type(inner).__name__}: {inner}")
                    log(f"failed {job['id']}: {type(inner).__name__}: {str(inner)[:200]}")
    return len(batch)


def work(log: Any = print, idle_s: float = 2.0) -> None:
    """The worker: play what is waiting, for as long as this runs. Only one may run (it holds a lock file)."""
    import fcntl

    home().mkdir(parents=True, exist_ok=True)
    with (home() / "worker.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit("another `zpkt daw queue work` is running") from None
        lock.write(str(os.getpid()))
        lock.flush()
        while True:
            if not step(log):
                time.sleep(idle_s)


def status() -> dict[str, Any]:
    """For the progress page: who waits, and the latest answers."""
    done = []
    for file in sorted((home() / "done").glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[:12]:
        try:
            body = json.loads(file.read_text())
        except (OSError, ValueError):
            continue
        done.append({k: body.get(k) for k in ("id", "who", "cases", "ended", "error")})
    line = [{"id": j["id"], "who": j.get("who", ""), "cases": len(j["cases"]), "added": j["added"]} for j in waiting()]
    return {"waiting": line, "done": done}
