"""zpkt.daw.keep: the process that stays between renders, and the plug-ins it lends to them."""

from __future__ import annotations

import multiprocessing as mp
import os
import signal
import sys
import threading
import time
from collections.abc import Iterator
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import soundfile as sf

from tests.daw import toy
from zpkt.daw import edits, host, keep, kept, memory, places, plan, render, workers
from zpkt.daw.model import MAIN_ID, Device, Project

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


def test_a_knob_does_not_open_the_plug_in_again(built: Path, tmp_path: Path, house: keep.House) -> None:
    device = toy.device(built, tmp_path, feedback=0.4, delay=500)
    sound = np.random.default_rng(1).standard_normal((2, 6 * RATE)).astype(np.float32) * np.float32(0.1)
    seats = set()
    for value in (0.1, 0.3):
        moved = like(device, moves=[{"path": None, "events": [[0.0, value]], "step": False, "param": 0}])
        crew = keep.Crew(house, 1)
        crew.run("a", job(tmp_path, "a", moved, sound)).result()
        crew.close()
        seats |= set(house._free)
        with host.open_device(moved, tmp_path, RATE) as fresh:
            right = fresh.run(sound, frames=sound.shape[1], tempo=120.0, start_beat=0.0)
        assert np.abs(np.load(tmp_path / "a.npy") - right).max() < 1e-6
    assert len(seats) == 1


def test_the_same_plug_in_at_two_places_is_open_twice(built: Path, tmp_path: Path, house: keep.House) -> None:
    device, other = toy.device(built, tmp_path), toy.device(built, tmp_path, delay=9)
    alone, behind = house.open_chain([device], tmp_path, RATE), house.open_chain([other, device], tmp_path, RATE)
    first, second = alone[0], behind[1]
    assert isinstance(first, keep.Lent) and isinstance(second, keep.Lent) and first.fx is not second.fx
    for fx in [*alone, *behind]:
        fx.close()
    again = house.open_chain([other, device], tmp_path, RATE)[1]
    assert isinstance(again, keep.Lent) and again.fx is second.fx


def test_new_settings_find_the_plug_in_loaded(built: Path, tmp_path: Path) -> None:
    house = keep.House(cores=2, book=tmp_path / "plugins.json")
    behind = toy.device(built, tmp_path, delay=9)
    sound = np.random.default_rng(1).standard_normal((2, 6 * RATE)).astype(np.float32) * np.float32(0.1)
    try:
        crew, seats, ran = keep.Crew(house, 2), list[Any](), list[Any]()
        for feedback in (0.1, 0.2, 0.3):  # a knob turned in Live: the project holds another saved state
            spares = set(house._spares.values())
            before, device = set(house._free), toy.device(built, tmp_path, feedback=feedback, delay=500)
            made = job(tmp_path, "a", device, sound)
            crew.run("a", {**made, "devices": [device, behind]}).result()
            seats.append((set(house._free) - before) & spares)
            ran.append(next(fx for fx in house._free if house._free[fx][0].startswith(keep.kept.known_as(behind))))
            with host.open_device(device, tmp_path, RATE) as first, host.open_device(behind, tmp_path, RATE) as second:
                right = first.run(sound, frames=sound.shape[1], tempo=120.0, start_beat=0.0)
                right = second.run(right, frames=sound.shape[1], tempo=120.0, start_beat=0.0)
            assert np.abs(np.load(tmp_path / "a.npy") - right).max() < 1e-6
        assert [len(found) for found in seats] == [0, 1, 1]  # from the second on it is a spare that takes them
        assert len(set(ran)) == 1  # the one behind it stays the same: its chain has another device, not another place
        assert len(house._spares) == 1
        crew.close()
        house.rest(0.0)
        assert not house._spares
    finally:
        house.close()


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
    assert keep.keepable([like(device, moves=moves)])
    assert not keep.keepable([like(kind="live", name="Rack", parallel=[[like(kind="au", name="inside")]])])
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
    print("rendering", *argv, os.path.basename(os.getcwd()), type(workers.crew(1, quick=True)).__module__)
    print("a warning", file=sys.stderr)
    done = Path("later").resolve()  # the process may be in another folder by then
    keep.later(lambda: done.write_text("done"))
    Path("in-the-render").write_text(str(Path("later").exists()))
    if argv == ["bad"]:
        raise SystemExit("no such project")
    if argv == ["alone"] and workers.asker is not None:
        raise workers.NotHere("alone")
    if argv == ["options"] and workers.asker is not None:
        free, who = Path("free"), workers.asker["GEMINI_CLI"]
        workers.last_word = lambda: f"options of {who}, {_until(free.resolve())}\n"


