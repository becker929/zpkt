"""zpkt.daw.keep: the process that stays between renders, and the plug-ins it lends to them."""

from __future__ import annotations

import multiprocessing as mp
import os
import signal
import sys
import time
from collections.abc import Iterator
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest

from tests.daw import toy
from zpkt.daw import host, keep, render, workers
from zpkt.daw.model import Device

RATE = 44100


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return toy.build(tmp_path_factory.mktemp("keep"))


@pytest.fixture
def house() -> Iterator[keep.House]:
    found = keep.House(cores=2)
    yield found
    found.close()


def like(device: Device | None = None, **more: Any) -> Device:
    """A device with these things changed, or with only these."""
    return cast(Device, {**(device or {}), **more})


def job(folder: Path, name: str, device: Device, sound: np.ndarray) -> dict[str, Any]:
    np.save(folder / f"{name}.in.npy", sound)
    return {
        "rate": RATE, "frames": sound.shape[1], "tempo": 120.0, "start_beat": 0.0, "notes": [], "keys": {},
        "devices": [device], "input": str(folder / f"{name}.in.npy"), "blobs": str(folder),
        "output": str(folder / f"{name}.npy"),
    }  # fmt: skip


@pytest.mark.parametrize("side_by_side", [False, True])
def test_a_chain_gets_the_plug_in_back_that_holds_its_song(
    built: Path, tmp_path: Path, house: keep.House, side_by_side: bool
) -> None:
    device = toy.device(built, tmp_path, feedback=0.4, delay=500)
    if side_by_side:
        other = toy.device(built, tmp_path, feedback=0.2, delay=900)
        device = like(kind="parallel", name="two chains", parallel=[[device], [other]])
    sound = np.random.default_rng(1).standard_normal((2, 12 * RATE)).astype(np.float32) * np.float32(0.1)
    edited = sound.copy()
    edited[:, 9 * RATE :] = 0
    did = []
    for take in (sound, edited):  # two renders, each with a crew of its own
        crew = keep.Crew(house, 2)
        crew.expect("a", [device], tmp_path, RATE)
        ran = crew.run("a", job(tmp_path, "a", device, take)).result()["devices"]
        did.append((ran[0]["inside"][1] if side_by_side else ran[0])["kept"])
        assert "toy 12 s of song in" in render.kept_open(ran, RATE) or len(did) == 2
        crew.close()
    assert did[0]["how"] == "from the start" and did[1]["how"] == "from marks"
    with host.open_device(device, tmp_path, RATE) as fresh:
        right = fresh.run(edited, frames=edited.shape[1], tempo=120.0, start_beat=0.0)
    assert np.abs(np.load(tmp_path / "a.npy") - right).max() < 1e-6


def test_the_same_plug_in_at_two_places_is_open_twice(built: Path, tmp_path: Path, house: keep.House) -> None:
    device, other = toy.device(built, tmp_path), toy.device(built, tmp_path, delay=9)
    alone, behind = house.open_chain([device], tmp_path, RATE), house.open_chain([other, device], tmp_path, RATE)
    first, second = alone[0], behind[1]
    assert isinstance(first, keep.Lent) and isinstance(second, keep.Lent) and first.fx is not second.fx
    for fx in [*alone, *behind]:
        fx.close()
    again = house.open_chain([other, device], tmp_path, RATE)[1]
    assert isinstance(again, keep.Lent) and again.fx is second.fx


def test_the_one_not_used_for_the_longest_makes_room(built: Path, tmp_path: Path) -> None:
    house = keep.House(cores=1, seats=2)
    try:
        lent = [house.open_chain([toy.device(built, tmp_path, delay=k)], tmp_path, RATE)[0] for k in (1, 2)]
        for fx in lent:
            fx.close()
        house.open_chain([toy.device(built, tmp_path, delay=3)], tmp_path, RATE)
        first, second = (fx.fx for fx in lent if isinstance(fx, keep.Lent))
        assert first not in house._free and second in house._free
    finally:
        house.close()


