"""zpkt.daw.first: the edited place, before the song."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import soundfile as sf

from tests.daw import toy
from zpkt.daw import drumrack, edits, first, host, keep, kept, memory, plan, render, workers
from zpkt.daw.model import MAIN_ID, Project, ProjectError, Simpler

RATE = 44100
LIKE = {"group": -1, "volume": 1.0, "pan": 0.0, "on": True, "sends": [], "flags": []}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    folders = [tmp_path_factory.mktemp(name) for name in ("effect", "instrument")]
    return toy.build(folders[0]), toy.build(folders[1], instrument=True)


@pytest.fixture
def song(built: tuple[Path, Path], tmp_path: Path) -> Project:
    """40 s: notes through an instrument and an effect, noise through two chains side by side, and a plug-in on Main."""
    effect, instrument = built
    project = Project.new(tmp_path / "song", "song", 120.0)
    blobs = project.dir / "blobs"
    noise = tmp_path / "noise.wav"
    sf.write(noise, np.random.default_rng(1).standard_normal((40 * RATE, 2)) * 0.1, RATE, subtype="FLOAT")
    audio = {"kind": "audio", "file": str(noise), "gain": 1.0, "pitch": 0, "fade_in": 0, "fade_out": 0, "plain": True,
             "warped": False, "loop": False}  # fmt: skip
    clips = [
        {**audio, "from_s": k * 8.0, "to_s": k * 8.0 + 8.0, "start": k * 16.0, "end": k * 16.0 + 16} for k in range(5)
    ]
    midi = {"kind": "midi", "start": 0.0, "end": 80.0, "loop_start": 0.0, "loop_end": 8.0, "start_rel": 0.0,
            "loop_on": True, "notes": [[60, 0.0, 1.0, 100], [64, 2.5, 3.0, 90]]}  # fmt: skip

    def plug(index: int, path: Path = effect, **how: Any) -> dict[str, Any]:
        return {
            **toy.device(path, blobs, **how),
            "index": index,
            "automated": False,
            "print": f"{path}{sorted(how.items())}",
        }

    rows = {"index": 0, "kind": "parallel", "name": "rows", "tag": "rows", "on": True, "automated": False, "xml": "rows",
            "print": "rows", "parallel": [[plug(0, feedback=0.3, delay=700)], [plug(0, delay=64)]]}  # fmt: skip
    project.data["tracks"] = [
        {**LIKE, "id": 1, "name": "keys", "kind": "midi", "out": "main", "clips": [midi], "xml": "1",
         "devices": [plug(0, instrument), plug(1, feedback=0.4, delay=900, motion=0.3)]},
        {**LIKE, "id": 2, "name": "noise", "kind": "audio", "out": "main", "clips": clips, "xml": "2", "devices": [rows]},
        {**LIKE, "id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "clips": [], "xml": "3",
         "devices": [plug(0, feedback=0.2, delay=300)]},
    ]  # fmt: skip
    return project


@pytest.fixture
def house(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[keep.House]:
    found = keep.House(2, book=tmp_path / "plugins.json")
    monkeypatch.setattr(workers, "hired", lambda size: keep.Crew(found, size))
    monkeypatch.setattr(keep, "_house", found)
    plan.use_trust(None)
    yield found
    found.close()


def quick(project: Project) -> render.Render:
    return render.Render(project, rate=RATE, whole=True, quick=True)


def whole(project: Project) -> np.ndarray:
    one = render.Render(project, rate=RATE, whole=True)
    return one.load(one.run()["fingerprints"]["Main"] or "")


def heard(
    house: keep.House, before: Project, after: Project, at: float | None = None
) -> tuple[first.First, np.ndarray]:
    where = first.place(before, after)
    assert where is not None
    one = quick(after)
    goal = one.post(after.track("Main"))
    assert goal is not None
    made = first.First(one, house, [goal], first.stretch(where, at), where.everywhere)
    sound = np.concatenate([piece[0] for piece in made.pieces()], axis=1)
    assert not one.have(goal) and not house._out
    return made, sound


def test_the_edited_place_sounds_as_it_will_in_the_song(song: Project, house: keep.House) -> None:
    quick(song).run()
    before, lines = song, list[str]()
    for line, at in (
        ("noise: cut 33 34", None),  # a place in the middle
        ("keys: cut 40 44", None),  # notes
        ("noise.volume=-3dB", 60.0),  # heard everywhere, and listened to at a place of its own
        ("noise: cut 34 34.5", None),  # near the first one, whose mark is there
    ):
        lines.append(line)
        after = edits.apply(song, lines)
        made, sound = heard(house, before, after, at)
        right = whole(after)[:, made.first : made.end]
        assert sound.shape == right.shape and np.abs(right).max() > 0.05
        assert (kept.apart_db(right, sound) or 0) < -100, line
        quick(after).run()  # from the cache, where `whole` put it: so the plug-ins hold the song as it was at first
        before = after


def test_a_plug_in_that_has_not_heard_the_song_starts_a_little_earlier(song: Project, house: keep.House) -> None:
    after = edits.apply(song, ["noise: cut 33 34", "keys.volume=-60dB"])  # what has a motion of its own is not heard
    made, sound = heard(house, song, after, 33.0)
    assert (kept.apart_db(whole(after)[:, made.first : made.end], sound) or 0) < -45


def test_a_mark_is_left_where_the_edit_began(song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch) -> None:
    device = song.track("Main")["devices"][0]
    sound = np.random.default_rng(1).standard_normal((2, 20 * RATE)).astype(np.float32) * np.float32(0.1)
    seat = kept.Seat(device, song.dir / "blobs", RATE, 1, None)
    try:
        delay = seat.fx.delay
        seat.shape(({"total": sound.shape[1], "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
        assert seat.song is not None
        seat.song.input[:] = sound
        asked = {"events": [], "moves": [], "lag": 0}
        seat.run({**asked, "changed": (0, sound.shape[1])})
        old, at = seat.song.old.copy(), 13 * RATE
        for value in (0.0, 0.2, 0.3):
            tried = sound.copy()
            tried[:, at:] = value
            begin, until = 12 * RATE // 512 * 512, 14 * RATE // 512 * 512
            told = list[dict[str, Any]]()
            start = seat._start
            with monkeypatch.context() as patch:
                patch.setattr(seat, "_start", lambda *a, start=start, told=told: (told.append(a[2]), start(*a)))
                got = seat.listen(
                    {
                        **asked,
                        "begin": begin,
                        "heed": begin,
                        "until": until,
                        "piece": tried[:, begin:until],
                        "settle": False,
                    }
                )
            seat.hush()
            assert got is not None and told[0]["from_mark"]
            with host.open_device(device, song.dir / "blobs", RATE) as fresh:
                right = fresh.run(tried, frames=tried.shape[1], tempo=120.0, start_beat=0.0)
            assert np.abs(got[:, delay:] - right[:, begin : until - delay]).max() < 1e-6
            assert at // 512 * 512 in seat.marks and np.array_equal(seat.song.old, old)
        assert told[0]["first"] == at // 512 * 512  # the second listen on starts right there
        assert len(seat.hot) == 1
    finally:
        seat.close()


@pytest.mark.parametrize(
    ("before", "after", "found"),
    [
        ([], ["noise: cut 20 21"], (20, 21, False)),
        ([], ["noise: cut 15 17"], (15, 17, False)),
        ([], ["keys: cut 8 9"], (8, 9, False)),  # the note of the loop's second round
        (["noise: cut 20 21"], ["noise: cut 20 21", "noise: copy 0 1 to 40"], (40, 41, False)),
        (["noise.volume=-3dB"], ["noise.volume=-3dB"], None),
        ([], ["keys.volume=-3dB"], (0, 80, True)),
        ([], ["noise.volume@ 0:0dB 24:0dB 24:-6dB"], (24, 80, False)),
        ([], ["noise.volume@ 0:0dB 24:0dB 24:-6dB 28:-6dB 28:0dB"], (24, 28, False)),  # it stood at 0 dB before
        ([], ["noise.volume@ 0:-1dB"], (0, 80, False)),
        (["noise.volume@ 0:0dB 24:0dB 24:-6dB"], ["noise.volume@ 0:0dB 24:0dB 24:-6dB 40:-6dB 48:0dB"], (40, 80, False)),
    ],
)  # fmt: skip
def test_where_an_edit_is(
    song: Project, before: list[str], after: list[str], found: tuple[float, float, bool] | None
) -> None:
    where = first.place(edits.apply(song, before), edits.apply(song, after))
    assert (where and (where.begin, where.end, where.everywhere)) == found


def test_what_is_listened_to_starts_a_bar_before_the_edit() -> None:
    assert first.stretch(first.Place(33.0, 34.0)) == (28.0, 33.0, 38.0)
    assert first.stretch(first.Place(2.0, 70.0)) == (0.0, 2.0, 22.0)  # of a long edit the first four bars
    assert first.stretch(first.Place(0.0, 80.0, everywhere=True), 50.0) == (44.0, 50.0, 62.0)
    assert first.stretch(first.Place(0.0, 80.0, everywhere=True), 50.0, 76.0) == (
        44.0,
        50.0,
        76.0,
    )  # somebody hears all of it
    assert first.stretch(first.Place(33.0, 34.0), None, 400.0) == (28.0, 33.0, 60.0)  # eight bars at most


def test_a_hit_that_rings_when_the_stretch_begins_is_heard(tmp_path: Path) -> None:
    file = tmp_path / "hit.wav"
    sf.write(file, np.random.default_rng(1).standard_normal((RATE, 2)) * 0.1, RATE, subtype="FLOAT")
    pad = cast(Simpler, {"file": str(file), "start": 0, "end": RATE - 1, "snap": False, "fade_out_ms": 1.0, "transpose": 0,
                         "root": 60, "volume_db": 0.0, "velocity": 0.5})  # fmt: skip
    notes = [[60, 0.0, 1.0, 100], [60, 3.0, 1.0, 100]]
    song = drumrack.simpler(pad, notes, 4 * RATE, 120.0, RATE)
    later = drumrack.simpler(pad, [[p, at - 0.5, long, v] for p, at, long, v in notes], 3 * RATE, 120.0, RATE)
    assert np.array_equal(song[:, RATE // 4 : RATE // 4 + 3 * RATE], later)


def test_the_place_is_a_file_before_the_song_is_made(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    said, played = list[str](), list[Path]()
    monkeypatch.setattr(first, "_play", played.append)
    monkeypatch.setattr(first, "_last", {})
    assert first.hear(quick(song), house, ["Main"], said.append) == []  # nobody knows of an edit
    assert first.hear(quick(song), house, ["Main"], said.append, saved=song) == []
    quick(song).run()
    after = edits.apply(song, ["noise: cut 33 34"])
    (made,) = first.hear(quick(after), house, ["Main"], said.append, play=True)
    assert (made.name, made.begin, made.end) == ("Main", 28, 38) and played == [made.file]
    assert made.file == song.dir / "renders" / "Main_first.wav" and 0 < made.soon <= made.seconds
    sound, _rate = sf.read(made.file)
    assert (kept.apart_db(whole(after)[:, 14 * RATE : 18 * RATE], sound.T[:, : 4 * RATE]) or 0) < -100
    quieter = edits.apply(after, ["keys.volume=-3dB"])  # heard everywhere: listened to where the last edit was
    (again,) = first.hear(quick(quieter), house, ["Main"], said.append, apart=True)
    assert (again.begin, again.end) == (28, 45) and again.file != made.file
    asked = render.Render(edits.apply(after, ["keys.volume=-4dB"]), 40, 44, rate=RATE, whole=True, quick=True)
    (part,) = first.hear(asked, house, ["Main"], said.append)  # only bars that were asked for
    assert (part.begin, part.end) == (40, 44)
    outside = render.Render(
        edits.apply(after, ["keys.volume=-4dB", "noise: cut 60 61"]), 40, 44, whole=True, quick=True
    )
    assert first.hear(outside, house, ["Main"], said.append) == []
    assert ["goes on as before" in line for line in said] == [True]  # after the cut, and after no fader
    said.clear()
    monkeypatch.setattr(keep, "keepable", lambda _devices: False)
    assert first.hear(quick(edits.apply(after, ["keys.volume=-5dB"])), house, ["Main"], said.append) == []
    assert "does not come before the song: Main has a plug-in that cannot be kept open" in said[0]


def test_the_song_goes_on_as_before_after_a_cut(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first, "_last", {})
    monkeypatch.setattr(first, "off", set())
    quick(song).run()
    said, told, lines = list[str](), list[first.Heard](), list[str]()
    after = edits.apply(song, ["noise: cut 33 34"])
    one = quick(after)
    made = first.hear(one, house, ["Main"], said.append, saved=song, tell=told.append)
    assert told == made and len(one.joined) == 1 and "goes on as before" in said[-1]
    done = one.run()
    assert (done["counts"]["ours"], done["exact"]) == (0, False)  # it is there, and still to be proved
    got = np.array(one.load(done["fingerprints"]["Main"]))

    exact, prover = render.Render(after, rate=RATE, whole=True), keep.Prover()
    prover.prove(lambda: exact, lambda r: r.run(), lines.append, quick=one)
    prover.wait()
    assert {row["track"] for row in exact.proven} == {"keys", "noise", "Main"}
    assert "proved: 3 chains" in lines[0] and not first.off
    assert (kept.apart_db(exact.load(done["fingerprints"]["Main"]), got) or 0) < -100

    # What does not go on as before is played to the song's end: here a plug-in stays another for good.
    monkeypatch.setattr(kept.Listening, "goes_on", lambda _self, _long: False)
    third = edits.apply(after, ["noise: cut 40 41"])
    other = quick(third)
    first.hear(other, house, ["Main"], said.append)
    goal = other.post(other.project.track("Main"))
    assert other.joined == {goal} and goal is not None
    got = np.array(other.load(goal))
    ran = list[dict[str, Any]]()
    seat_run = kept.KeptPlugin.run
    with monkeypatch.context() as patch:
        patch.setattr(kept.KeptPlugin, "run", lambda fx, *a, **k: (seat_run(fx, *a, **k), ran.append(fx.last))[0])
        other.catch_up()
    assert {one["how"] for one in ran} == {"nothing changed"}  # what was played is held, and not played again
    assert (kept.apart_db(whole(third), got) or 0) < -100


def test_the_next_edit_does_not_wait_until_the_one_before_is_proved(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first, "_last", {})
    monkeypatch.setattr(first, "off", set())
    quick(song).run()
    said, ran, prover, before, lines = list[str](), list[str](), keep.Prover(), song, list[str]()
    seat_run = kept.KeptPlugin.run
    for cut in ("noise: cut 33 34", "keys: cut 40 41", "noise: cut 34.5 35", "keys: cut 40 43"):
        lines.append(cut)
        after = edits.apply(song, lines)
        one = quick(after)
        first.hear(one, house, ["Main"], said.append, before=before)
        assert "is there too" in said[-1]
        assert one.joined and one.joined == one.taken
        done = one.run()
        got = np.array(one.load(done["fingerprints"]["Main"]))
        with monkeypatch.context() as patch:
            patch.setattr(kept.KeptPlugin, "run", lambda fx, *a, **k: (ran.append(fx.name), seat_run(fx, *a, **k))[1])
            prover.prove(lambda state=after: render.Render(state, rate=RATE, whole=True), lambda r: r.run(), said.append,
                         quick=one)  # fmt: skip
            prover.make_way()
        assert not ran and (kept.apart_db(whole(after), got) or 0) < -100
        before = after
    assert all(fx.check(who=False).get("apart_db", -400) < -100 for fx in house._free)


def test_an_edit_after_silence_is_joined_too(song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(first, "_last", {})
    monkeypatch.setattr(first, "off", set())
    before, said = edits.apply(song, ["noise: cut 20 36", "keys: cut 20 36"]), list[str]()
    quick(before).run()
    after = edits.apply(song, ["noise: cut 20 37", "keys: cut 20 36"])
    first.hear(one := quick(after), house, ["Main"], said.append, before=before)
    assert "goes on as before" in said[-1] and len(one.joined) == 1
    (goal,) = one.joined
    assert (kept.apart_db(whole(after), np.array(one.load(goal))) or 0) < -100


def test_what_lies_between_two_edited_places_is_not_played(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first, "_last", {})
    monkeypatch.setattr(first, "off", set())
    quick(song).run()
    said, heard, listened, before = list[str](), list[first.Heard](), list[tuple[int, int]](), song
    listen = kept.KeptPlugin.listen
    # An instrument is not believed before it has shown that it comes back: the two places are played as one.
    ends = {"noise: cut 4 5; noise: cut 56 57": 2, "noise: cut 8 9; keys: cut 10 11; keys: cut 50 51": 1}
    for lines, places in ends.items():
        after = edits.apply(song, lines.split("; "))
        listened.clear()

        def noted(fx: kept.KeptPlugin, asked: dict[str, Any]) -> np.ndarray | None:
            if "begin" in asked:
                listened.append((int(asked["begin"]), int(asked["until"])))
            return listen(fx, asked)

        with monkeypatch.context() as patch:
            patch.setattr(kept.KeptPlugin, "listen", noted)
            first.hear(one := quick(after), house, ["Main"], said.append, before=before, tell=heard.append)
        assert ("goes on as before" in said[-1]) == (places == 2) and "is there too" in said[-1]
        assert one.joined and one.joined == one.taken
        assert len({begin // RATE for begin, _end in listened}) == places
        (goal,) = one.joined
        assert (kept.apart_db(whole(after), np.array(one.load(goal))) or 0) < -100
        one.run()
        one.catch_up()
        assert all(fx.check(who=False).get("apart_db", -400) < -100 for fx in house._free)
        before = after
    assert len(heard) == len(ends)


def test_a_song_that_was_joined_wrongly_is_the_last_one(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(first, "_last", {})
    monkeypatch.setattr(first, "off", set())
    quick(song).run()
    after, lines = edits.apply(song, ["noise: cut 33 34", "noise: cut 60 64"]), list[str]()
    with monkeypatch.context() as patch:
        patch.setattr(first, "place", lambda *_a: first.Place(33.0, 34.0))  # it misses the second cut
        first.hear(one := quick(after), house, ["Main"], lines.append, saved=song)
    assert one.joined
    one.run()
    prover = keep.Prover()
    prover.prove(lambda: render.Render(after, rate=RATE, whole=True), lambda r: r.run(), lines.append)
    prover.wait()
    assert any("corrected: the quick render was off in Main" in line for line in lines)
    assert first.off == {str(song.dir)}
    first.hear(two := quick(edits.apply(after, ["noise: cut 40 41"])), house, ["Main"], lines.append)
    assert not two.joined


def test_a_plug_in_that_ends_does_not_stop_the_song(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    said = list[str]()
    quick(song).run()
    monkeypatch.setattr(kept.KeptPlugin, "listen", lambda self, _asked: self.stop() or self._ask("listen", {}))
    first.hear(quick(edits.apply(song, ["noise: cut 33 34"])), house, ["Main"], said.append, at=33.0)
    assert "does not come before the song" in said[0] and not house._out
    monkeypatch.undo()
    assert np.abs(whole(edits.apply(song, ["noise: cut 33 34"]))).max() > 0.05


def test_every_plug_in_hears_the_song_while_nobody_waits(song: Project, house: keep.House) -> None:
    quick(song).run()
    house.rest(0.0)  # as after a new start: the song is in the cache, and no plug-in holds it
    assert not house._free
    exact = render.Render(song, rate=RATE, whole=True)
    exact.run()
    assert house.warm(exact, threading.Event()) == 3
    assert len(house._free) == 5 and all(fx.holds for fx in house._free) and not house._warming
    assert house.warm(exact, threading.Event()) == 0
    enough = threading.Event()
    enough.set()
    house.rest(0.0)
    assert house.warm(exact, enough) == 0 and not house._free


def test_an_edit_while_plug_ins_warm_up_gets_none_that_has_ended(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick(song).run()
    house.rest(0.0)
    exact, enough, playing = render.Render(song, rate=RATE, whole=True), threading.Event(), list[kept.KeptPlugin]()
    exact.run()

    def plays(self: kept.KeptPlugin, _audio: object, **_asked: object) -> np.ndarray:
        """Until it is stopped."""
        playing.append(self)
        while self.lives():
            time.sleep(0.01)
        raise host.HostError("its process ended")

    with monkeypatch.context() as patch:
        patch.setattr(kept.KeptPlugin, "run", plays)
        warming = threading.Thread(target=house.warm, args=(exact, enough))
        warming.start()
        until = time.monotonic() + 30
        while len(playing) < 3 and time.monotonic() < until:  # one of each chain
            time.sleep(0.01)
        enough.set()
        house.cool()
        warming.join(10)
    assert not warming.is_alive() and not any(fx.lives() for fx in playing)
    left = 5 - len(playing)  # those that waited for their turn
    assert left == len(house._free) > 0 and all(fx.lives() for fx in house._free)
    crashed = next(iter(house._free))
    crashed.stop()
    crashed._process.join(10)
    said, after = list[str](), edits.apply(song, ["noise: cut 33 34"])
    assert first.hear(quick(after), house, ["Main"], said.append, before=song), said
    assert crashed not in house._free


@pytest.fixture
def rack(song: Project, built: tuple[Path, Path], tmp_path: Path) -> Project:
    """The song with a Drum Rack of two pads for its notes. One of them is never hit."""
    file = tmp_path / "hit.wav"
    sf.write(file, np.random.default_rng(2).standard_normal((RATE // 2, 2)) * 0.1, RATE, subtype="FLOAT")
    pads = [
        {"name": str(note), "note": note, "plays": 60, "volume": 0.8, "simpler": {
            "file": str(file), "start": 0, "end": RATE // 2 - 1, "snap": False, "fade_out_ms": 1.0, "transpose": 0,
            "root": 60, "volume_db": 0.0, "velocity": 0.5,
        }, "devices": [{**toy.device(built[0], song.dir / "blobs", feedback=0.3, delay=300), "index": 0, "automated": False,
                       "print": "toy", "xml": song.put(b"<PluginDevice />")}]}
        for note in (60, 99)
    ]  # fmt: skip
    keys = song.track("keys")
    keys["devices"] = cast(Any, [{"kind": "live", "tag": "DrumGroupDevice", "name": "rack", "on": True, "index": 0,
                                  "xml": "4", "automated": False, "rack": {"pads": pads}, "print": "rack",
                                  "role": "instrument"}])  # fmt: skip
    return song


def test_a_drum_pad_that_is_never_hit_does_not_stop_the_song(rack: Project, house: keep.House) -> None:
    said = list[str]()
    quick(rack).run()
    after = edits.apply(rack, ["keys: cut 40 41"])
    first.hear(one := quick(after), house, ["Main"], said.append, before=rack)
    assert "goes on as before" in said[-1], said
    sound = one.load(one.post(after.track("Main")) or "")
    assert np.abs(sound - whole(after)).max() < 1e-4


def test_a_knob_on_a_drum_pad_is_turned(rack: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(host.PARAMS, "toy (vst2)", (0,))
    said, steady = list[str](), edits.apply(rack, ["keys/60/toy.param0@ 0:0.3"])
    quick(steady).run()
    after = edits.apply(rack, ["keys/60/toy.param0@ 0:0.3 40:0.3 40:0.8 44:0.8 44:0.3"])
    assert first.place(steady, after) == first.Place(40.0, 44.0)
    was = first.place(rack, steady)
    assert was is not None and was.everywhere
    first.hear(one := quick(after), house, ["Main"], said.append, before=steady)
    assert "goes on as before" in said[-1], said
    sound = one.load(one.post(after.track("Main")) or "")
    assert np.abs(sound - whole(after)).max() < 1e-4 < np.abs(sound - whole(steady)).max()
    assert after.track("keys")["devices"][0]["drawn"] == ["60/toy param0"]
    assert rack.track("keys")["devices"][0]["print"] == "rack"
    with pytest.raises(ProjectError, match="0 rack, 60/toy, 99/toy"):  # which of the two pads?
        edits.apply(rack, ["keys/toy.param0@ 0:0.3"])


def test_only_what_memory_is_there_for_is_opened_ahead(
    song: Project, house: keep.House, monkeypatch: pytest.MonkeyPatch
) -> None:
    exact = render.Render(song, rate=RATE, whole=True)
    exact.run()
    house.rest(0.0)
    each = keep.SEAT_B + 16 * exact.frames
    monkeypatch.setattr(memory, "total", lambda: 0)
    monkeypatch.setattr(memory, "unused", lambda _fresh=0.0: 3 * each)
    assert 0 < house.warm(exact, threading.Event()) < 3
    assert 0 < len(house._free) <= 3 and len(house._free) + house.left_out == 5
    marks = {fx: fx.thin(1000) for fx in house._free}
    monkeypatch.setattr(memory, "total", lambda: 1000 * each)
    assert 0 < house.ease() < sum(marks.values()) or max(marks.values()) <= keep.LEAST
    one = quick(edits.apply(song, ["noise: cut 33 34"]))
    sound = np.array(one.load(one.run()["fingerprints"]["Main"] or ""))
    assert np.abs(sound - whole(one.project)).max() < 1e-4


def test_it_warms_up_with_the_last_render(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ran = list[list[str]]()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(keep, "_last", lambda: tmp_path / "last.json")
    keep._again(ran.append)
    assert ran == []
    (tmp_path / "last.json").write_text(json.dumps({"cwd": str(tmp_path), "argv": ["render", "song", "--play"]}))
    keep._again(ran.append)
    assert ran == [["render", "song"]]
