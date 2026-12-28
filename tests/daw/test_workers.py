"""The worker processes of a render (zpkt.daw.workers) and the host's opening ahead, without a plug-in: the devices
are Live's in the renderer's own version."""

from __future__ import annotations

import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from zpkt.daw import host, native, workers

RATE = 44100


def _utility(gain: float) -> dict[str, Any]:
    settings = native.read(ET.fromstring("<StereoGain />"))
    assert settings is not None
    return {"name": f"Utility {gain}", "kind": "live", "tag": "StereoGain", "native": {**settings, "gain": gain}}


def _job(folder: Path, name: str, devices: list[dict[str, Any]], audio: np.ndarray | None = None) -> dict[str, Any]:
    if audio is not None:
        np.save(folder / f"{name}.in.npy", audio)
    return {
        "rate": RATE, "frames": 256, "tempo": 120.0, "start_beat": 0.0, "notes": [], "keys": {}, "devices": devices,
        "input": str(folder / f"{name}.in.npy") if audio is not None else None, "blobs": str(folder),
        "output": str(folder / f"{name}.npy"),
    }  # fmt: skip


def test_a_chain_s_devices_are_opened_before_its_input_is_there(tmp_path: Path) -> None:
    audio = np.linspace(-0.5, 0.5, 256, dtype=np.float32) * np.ones((2, 1), dtype=np.float32)
    crew = workers.Crew(1)
    try:
        # Two chains named, one process: the second waits its turn and still runs when it is asked for first.
        crew.expect("a", [_utility(0.5)], tmp_path, RATE)
        crew.expect("b", [_utility(0.25), _utility(0.5)], tmp_path, RATE)
        b = crew.run("b", _job(tmp_path, "b", [_utility(0.25), _utility(0.5)], audio))  # the input written only now
        a = crew.run("a", _job(tmp_path, "a", [_utility(0.5)], audio))
        answer = a.result(60)
        assert [d["name"] for d in answer["devices"]] == ["Utility 0.5"] and "opening" in answer
        assert len(b.result(60)["devices"]) == 2
    finally:
        crew.close()
    assert np.allclose(np.load(tmp_path / "a.npy"), audio * 0.5, atol=1e-7)
    assert np.allclose(np.load(tmp_path / "b.npy"), audio * 0.125, atol=1e-7)


def test_a_chain_that_cannot_open_says_so_when_it_is_run(tmp_path: Path) -> None:
    gone = {"name": "Gone", "kind": "vst3", "path": str(tmp_path / "gone.vst3")}
    crew = workers.Crew(2)
    try:
        crew.expect("x", [gone], tmp_path, RATE)
        with pytest.raises(RuntimeError, match="no plug-in at"):
            crew.run("x", _job(tmp_path, "x", [gone])).result(60)
    finally:
        crew.close()


def test_a_crew_that_is_closed_sends_its_waiting_workers_home(tmp_path: Path) -> None:
    crew = workers.Crew(2)
    crew.expect("a", [_utility(0.5)], tmp_path, RATE)
    (process, _pipe) = crew._alive["a"]
    crew.close()
    assert not process.is_alive()


def test_run_chain_takes_open_devices_and_leaves_them_open(tmp_path: Path) -> None:
    audio = np.ones((2, 256), dtype=np.float32)
    devices = [_utility(0.5), _utility(0.5)]
    opened = host.open_chain(devices, tmp_path, RATE)
    answer = host.run_chain(_job(tmp_path, "c", devices, audio), opened)
    assert np.allclose(np.load(tmp_path / "c.npy"), 0.25) and answer["opening"] == 0.0
    assert all("seconds" in d for d in answer["devices"])
    own = host.run_chain(_job(tmp_path, "d", devices, audio))  # opened and closed by the run itself
    assert np.allclose(np.load(tmp_path / "d.npy"), 0.25) and len(own["devices"]) == 2


def test_side_by_side_work_runs_at_once_and_answers_in_order() -> None:
    gate = threading.Barrier(3, timeout=10)

    def work(n: int) -> tuple[int, str]:
        gate.wait()  # passes only when all three are running at the same time
        time.sleep(0.01 * (3 - n))  # the last one is done first
        return n, threading.current_thread().name

    made = host.together(work, [0, 1, 2])
    assert [n for n, _ in made] == [0, 1, 2] and len({name for _, name in made}) == 3
    assert host.together(lambda n: n + 1, [1]) == [2]