def _until(file: Path) -> bool:
    until = time.monotonic() + 10
    while not file.exists() and time.monotonic() < until:
        time.sleep(0.01)
    return file.exists()


def _serve(folder: str) -> None:
    os.environ["ZPKT_DATA_DIR"] = folder
    keep.serve(_command, 1, lambda _line: None)


@pytest.fixture
def keeper(tmp_path: Path) -> Iterator[BaseProcess]:
    process = mp.get_context("spawn").Process(target=_serve, args=(os.environ["ZPKT_DATA_DIR"],))
    process.start()
    until = time.monotonic() + 30
    while keep._call({"code": "?"}, keep._address()) is None and time.monotonic() < until:
        time.sleep(0.02)  # its door is there a moment before it listens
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


def door(argv: list[str], **other: Any) -> dict[str, Any] | None:
    """Ask as the quick door does (zpkt-daw/crates/zpkt-cli)."""
    env = {name: value for name, value in os.environ.items() if name.startswith("ZPKT_")}
    asked = {"door": keep.DOOR, "bin": str(Path(sys.prefix) / "bin"), "cwd": os.getcwd(), "argv": argv, "env": env}
    return keep._call({**asked, **other}, keep._address())


def test_the_quick_door_asks_without_a_python(
    keeper: BaseProcess, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert door(["a"]) == {"exit": 0}
    assert capsys.readouterr().out.startswith("rendering a ")
    for other in ({"door": 0}, {"bin": "/usr/bin"}):
        assert "other" in (door(["a"], **other) or {})
    env = {"ZPKT_DATA_DIR": os.environ["ZPKT_DATA_DIR"]}
    assert "yours" in (door(["a"], env={**env, "ZPKT_EDIT_MODEL": "another"}) or {})
    assert "yours" in (door(["a"], env={**env, "ZPKT_LIVE_PORT": "no port"}) or {})
    assert capsys.readouterr().out == ""
    assert door(["alone"]) == {"yours": "alone"}


def test_what_the_quick_door_waits_for_last_holds_nobody_else_up(
    keeper: BaseProcess, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    env = {"ZPKT_DATA_DIR": os.environ["ZPKT_DATA_DIR"], "GEMINI_CLI": "1"}
    waits = threading.Thread(target=door, args=(["options"],), kwargs={"env": env})
    waits.start()
    assert _until(tmp_path / "later")  # it is made: only its last word is out
    assert door(["b"]) == {"exit": 0} and waits.is_alive()
    Path("free").touch()
    waits.join(10)
    assert "options of 1, True\n" in capfd.readouterr().out


def test_a_render_starts_the_process_that_keeps_the_plug_ins(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    keep.start()
    assert not Path(keep._address()).exists()  # it is switched off for tests
    monkeypatch.setenv("ZPKT_DAW_KEEP", "on")
    keep.start()
    try:
        assert "stay open" in capsys.readouterr().err
        keep.start()
        assert capsys.readouterr().err == "" and keep.ask(["render", "nothing-of-this-name"]) == 1
        monkeypatch.setattr(keep, "code", lambda: "newer")  # it makes way, and the one that is started is as old
        keep.start()
        assert "no project" in capsys.readouterr().err
    finally:
        assert keep.end()
    assert not Path(keep._address()).exists() and not keep.end()  # it is gone by then


def test_a_process_that_was_started_for_a_render_ends_by_itself() -> None:
    began = time.monotonic()
    keep.serve(lambda _argv: None, 1, lambda _line: None, idle_s=0.3)
    assert time.monotonic() - began < 5 and not Path(keep._address()).exists()


@pytest.fixture
def song(built: Path, tmp_path: Path) -> Project:
    """24 s of noise through the toy that keeps something to itself."""
    project = Project.new(tmp_path / "song", "song", 120.0)
    file = tmp_path / "noise.wav"
    noise = np.random.default_rng(1).standard_normal((24 * RATE, 2)) * 0.1
    sf.write(file, noise, RATE, subtype="FLOAT")
    clip = {"kind": "audio", "file": str(file), "from_s": 0.0, "to_s": 24.0, "gain": 1.0, "pitch": 0, "fade_in": 0,
            "fade_out": 0, "plain": True, "warped": False, "loop": False, "start": 0.0, "end": 48.0}  # fmt: skip
    device = toy.device(built, project.dir / "blobs", feedback=0.2, delay=900, secret=True)
    like = {"group": -1, "volume": 1.0, "pan": 0.0, "on": True, "sends": [], "flags": []}
    project.data["tracks"] = [
        {**like, "id": 1, "name": "noise", "kind": "audio", "out": "main", "clips": [clip], "xml": "1",
         "devices": [{**device, "automated": False, "print": "toy"}]},
        {**like, "id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "clips": [], "xml": "2", "devices": []},
    ]  # fmt: skip
    return project


def test_a_quick_render_is_proved_and_corrected(song: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    house = keep.House(2, book=tmp_path / "plugins.json")
    monkeypatch.setattr(workers, "hired", lambda size: keep.Crew(house, size))
    monkeypatch.setattr(keep, "_house", house)
    monkeypatch.setattr(keep, "PAUSE_S", 0.0)
    plan.use_trust(None)
    said, prover = list[str](), keep.Prover()

    def made(quick: bool, *lines: str) -> tuple[render.Render, dict[str, Any], np.ndarray]:
        one = render.Render(edits.apply(song, lines), rate=RATE, whole=True, quick=quick)
        done = one.run()
        return one, done, sf.read(done["files"]["Main"])[0].T

    def exact(*lines: str) -> render.Render:
        return render.Render(edits.apply(song, lines), rate=RATE, whole=True)

    try:
        cut = "noise: cut 4 5"
        one, done, near = made(True, cut)  # in two stretches, which are the same sound where they join
        kept_as = one.path(done["fingerprints"]["Main"])
        assert kept_as.name.endswith(".near.npy")
        assert not exact(cut).have(done["fingerprints"]["Main"])  # no other render takes it
        prover.prove(lambda: exact(cut), lambda one: one.run(), said.append)
        prover.wait()
        assert "corrected: the quick render was off in noise" in said[1] and "at fault: toy" in said[0]
        assert not kept_as.exists() and exact(cut).have(done["fingerprints"]["Main"])
        right = sf.read(done["files"]["Main"])[0].T  # the same file, with the right sound now
        far = kept.apart_db(right, near)
        assert far is not None and far > -60

        lines = (cut, "noise: cut 10 11")  # the plug-in at fault is not trusted again: this one is right at once
        _one, _done, now = made(True, *lines)
        with monkeypatch.context() as patch:
            patch.setattr(places, "cache", lambda _project: tmp_path / "another")
            _one, _done, right = made(False, *lines)
        assert (kept.apart_db(right, now) or 0) < -100
    finally:
        prover.make_way()
        house.close()


def test_what_was_made_of_stretches_is_heard_again_in_one_piece(
    song: Project, built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = toy.device(built, song.dir / "blobs", feedback=0.6, delay=3000)
    song.data["tracks"][0]["devices"] = [{**device, "automated": False, "print": "toy"}]
    house = keep.House(3, book=tmp_path / "plugins.json")
    monkeypatch.setattr(workers, "hired", lambda size: keep.Crew(house, size))
    monkeypatch.setattr(keep, "_house", house)
    monkeypatch.setattr(keep, "PAUSE_S", 0.0)
    plan.use_trust(None)
    said, prover = list[str](), keep.Prover()

    def quick(*lines: str) -> None:
        one = render.Render(edits.apply(song, lines), rate=RATE, whole=True, quick=True)
        one.run()
        prover.prove(
            lambda: render.Render(edits.apply(song, lines), rate=RATE, whole=True), lambda r: r.run(), said.append
        )
        prover.wait()

    try:
        quick()
        (fx,) = house._free
        assert fx.exact and "1 once more in one piece" in said[-1]
        quick("noise.volume=-3dB")  # nothing for the plug-in to do
        assert fx.exact and "0 once more" in said[-1]
    finally:
        prover.make_way()
        house.close()


def test_nothing_is_rounded_before_a_plug_in_that_makes_much_of_the_last_bit(
    song: Project, built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blobs, like = song.dir / "blobs", {"automated": False, "print": "toy"}
    echo, touchy = toy.device(built, blobs, feedback=0.8, delay=3000), toy.device(built, blobs, crumbs=True)
    song.data["tracks"][0]["devices"] = [{**echo, **like}, {**touchy, **like, "index": 1}]
    house = keep.House(3, book=tmp_path / "plugins.json")
    monkeypatch.setattr(workers, "hired", lambda size: keep.Crew(house, size))
    monkeypatch.setattr(keep, "_house", house)
    monkeypatch.setattr(keep, "PAUSE_S", 0.0)
    plan.use_trust(None)
    said, prover = list[str](), keep.Prover()

    def quick(*lines: str) -> str:
        said.clear()
        render.Render(edits.apply(song, lines), rate=RATE, whole=True, quick=True).run()
        exact = render.Render(edits.apply(song, lines), rate=RATE, whole=True)
        prover.prove(lambda: exact, lambda r: r.run(), said.append)
        prover.wait()
        return " ".join(said)

    try:
        cuts = ["noise: cut 4 5", "noise: cut 10 11", "noise: cut 20 21"]
        first = quick() + quick(cuts[0])
        assert "no fault: toy" in first and "corrected" in first  # now it is known
        assert "proved" in quick(*cuts[:2])
        assert "proved" in quick(*cuts)
    finally:
        prover.make_way()
        house.close()


def test_a_proof_makes_way_for_the_next_render(song: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keep, "PAUSE_S", 0.0)
    plan.use_trust(None)
    said, prover, began = list[str](), keep.Prover(), threading.Event()

    def run(one: render.Render) -> None:
        began.set()
        while not one.halted:
            time.sleep(0.01)
        one.run()

    prover.prove(lambda: render.Render(song, rate=RATE, whole=True), run, said.append)
    assert began.wait(10)
    prover.make_way()
    assert said == []


def test_a_process_that_stays_keeps_the_plug_ins_until_they_rest(
    built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workers, "hired", None)
    keep.at_home(idle_s=0.3)
    assert not isinstance(workers.crew(2), keep.Crew)  # only a quick render's chains are made by plug-ins kept open
    crew = workers.crew(2, quick=True)
    assert isinstance(crew, keep.Crew)
    device = toy.device(built, tmp_path)
    crew.run("a", job(tmp_path, "a", device, np.ones((2, RATE), dtype=np.float32))).result()
    crew.close()
    keep.at_home()  # as the next render asks
    again = workers.crew(2, quick=True)
    assert isinstance(again, keep.Crew) and again.house is crew.house
    again.close()
    until = time.monotonic() + 10
    while crew.house._free and time.monotonic() < until:
        time.sleep(0.05)
    assert not crew.house._free


VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                4000.
Pages active:                            300000.
Pages inactive:                          290000.
Pages speculative:                         1000.
Pages throttled:                              0.
Pages wired down:                        150000.
Pages purgeable:                          10000.
"Translation faults":                 900000000.
File-backed pages:                       200000.
Anonymous pages:                         390000.
Pages stored in compressor:              500000.
Pages occupied by compressor:            110000.
"""


def test_what_macos_has_in_use_is_what_no_file_holds() -> None:
    assert memory.in_use(VM_STAT) == 16384 * (390000 - 10000 + 150000 + 110000)


def test_marks_go_by_the_memory_that_is_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    devices = [{"kind": "vst2", "name": name, "path": "/p", "state": name} for name in ("slow", "fast")]
    jobs: Any = {"one": {"kind": "ours", "devices": devices}}
    book = tmp_path / "plugins.json"
    for device, pace in zip(devices, (25.0, 400.0), strict=True):
        kept.note(book, kept.known_as(device), pace=pace)  # type: ignore[arg-type]
    house = keep.House(2, book=book)
    frames, need = 60 * 48000, 2 * (keep.SEAT_B + 16 * 60 * 48000)
    monkeypatch.setattr(memory, "total", lambda: 0)
    monkeypatch.setattr(memory, "unused", lambda _fresh=0.0: need + 2 * 100 * keep.MARK_B)
    house.plan(jobs, frames)
    assert list(house._most.values()) == [80, 20]
    monkeypatch.setattr(memory, "unused", lambda _fresh=0.0: need)
    house.plan(jobs, frames)
    assert list(house._most.values()) == [keep.LEAST, keep.LEAST]