def test_what_cannot_be_kept_is_rendered_as_without_it(built: Path, tmp_path: Path, house: keep.House) -> None:
    device = toy.device(built, tmp_path, feedback=0.4, delay=500)
    moves = [{"path": None, "events": [[0.0, 0.5]], "step": False, "param": 1}]
    assert keep.keepable([device, like(kind="live", name="Utility")])
    assert not keep.keepable([like(kind="au", name="an Audio Unit")])
    assert not keep.keepable([like(device, moves=moves)])
    assert not keep.keepable([like(kind="live", name="Rack", parallel=[[like(device, moves=moves)]])])
    assert not keep.keepable([like(device, switch=[[0.0, True]])])
    assert keep.keepable([like(kind="parallel", name="Rack", parallel=[[device], [device]])])
    pads = {"pads": [{"devices": [like(kind="au", name="in a pad")]}]}
    assert not keep.keepable([like(kind="live", name="Drum Rack", rack=pads)])
    gone = like(device, path=str(tmp_path / "gone.so"))
    crew = keep.Crew(house, 1)
    try:
        crew.expect("a", [gone], tmp_path, RATE)
        with pytest.raises(RuntimeError, match="no plug-in at"):
            crew.run("a", job(tmp_path, "a", gone, np.zeros((2, 512), dtype=np.float32))).result()
    finally:
        crew.close()


def _command(argv: list[str]) -> None:
    print("rendering", *argv, os.path.basename(os.getcwd()), type(workers.crew(1)).__module__)
    print("a warning", file=sys.stderr)
    keep.later(lambda: Path("later").write_text("done"))
    Path("in-the-render").write_text(str(Path("later").exists()))
    if argv == ["bad"]:
        raise SystemExit("no such project")


def _serve(folder: str) -> None:
    os.environ["ZPKT_DATA_DIR"] = folder
    keep.serve(_command, 1, lambda _line: None)


@pytest.fixture
def keeper(tmp_path: Path) -> Iterator[BaseProcess]:
    process = mp.get_context("spawn").Process(target=_serve, args=(os.environ["ZPKT_DATA_DIR"],))
    process.start()
    until = time.monotonic() + 30
    while not Path(keep._address()).exists() and time.monotonic() < until:
        time.sleep(0.02)
    yield process
    if process.is_alive():
        process.kill()
    process.join()


def test_a_render_is_run_by_the_process_that_keeps_the_plug_ins(
    keeper: BaseProcess, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "songs").mkdir()
    monkeypatch.chdir(tmp_path / "songs")
    assert keep.ask(["a", "b"]) == 0
    said = capsys.readouterr()
    assert said.out == "rendering a b songs zpkt.daw.keep\n" and said.err == "a warning\n"
    until = time.monotonic() + 10
    while not Path("later").exists() and time.monotonic() < until:
        time.sleep(0.01)
    assert Path("later").exists() and Path("in-the-render").read_text() == "False"
    assert keep.ask(["bad"]) == 1
    assert "no such project" in capsys.readouterr().err
    monkeypatch.setattr(keep, "code", lambda: "newer")
    assert keep.ask(["a"]) is None  # the caller renders by itself
    assert "start it again" in capsys.readouterr().err
    assert keeper.pid is not None
    os.kill(keeper.pid, signal.SIGINT)
    keeper.join(10)
    assert keeper.exitcode == 0
    assert not Path(keep._address()).exists()
    assert keep.ask(["a"]) is None and capsys.readouterr().err == ""


def test_a_process_that_stays_keeps_the_plug_ins_until_they_rest(
    built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workers, "hired", None)
    keep.at_home(idle_s=0.3)
    crew = workers.crew(2)
    assert isinstance(crew, keep.Crew)
    device = toy.device(built, tmp_path)
    crew.run("a", job(tmp_path, "a", device, np.ones((2, RATE), dtype=np.float32))).result()
    crew.close()
    keep.at_home()  # as the next render asks
    again = workers.crew(2)
    assert isinstance(again, keep.Crew) and again.house is crew.house
    again.close()
    until = time.monotonic() + 10
    while crew.house._free and time.monotonic() < until:
        time.sleep(0.05)
    assert not crew.house._free
