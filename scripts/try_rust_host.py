"""Each plug-in of your songs in the Rust host and in Python's: is it the same sound?

    ZPKT_RUST_HOST=zpkt-daw/target/release/zpkt-seat .venv/bin/python scripts/try_rust_host.py [SONG ...]

Without a SONG it looks at every project. Each plug-in is tried once for each different state it was saved in, up to
`--states`. It plays ten seconds of noise with a pause in it, or notes. Python's host plays them twice: a plug-in that
does not repeat itself there cannot be the same in Rust either. Every try has a process of its own and an end, so a
plug-in that crashes or hangs stops nothing. It reads the projects and writes only to a temporary folder. It prints
the plug-ins' names, and no song's.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import runs, rust_host

RATE, SECONDS, PATIENCE_S = 44100, 10, 60.0
NOTES = [[36 + 7 * k % 24, k / 2, 0.45, 60 + k % 60] for k in range(4 * SECONDS)]
PYTHON = "import sys, json; from zpkt.daw import host; print(json.dumps(host.run_chain(json.loads(sys.stdin.read()))))"


def every(devices: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    """The devices, and those inside of them."""
    from zpkt.daw import drumrack

    for device in devices:
        yield device
        for chain in device.get("parallel") or []:
            yield from every(chain)
        if device.get("rack"):
            yield from every(list(drumrack.devices(device["rack"])))


def python(job: dict[str, Any]) -> dict[str, Any]:
    ran = subprocess.run([sys.executable, "-c", PYTHON], input=json.dumps(job), capture_output=True, text=True,
                         timeout=PATIENCE_S)  # fmt: skip
    if ran.returncode:
        said = ran.stderr.strip().splitlines()
        return {"failed": f"ended with {ran.returncode}: {said[-1] if said else 'no word'}"}
    return dict(json.loads(ran.stdout.strip().splitlines()[-1]))


def rust(job: dict[str, Any]) -> dict[str, Any]:
    process = rust_host.Process("--chain")
    line = rust_host.Line(process.end)
    try:
        line.say({key: job[key] for key in ("devices", "blobs", "rate")})
        if not line.poll(PATIENCE_S):
            return {"failed": "still opening after a minute"}
        line.hear()
        line.say({"job": job})
        if not line.poll(PATIENCE_S):
            return {"failed": "still playing after a minute"}
        answer = line.hear()[0]
        return dict(answer.get("done") or answer)
    except (EOFError, OSError):
        process.join(5)
        return {"failed": f"its process ended with {process.exitcode}"}
    finally:
        line.close()
        process.join(2)
        if process.is_alive():
            process.kill()


def apart(one: Path, other: Path) -> float:
    """How far apart two files are, in dB of the louder peak. Two silent ones are the same."""
    a, b = np.load(one), np.load(other)
    if a.shape != b.shape:
        return 0.0
    most = float(np.abs(a - b).max())
    return 20 * float(np.log10(most / max(float(np.abs(a).max()), float(np.abs(b).max())))) if most else -999.0


def main() -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    p.add_argument("songs", nargs="*")
    p.add_argument("--states", type=int, default=2, help="of each plug-in, at most")
    p.add_argument("--minutes", type=float, default=8.0, help="begin no plug-in after these")
    args = p.parse_args()
    if rust_host.program() is None:
        sys.exit("Set ZPKT_RUST_HOST to the Rust program (zpkt-daw/target/release/zpkt-seat).")
    folders = [runs.find(song).dir for song in args.songs] or list(runs.projects().values())

    tries: dict[tuple[str, str], tuple[dict[str, Any], Path]] = {}
    many, others = Counter[str](), Counter[str]()
    for folder in folders:
        try:
            tracks = json.loads((folder / "project.json").read_text())["tracks"]
        except (OSError, ValueError, KeyError) as exc:
            print(f"a project cannot be read: {type(exc).__name__}")
            continue
        for device in (d for track in tracks for d in every(track["devices"])):
            if device["kind"] not in ("vst2", "vst3"):
                others[device["kind"]] += 1
                continue
            name = f"{device['kind']} {device['name']}"
            if (name, str(device.get("state"))) not in tries and many[name] < args.states:
                many[name] += 1
                tries[name, str(device.get("state"))] = device, folder / "blobs"
    print(f"{len(folders)} projects, {len(many)} plug-ins, {len(tries)} tries; other devices: {dict(others)}")

    began, found = time.monotonic(), Counter[str]()
    with tempfile.TemporaryDirectory() as made:
        at = Path(made)
        sound = np.random.default_rng(1).standard_normal((2, SECONDS * RATE)).astype(np.float32) * np.float32(0.1)
        sound[:, 4 * RATE : 6 * RATE] = 0
        np.save(at / "in.npy", sound)
        for n, ((name, _state), (device, blobs)) in enumerate(sorted(tries.items(), key=lambda t: t[0])):
            if time.monotonic() - began > args.minutes * 60:
                print(f"out of time: {len(tries) - n} not tried")
                break
            plays = device.get("role") == "instrument"
            job = {
                "rate": RATE, "frames": SECONDS * RATE, "tempo": 153.0, "start_beat": 3.7, "keys": {}, "devices": [device],
                "notes": NOTES if plays else [], "input": None if plays else str(at / "in.npy"), "blobs": str(blobs),
            }  # fmt: skip
            files = [at / f"{who}.npy" for who in ("python", "again", "rust")]
            ran = []
            for file, play in zip(files, (python, python, rust), strict=True):
                try:
                    ran.append(play({**job, "output": str(file)}))
                except subprocess.TimeoutExpired:
                    ran.append({"failed": "no end after a minute"})
            bad = ["failed" in one for one in ran]
            if any(bad):
                word = "both fail" if bad[0] and bad[2] else "Rust fails" if bad[2] else "Python fails"
                said = "; ".join(str(one["failed"])[:140] for one in ran if "failed" in one)
            else:
                itself, db = apart(files[0], files[1]), apart(files[0], files[2])
                word = "the same" if db == -999 else "does not repeat itself" if itself > -999 else "NOT THE SAME"
                took = [f"{one['devices'][0]['seconds']:.2f}" for one in (ran[0], ran[2])]
                said = f"{db:.0f} dB (Python twice: {itself:.0f}); played in {took[0]} s, Rust {took[1]} s"
            found[word] += 1
            print(f"{word:23}{name}: {said}", flush=True)
    print(f"{dict(found)} in {time.monotonic() - began:.0f} s")
    return int(found["NOT THE SAME"] + found["Rust fails"] > 0)


if __name__ == "__main__":
    sys.exit(main())
