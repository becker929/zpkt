"""Only the changed stretch of a chain is run again (zpkt.daw.ranges), without a plug-in: the chains are Live's
devices in the renderer's own version and made-up devices that behave as the measured plug-ins do."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from zpkt.daw import edits, host, plan, ranges, render
from zpkt.daw.model import MAIN_ID, Project
from zpkt.daw.render import Render

RATE = 44100
FRAMES = 20 * RATE
EQ = {
    "device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": 0.0, "adaptive": False, "factor": 1.12, "shelves": False,
    "legacy": False, "bands_b": [], "bands": [{"mode": 1, "freq": 300.0, "gain": 0.0, "q": 0.7}],
}  # fmt: skip


def _eq() -> dict[str, Any]:
    return {"name": "EQ Eight", "kind": "live", "tag": "Eq8", "native": EQ}


class Motion(host.Hosted):
    """A device with a motion of its own that begins when it starts to run (a reverb's modulation)."""

    def run(self, audio: Any, *, frames: int, tempo: float, start_beat: float, notes: Sequence[Any] = ()) -> np.ndarray:
        swing = 1.0 + 0.1 * np.sin(np.arange(frames) / 7001.0)
        return np.asarray(audio * swing, dtype=np.float32)


def _noise(seed: int, pauses: Sequence[tuple[float, float]] = ()) -> np.ndarray:
    audio = (np.random.default_rng(seed).standard_normal((2, FRAMES)) * 0.1).astype(np.float32)
    for begin, end in pauses:
        audio[:, int(begin * RATE) : int(end * RATE)] = 0.0
    return audio


def _job(folder: Path, name: str, devices: list[dict[str, Any]], audio: np.ndarray, **more: Any) -> dict[str, Any]:
    np.save(folder / f"{name}.in.npy", audio)
    return {
        "rate": RATE, "frames": FRAMES, "tempo": 120.0, "start_beat": 0.0, "notes": [], "keys": {}, "devices": devices,
        "input": str(folder / f"{name}.in.npy"), "blobs": str(folder), "output": str(folder / f"{name}.npy"), **more,
    }  # fmt: skip


def _before(job: dict[str, Any]) -> dict[str, Any]:
    return {"output": job["output"], "input": job["input"], "keys": {}, "notes": job["notes"]}


def test_the_stretch_that_differs_is_found_in_the_sound_and_in_the_notes() -> None:
    old = np.zeros((2, 1000), dtype=np.float32)
    new = old.copy()
    assert ranges.changed(old, new) is None
    new[1, 200], new[0, 699] = 0.5, 0.5
    assert ranges.changed(old, new) == (200, 700)
    notes = [[36, 0.0, 0.25, 100.0], [36, 1.0, 0.25, 100.0], [36, 2.0, 0.25, 100.0]]
    assert ranges.changed_notes(notes, notes, 120.0, RATE) is None
    first, last = ranges.changed_notes(notes, [notes[0], notes[2]], 120.0, RATE) or (0, 0)
    assert first == 22050 and last == 27564  # the note that is gone, from its start to its end
    assert ranges.union([None, (5, 9), (2, 6)]) == (2, 9) and ranges.union([None]) is None


def test_a_pause_is_half_a_second_of_silence_in_all_that_is_heard() -> None:
    a, b = _noise(1, [(4.0, 6.0)]), _noise(2, [(5.0, 9.0)])
    quiet = ranges.pauses([a, None, b], RATE)
    block = ranges.BLOCK
    assert not quiet[: 5 * RATE // block].any()  # one of the two still sounds until 5 s
    assert quiet[5 * RATE // block + 1] and not quiet[int(5.6 * RATE) // block]  # under half a second is left
    assert ranges.pause_before(quiet, 8 * RATE) == int(np.flatnonzero(quiet)[-1]) * block
    assert ranges.pause_before(quiet, 3 * RATE) is None


def test_a_chain_runs_only_the_changed_stretch_and_is_the_whole_run_again(tmp_path: Path) -> None:
    devices = [_eq(), _eq()]
    old_in = _noise(3)
    new_in = old_in.copy()
    new_in[:, 9 * RATE : 10 * RATE] *= 0.5
    was = _job(tmp_path, "old", devices, old_in)
    host.run_chain(was)
    whole = _job(tmp_path, "whole", devices, new_in)
    host.run_chain(whole)
    job = _job(tmp_path, "new", devices, new_in, before=[_before(was)], steady=None)
    answer = host.run_chain(job)
    piece = answer["range"]
    assert answer["steady"]["sound"] and piece["tries"] == 1 and not answer["devices"]
    assert 6 * RATE < piece["first"] < 9 * RATE and 10 * RATE < piece["last"] < 13 * RATE  # run-in and tail
    made, full, old = np.load(tmp_path / "new.npy"), np.load(tmp_path / "whole.npy"), np.load(tmp_path / "old.npy")
    assert np.abs(made - full).max() < ranges.MATCH
    assert (made[:, : piece["first"]] == old[:, : piece["first"]]).all()
    assert (made[:, piece["last"] :] == old[:, piece["last"] :]).all()
    # The same input under another name: the old sound as it is, nothing run.
    same = host.run_chain(_job(tmp_path, "same", devices, old_in, before=[_before(was)], steady=answer["steady"]))
    assert same["range"]["last"] == 0 and (np.load(tmp_path / "same.npy") == old).all()


def test_a_change_that_is_most_of_the_song_runs_the_whole_chain(tmp_path: Path) -> None:
    devices = [_eq()]
    was = _job(tmp_path, "old", devices, _noise(4))
    host.run_chain(was)
    answer = host.run_chain(_job(tmp_path, "new", devices, _noise(5), before=[_before(was)], steady=None))
    assert "range" not in answer and len(answer["devices"]) == 1 and "steady" not in answer


def test_a_device_with_a_motion_of_its_own_is_only_run_from_the_song_s_start(tmp_path: Path) -> None:
    devices = [{"name": "Reverb", "kind": "vst3"}]
    opened: list[host.Hosted] = [Motion()]
    old_in = _noise(6, [(3.0, 20.0)])  # sound for three seconds, then a pause, then (in the new one) a hit
    new_in = old_in.copy()
    new_in[:, int(1.0 * RATE) : int(1.5 * RATE)] *= 0.5
    was = _job(tmp_path, "old", devices, old_in)
    host.run_chain(was, opened)
    whole = _job(tmp_path, "whole", devices, new_in)
    host.run_chain(whole, opened)
    opened_anew = []
    made, found = ranges.again(
        {**_job(tmp_path, "new", devices, new_in), "before": [_before(was)], "steady": None},
        opened,
        lambda: opened_anew.append(1),
    )
    assert found["steady"]["sound"] is False and found["steady"]["pause"] is None  # no pause followed by sound
    assert opened_anew  # asking it ran the plug-ins: the piece that counts gets them fresh
    assert made is not None and found["range"]["first"] == 0  # the whole run, stopped early
    assert np.abs(made - np.load(tmp_path / "whole.npy")).max() < ranges.MATCH
    # A change far from the start: the piece from the start would be most of the song, so the whole is run.
    late = old_in.copy()
    late[:, 15 * RATE : 16 * RATE] = 0.1
    made, found = ranges.again(
        {**_job(tmp_path, "late", devices, late), "before": [_before(was)], "steady": found["steady"]},
        opened,
        lambda: None,
    )
    assert made is None


def test_a_join_in_a_pause_proves_nothing_so_the_tail_goes_on_to_the_next_sound(tmp_path: Path) -> None:
    devices = [_eq()]
    old_in = _noise(7, [(4.0, 8.0), (9.0, 19.0)])
    new_in = old_in.copy()
    new_in[:, int(3.0 * RATE) : int(3.5 * RATE)] *= 0.5
    was = _job(tmp_path, "old", devices, old_in)
    host.run_chain(was)
    answer = host.run_chain(_job(tmp_path, "new", devices, new_in, before=[_before(was)], steady=None))
    assert 8 * RATE < answer["range"]["last"] < 9 * RATE and answer["range"]["tries"] == 2  # on to the sound at 8 s
    # A pause longer than FORGET_S: the join in it is taken as it is.
    later = old_in.copy()
    later[:, int(8.2 * RATE) : int(8.6 * RATE)] *= 0.5
    answer = host.run_chain(_job(tmp_path, "later", devices, later, before=[_before(was)], steady=answer["steady"]))
    assert answer["range"]["last"] < 12 * RATE and answer["range"]["tries"] == 1


@pytest.fixture
def project(tmp_path: Path) -> Project:
    file = tmp_path / "noise.wav"
    sf.write(file, _noise(8)[:, : 2 * RATE].T, RATE, subtype="FLOAT")
    clips = [
        {"kind": "audio", "file": str(file), "start": 4.0 * n, "end": 4.0 * n + 4.0, "from_s": 0.0, "to_s": 2.0,
         "gain": 1.0, "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True, "warped": False}
        for n in range(10)
    ]  # fmt: skip
    eq = {
        "index": 0,
        "kind": "live",
        "name": "EQ",
        "tag": "Eq8",
        "on": True,
        "automated": False,
        "xml": "x",
        "native": EQ,
    }
    common = {"group": -1, "volume": 1.0, "pan": 0.0, "on": True, "sends": [], "flags": []}
    p = Project.new(tmp_path / "proj", "song", 120.0)
    p.data["tracks"] = [
        {"id": 1, "name": "a", "kind": "audio", "out": "main", "clips": clips, "devices": [eq], "xml": "1", **common},
        {
            "id": MAIN_ID,
            "name": "Main",
            "kind": "main",
            "out": "none",
            "clips": [],
            "devices": [],
            "xml": "0",
            **common,
        },
    ]
    p.save()
    return p


def test_a_render_after_an_edit_runs_the_chain_over_the_edit_only(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan.use_trust(None)
    monkeypatch.setattr(render, "arithmetic", lambda _job: False)  # the EQ as a plug-in chain: in a worker process
    lines: list[str] = []
    first = Render(project, whole=True, ranges=True, log=lines.append)
    done = first.run(["Main"])
    assert done["counts"]["ours"] == 1 and done["counts"]["ranged"] == 0
    cut = edits.apply(project, ["a: cut 20 22"])
    again = Render(cut, whole=True, ranges=True, log=lines.append)
    made = again.run(["Main"])
    assert made["counts"]["ranged"] == 1 and any("run again" in line for line in lines)
    joined = made["fingerprints"]["Main"]  # kept apart: no render takes it that did not ask for a stretch
    assert not made["exact"] and done["exact"] and not Render(cut, whole=True).have(joined)
    whole = Render(cut, whole=True, salt="whole", log=lines.append)  # nothing from the cache, every chain whole
    full = whole.run(["Main"])
    assert full["counts"]["ranged"] == 0
    a, _ = sf.read(made["files"]["Main"], dtype="float32")
    b, _ = sf.read(full["files"]["Main"], dtype="float32")
    assert np.abs(a - b).max() < ranges.MATCH and np.abs(b).max() > 0.01
    # Without being asked for it (a check against Live, a lab), a render runs every chain whole.
    other = edits.apply(project, ["a: cut 8 10"])
    plain = Render(other, whole=True, log=lines.append).run(["Main"])
    assert plain["counts"]["ranged"] == 0 and plain["counts"]["ours"] == 1
