"""zpkt.daw.kept: a plug-in kept open renders only what an edit changed, and it is the same sound."""

from __future__ import annotations

import json
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import numpy as np
import pytest

from tests.daw import toy
from zpkt.daw import host, kept, vst2
from zpkt.daw.model import Device, Move

RATE, TEMPO, SONG_S = 44100, 120.0, 40


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return toy.build(tmp_path_factory.mktemp("kept"))


@pytest.fixture(scope="module")
def instrument(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return toy.build(tmp_path_factory.mktemp("kept-notes"), instrument=True)


Keep = Callable[[Device], kept.KeptPlugin]


@pytest.fixture
def keep(tmp_path: Path) -> Iterator[Keep]:
    """Opens plug-ins that are kept until the test ends."""
    opened: list[kept.KeptPlugin] = []

    def open_one(device: Device) -> kept.KeptPlugin:
        opened.append(kept.KeptPlugin(device, tmp_path, RATE, cores=3, book=tmp_path / "plugins.json"))
        return opened[-1]

    yield open_one
    for fx in opened:
        fx.close()


def song() -> np.ndarray:
    noise = np.random.default_rng(1).standard_normal((2, SONG_S * RATE)).astype(np.float32)
    return noise * np.float32(0.1)


def line() -> list[host.Note]:
    """Eighth notes, a silence between them."""
    return [[48 + 5 * k % 24, k / 2, 0.4, 100] for k in range(SONG_S * 4)]


def play(fx: host.Hosted, sound: np.ndarray | None, notes: list[host.Note] | None = None) -> np.ndarray:
    return fx.run(sound, frames=SONG_S * RATE, tempo=TEMPO, start_beat=0.0, notes=notes or ())


def apart(fx: kept.KeptPlugin, device: Device, folder: Path, *what: Any) -> float:
    """The kept plug-in's render against that of one opened for it, in dB."""
    with host.open_device(device, folder, RATE) as fresh:
        found = kept.apart_db(play(fresh, *what), play(fx, *what))
    assert found is not None
    return found


def test_only_what_changed_is_rendered(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.5, delay=3000)
    fx, sound = keep(device), song()
    assert apart(fx, device, tmp_path, sound) < -90
    assert fx.last["stretches"] == 3
    edited = sound.copy()
    edited[:, 20 * RATE : 21 * RATE] *= 0.5
    assert apart(fx, device, tmp_path, edited) < -90
    assert fx.last["how"] == "from marks"
    assert 15 * RATE <= fx.last["from"] <= 20 * RATE and fx.last["to"] <= 25 * RATE
    assert apart(fx, device, tmp_path, edited) < -90
    assert fx.last["how"] == "nothing changed"
    assert apart(fx, device, tmp_path, edited * np.float32(0.5)) < -90
    assert fx.last["stretches"] == 3


def test_a_motion_that_runs_from_the_start_is_right_everywhere(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, motion=0.5, delay=2000)
    fx, sound = keep(device), song()
    assert apart(fx, device, tmp_path, sound) < -90
    assert (fx.last["cut"], fx.last["stretches"]) == (2, 1)  # tried, and it was not the same sound
    assert not kept.noted(tmp_path / "plugins.json")[kept.known_as(device)]["jumps"]
    assert apart(fx, device, tmp_path, sound * np.float32(0.5)) < -90
    assert fx.last["stretches"] == 3  # from marks, where its motion stands right


def test_a_plug_in_that_forgets_only_in_a_pause_is_started_in_one(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, motion=0.5, delay=2000, sleeps=True)
    fx, sound = keep(device), song()
    for second in range(4, SONG_S, 6):
        sound[:, second * RATE : (second + 1) * RATE] = 0
    assert apart(fx, device, tmp_path, sound) < -90
    assert fx.last["stretches"] == 3
    edited = sound.copy()
    edited[:, 17 * RATE : 18 * RATE] = 0
    assert apart(fx, device, tmp_path, edited) < -90
    assert fx.last["to"] < 27 * RATE  # the next pause ends at 23 s


@pytest.mark.parametrize("motion", [0.0, 0.5])
def test_a_long_silence_is_not_played(built: Path, tmp_path: Path, keep: Keep, motion: float) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, motion=motion, delay=2000)
    fx, sound = keep(device), song()
    sound[:, 6 * RATE : 26 * RATE] = 0
    sound[:, 31 * RATE :] = 0
    assert apart(fx, device, tmp_path, sound) < -90
    louder = sound * np.float32(0.5)
    assert apart(fx, device, tmp_path, louder) < -90
    # One stretch plays the first part and one the second, from a mark in the silence; the song's end is silent too.
    assert fx.last["to"] - fx.last["from"] - fx.last["rested"] < 24 * RATE  # 40 s long, of which 11 s sound
    edited = louder.copy()
    edited[:, 28 * RATE : 29 * RATE] = 0
    assert apart(fx, device, tmp_path, edited) < -90
    assert fx.last["from"] > 15 * RATE  # the marks in the silence are still good
    filled = edited.copy()
    filled[:, 14 * RATE : 15 * RATE] = song()[:, 14 * RATE : 15 * RATE]
    assert apart(fx, device, tmp_path, filled) < -90
    assert apart(fx, device, tmp_path, filled * np.float32(0.7)) < -90
    assert apart(fx, device, tmp_path, louder) < -90  # what sounds in the old song there is not left in it
    shorter = louder.copy()
    shorter[:, 7 * RATE :] = 0  # the second part is gone, and so is its sound
    assert apart(fx, device, tmp_path, shorter * np.float32(0.7)) < -90
    assert fx.last["rested"] > 25 * RATE and not play(fx, shorter * np.float32(0.7))[:, 12 * RATE :].any()
    assert apart(fx, device, tmp_path, sound) < -90
    assert apart(fx, device, tmp_path, louder) < -90


@pytest.mark.parametrize("exacting", [False, True])
def test_a_knob_for_the_whole_song_spares_the_silence_too(
    built: Path, tmp_path: Path, keep: Keep, exacting: bool
) -> None:
    device = toy.device(built, tmp_path, feedback=0.2, motion=0.5, delay=2000)
    fx, sound = keep(device), song()
    fx.exacting = exacting
    sound[:, 6 * RATE : 26 * RATE] = 0
    sound[:, 31 * RATE :] = 0
    for value in (0.5, 0.4, 0.3):
        moves = knob(0, [0, value])
        with host.open_device({**device, "moves": moves}, tmp_path, RATE) as fresh:
            fresh.moves, fx.moves = moves, moves
            assert (kept.apart_db(play(fresh, sound), play(fx, sound)) or 0) < -90
    assert fx.last["to"] - fx.last["from"] - fx.last["rested"] < 24 * RATE  # 40 s long, of which 11 s sound


def test_a_silence_with_an_echo_in_it_is_played(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.97, delay=30000)
    fx, sound = keep(device), song()
    sound[:, 6 * RATE : 26 * RATE] = 0
    assert apart(fx, device, tmp_path, sound) < -90
    assert apart(fx, device, tmp_path, sound * np.float32(0.5)) < -90
    assert not fx.last["rested"]


def test_a_change_of_the_last_bit_is_none(built: Path, tmp_path: Path, keep: Keep) -> None:
    fx, sound = keep(toy.device(built, tmp_path, feedback=0.3, delay=2000)), song()
    first = play(fx, sound)
    assert np.array_equal(play(fx, sound + np.float32(5e-8)), first)
    assert fx.last["how"] == "nothing changed"


def test_what_it_holds_is_checked_against_a_render_in_one_piece(built: Path, tmp_path: Path, keep: Keep) -> None:
    fx, sound = keep(toy.device(built, tmp_path, feedback=0.3, delay=2000)), song()
    assert fx.check() == {}  # nothing is held yet
    play(fx, sound)
    found = fx.check()
    assert found["apart_db"] < -100 and -150 < found["rounding_db"] < -90
    held = kept._stereo_in(fx._blocks[1], fx._blocks[1].size // 8)
    held[:, 12 * RATE : 13 * RATE] += np.float32(0.01)
    found = fx.check()
    assert found["worst_s"] in (12.0, 12.5) and found["apart_db"] > -60
    assert (
        found["at_fault"] and found["repeat_db"] < -100 and found["copy_db"] < -100
    )  # neither the plug-in nor its copies: what is held
    del held


def knob(param: int, *points: list[float]) -> list[Move]:
    return [{"path": None, "events": list(points), "step": False, "param": param, "range": [0.0, 1.0]}]


@pytest.mark.parametrize("lag", [0, 700])  # with a delay before it, its first block is a short one
def test_a_knob_is_turned_on_the_open_plug_in(built: Path, tmp_path: Path, keep: Keep, lag: int) -> None:
    device = toy.device(built, tmp_path, feedback=0.2, motion=0.5, delay=2000)  # its motion runs from the start
    fx, sound = keep(device), song()

    def turn(moves: list[Move]) -> dict[str, Any]:
        with host.open_device({**device, "moves": moves}, tmp_path, RATE) as fresh:
            fresh.lag, fx.lag, fx.moves = lag, lag, moves
            assert (kept.apart_db(play(fresh, sound), play(fx, sound)) or 0) < -90
        return fx.last

    turn([])
    assert turn(knob(0, [0, 0.5]))["from"] == 0
    assert turn(knob(0, [0, 0.4]))["stretches"] == 3  # from the marks of before, where its motion stands right
    drawn = turn(knob(0, [0, 0.4], [40, 0.4], [40, 0.1], [44, 0.1], [44, 0.4]))  # beats 40 to 44 are 20 to 22 s
    assert 15 * RATE <= drawn["from"] <= 20 * RATE and drawn["to"] <= 26 * RATE
    shorter = turn(knob(0, [0, 0.4], [40, 0.4], [40, 0.1], [42, 0.1], [42, 0.4]))
    assert 15 * RATE <= shorter["from"] <= 21 * RATE and shorter["to"] <= 25 * RATE
    assert turn(knob(0, [0, 0.4], [40, 0.4], [40, 0.1], [42, 0.1], [42, 0.4]))["how"] == "nothing changed"
    gone = turn([])  # a copy that has heard the envelope gets the saved value back
    assert gone["stretches"] == 3 or lag  # behind a delay its blocks lie elsewhere now, and no copy is of use


def test_a_parameter_stands_right_when_a_copy_goes_on() -> None:
    before, after = [(0, 1, 0.5), (0, 2, 0.1), (100, 1, 0.7)], [(0, 1, 0.5), (200, 1, 0.9)]
    now = kept.turned(after, before, 150, {1: 0.0, 2: 0.3})
    assert now == [(0, 1, 0.5), (150, 1, 0.5), (150, 2, 0.3), (200, 1, 0.9)]
    assert kept.told(now, 151) == {1: 0.5, 2: 0.3}
    assert kept.moved(after, before, 1000) == (0, 1000)  # the second parameter is not moved any more
    assert kept.moved(after, [(0, 1, 0.5)], 1000) == (200, 1000)
    assert kept.moved([(0, 1, 0.5), (100, 1, 0.7), (300, 1, 0.5)], [(0, 1, 0.5)], 1000) == (100, 300)
    assert kept.moved(after, after, 1000) is None


def test_what_sounds_as_before_keeps_its_samples() -> None:
    old = song()[:, :4096]
    new = np.stack([old, old]) + np.float32(1e-9)
    new[1, :, 2100:2200] += np.float32(0.1)
    held = SimpleNamespace(old=old, new=new, seam=512)
    begin, end = kept.Seat._news(cast(Any, held), [(0, 0, 0, 1500), (1, 1, 1500, 4096)], 0, 4096)
    assert (begin, end) == (2048, 2560)


def test_a_plug_in_that_cannot_be_copied_renders_in_one_piece(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, delay=2000, alone=1.0)
    fx, sound = keep(device), song()
    assert apart(fx, device, tmp_path, sound) < -90
    assert fx.last["how"] == "in one piece" and "ended" in fx.last["forks"]
    assert apart(fx, device, tmp_path, sound * np.float32(0.5)) < -90
    assert fx.last["how"] == "in one piece" and "forks" not in fx.last


def test_a_copy_that_sounds_different_is_found_out_at_the_first_render(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, delay=2000, alone=0.25)
    fx, sound = keep(device), song()
    assert apart(fx, device, tmp_path, sound) < -90
    assert fx.last["how"] == "in one piece" and "different" in fx.last["forks"]
    assert kept.noted(tmp_path / "plugins.json")[kept.known_as(device)]["copies"] is False
    assert apart(fx, device, tmp_path, sound * np.float32(0.5)) < -90
    assert "forks" not in fx.last  # no copy is tried again


def test_an_instrument_plays_on_until_it_has_shown_that_it_may_stop(
    instrument: Path, tmp_path: Path, keep: Keep
) -> None:
    device = toy.device(instrument, tmp_path)
    fx, notes = keep(device), line()
    assert apart(fx, device, tmp_path, None, notes) < -90
    assert fx.last["stretches"] == 1
    ends = []
    for k in range(kept.PROOFS + 1):
        notes = [n for n in notes if n[1] != 20 + k]  # one note fewer each time, at 10 s
        assert apart(fx, device, tmp_path, None, notes) < -90
        assert fx.last["from"] == 8 * RATE // kept.BLOCK * kept.BLOCK
        ends.append(fx.last["to"])
    assert ends[: kept.PROOFS] == [SONG_S * RATE] * kept.PROOFS
    assert ends[-1] < 25 * RATE


def test_an_instrument_whose_voices_remember_always_plays_to_the_end(
    instrument: Path, tmp_path: Path, keep: Keep
) -> None:
    device = toy.device(instrument, tmp_path, motion=0.2)
    fx, notes = keep(device), line()
    assert apart(fx, device, tmp_path, None, notes) < -90
    for k in range(kept.PROOFS + 1):
        notes = [n for n in notes if n[1] != 20 + k]
        assert apart(fx, device, tmp_path, None, notes) < -90
        assert fx.last["to"] == SONG_S * RATE


def test_a_long_note_is_struck_once_however_often_the_song_is_edited(
    instrument: Path, tmp_path: Path, keep: Keep
) -> None:
    device = toy.device(instrument, tmp_path)
    fx = keep(device)
    notes: list[host.Note] = [[36, 1, 70, 100], [60, 20, 1, 100], [62, 40, 1, 100], [64, 56, 1, 100]]  # beats
    assert apart(fx, device, tmp_path, None, notes) < -90
    while len(notes) > 1:  # one short note fewer each time: at 10, 20 and 28 s, from a mark that the last edit left
        del notes[1]
        assert apart(fx, device, tmp_path, None, notes) < -90
        assert fx.last["how"] == "from marks"


def test_the_lowest_note_reaches_a_vst2_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    fx, sent = object.__new__(vst2.Vst2), []

    def call(_opcode: int, ptr: Any) -> None:
        event = ptr._obj.events[0].contents
        sent.append((event.deltaFrames, bytes(event.midiData)))

    monkeypatch.setattr(fx, "_call", call)
    fx._send([(7, bytes([0x90, 0, 100]))])
    assert sent == [(7, bytes([0x90, 0, 100, 0]))]


def test_a_note_across_the_place_where_it_starts_is_begun_or_ended() -> None:
    on, off = bytes([0x90, 60, 100]), bytes([0x80, 60, 64])
    other = bytes([0x90, 64, 90])
    assert kept.joined([(10, on), (90, off)], [], 50) == [(50, on), (90, off)]
    assert kept.joined([(10, other), (90, other)], [(10, on), (90, off)], 50) == [(50, off), (50, other), (90, other)]
    assert kept.changed([(10, on), (90, off)], [(10, on), (80, off)]) == (80, 90)


def test_nothing_is_left_when_it_is_closed(built: Path, tmp_path: Path) -> None:
    mine = shutil.copy(built, tmp_path / "mine.so")
    fx = kept.KeptPlugin(toy.device(Path(mine), tmp_path), tmp_path, RATE, cores=2)
    play(fx, song())
    names = list(fx._names)
    fx.close()
    assert not [p for p in Path("/proc").glob("[0-9]*/maps") if str(mine) in _read(p)]
    assert not [name for name in names if (Path("/dev/shm") / name.lstrip("/")).exists()]


def test_who_stops_a_plug_in_that_plays_does_not_wait_for_ever(built: Path, tmp_path: Path) -> None:
    fx = kept.KeptPlugin(toy.device(built, tmp_path, feedback=0.5, delay=3000), tmp_path, RATE, cores=2)
    sound, said = np.tile(song(), 12), list[Exception]()

    def plays() -> None:
        try:
            fx.run(sound, frames=sound.shape[1], tempo=TEMPO, start_beat=0.0)
        except host.HostError as exc:
            said.append(exc)

    fx.wait()
    playing = threading.Thread(target=plays, daemon=True)
    playing.start()
    while not fx._names:
        time.sleep(0.01)
    folder = Path(f"/proc/{fx._process.pid}/task/{fx._process.pid}/children")
    while len(folder.read_text().split()) < 2:  # until it has copies at work
        time.sleep(0.001)
    time.sleep(0.05)
    fx.stop()
    playing.join(5)
    assert said and fx.broken
    fx.close()


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:  # that process has ended
        return ""


def test_what_was_learned_outlives_a_torn_file(tmp_path: Path) -> None:
    book = tmp_path / "plugins.json"
    book.write_text("{")
    assert kept.noted(book) == {}
    kept.note(book, "one", jumps=False)
    kept.note(book, "one", meets=1.5)
    assert json.loads(book.read_text()) == {"one": {"jumps": False, "meets": 1.5, "rules": kept.RULES}}
    assert kept.noted(book)["one"]["meets"] == 1.5
    book.write_text(json.dumps({"one": {"jumps": False, "rules": kept.RULES - 1}}))
    assert kept.noted(book) == {}  # learned by other rules


def test_other_settings_say_how_fast_it_is_and_nothing_of_its_sound(tmp_path: Path) -> None:
    book = tmp_path / "plugins.json"
    kept.note(book, "one (vst2) aa", copies=True, jumps=False, meets=1.5, pace=40.0, proofs=3)
    kept.note(book, "one (vst3) bb", copies=True, jumps=True, meets=9.0, pace=90.0, proofs=3)
    kept.note(book, "one (vst2) cc", copies=True)
    assert kept.alike(book, "one (vst2) dd") == {"meets": 1.5, "pace": 40.0}
    assert kept.alike(book, "two (vst2) dd") == {}


def test_a_piece_of_the_output_is_silenced_as_the_whole_is() -> None:
    draw = np.random.default_rng(3)
    size, delay = host.SILENCE_BLOCK, 700
    loud = np.repeat(draw.random(43) < 0.4, size)
    before, after = (np.where(loud, 0.5, 1e-6) * draw.standard_normal((2, 43 * size)) for _ in range(2))
    for first, last in ((0, 5000), (9000, 9001), (12345, 16000), (20000, 43 * size)):
        made = before.copy()
        made[:, first:last] = after[:, first:last]
        quiet = np.zeros(43, dtype=bool)
        assert np.array_equal(kept._pass_on(before, quiet, 0, 43 * size, delay), host.live_silence(before)[:, delay:])
        assert np.array_equal(kept._pass_on(made, quiet, first, last, delay), host.live_silence(made)[:, delay:])


def test_a_plug_in_that_makes_much_of_the_last_bit_is_not_at_fault(
    built: Path, tmp_path: Path, keep: Keep, monkeypatch: pytest.MonkeyPatch
) -> None:
    seat = kept.Seat(toy.device(built, tmp_path, feedback=0.3, delay=2000), tmp_path, RATE, 1, None)
    try:
        sound = song()
        seat.shape(({"total": sound.shape[1], "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
        assert seat.song is not None
        seat.song.input[:] = sound
        seat.run({"events": [], "moves": [], "lag": 0, "changed": (0, sound.shape[1])})
        seat.song.old[:, RATE : 2 * RATE] += np.float32(1e-3)
        with monkeypatch.context() as patch:
            patch.setattr(seat, "_of_nothing", lambda *_a: {"rounding_db": -20.0, "rounding_s": 1.0})
            found = seat.check(who=False)
        assert found["apart_db"] > -90 and not found["at_fault"] and seat.song is not None and seat.proofs >= 0
        assert seat.check(who=False)["at_fault"] and seat.song is None and seat.proofs == -1
    finally:
        seat.close()


def test_the_last_bits_of_a_first_listen_are_no_edit(built: Path, tmp_path: Path) -> None:
    seat = kept.Seat(toy.device(built, tmp_path, feedback=0.3, delay=2000), tmp_path, RATE, 1, None)
    try:
        sound, begin, until = song(), 4 * RATE // 512 * 512, 9 * RATE // 512 * 512
        asked = {"events": [], "moves": [], "lag": 0}
        seat.shape(({"total": sound.shape[1], "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
        assert seat.song is not None
        seat.song.input[:] = sound
        seat.run({**asked, "changed": (0, sound.shape[1])})
        tried = sound + np.float32(3e-8)
        tried[:, 5 * RATE : 6 * RATE] = 0
        got = seat.listen(
            {**asked, "begin": begin, "heed": begin, "until": until, "piece": tried[:, begin:until], "settle": True}
        )
        assert got is not None
        late = 8 * RATE - begin  # long after the edit it plays exactly what it played before
        assert np.array_equal(seat.song.trial[:, 7 * RATE : until], seat.song.input[:, 7 * RATE : until])
        assert (kept.apart_db(seat.song.old[:, 8 * RATE : until], got[:, late:]) or -400) < -120
    finally:
        seat.close()


def test_what_was_listened_to_is_not_played_again(built: Path, tmp_path: Path) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, delay=2000)
    seat = kept.Seat(device, tmp_path, RATE, 1, None)
    try:
        sound, asked = song(), {"events": [], "moves": [], "lag": 0}
        total = sound.shape[1]
        seat.shape(({"total": total, "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
        assert seat.song is not None
        seat.song.input[:] = sound
        seat.run({**asked, "changed": (0, total)})
        seat.renew()

        def tried(first: int, last: int, until: int) -> np.ndarray:
            """The song without these seconds, listened to as far as `until`."""
            other = np.array(sound)
            other[:, first * RATE : last * RATE] = 0
            begin, end = (first - 1) * RATE // 512 * 512, until if until == total else until // 512 * 512
            piece = {"begin": begin, "heed": begin, "until": end, "piece": other[:, begin:end], "settle": True}
            assert seat.listen({**asked, **piece}) is not None and seat.is_right()
            return other

        def rendered(other: np.ndarray, *seconds: int) -> dict[str, Any]:
            assert seat.song is not None
            seat.song.input[:] = other
            answer = seat.run({**asked, "changed": (seconds[0] * RATE // 512 * 512, seconds[1] * RATE)})
            seat.renew()  # as its process does after each answer
            with host.open_device(device, tmp_path, RATE) as fresh:
                right = fresh.run(other, frames=total - seat.fx.delay, tempo=120.0, start_beat=0.0)
            assert (kept.apart_db(right, seat.song.old[:, seat.fx.delay :]) or 0) < -90
            return answer

        assert rendered(tried(20, 21, total), 20, 21)["how"] == "listened to"  # to the song's end
        marks = [at for at, (_line, exact) in seat.marks.items() if exact and at > 22 * RATE]
        assert marks  # and it has left marks to go on from
        sound = np.array(seat.song.input)
        assert rendered(tried(30, 31, 36 * RATE), 30, 31)["how"] == "listened to"  # until it was the same again
        sound = np.array(seat.song.input)
        tried(10, 11, 16 * RATE)
        assert rendered(sound * np.float32(0.5), 0, 40)["how"] != "listened to"  # something else was asked for
        assert seat.tried is None
    finally:
        seat.close()


def test_a_song_that_was_made_of_stretches_is_heard_in_one_piece_when_nobody_waits(
    built: Path, tmp_path: Path, keep: Keep
) -> None:
    device = toy.device(built, tmp_path, feedback=0.6, delay=3000)
    fx, sound = keep(device), song()
    play(fx, sound)
    changed = sound.copy()
    changed[:, 3 * RATE :] *= np.float32(0.5)
    with host.open_device(device, tmp_path, RATE) as fresh:
        whole = play(fresh, changed)
    quick = play(fx, changed)
    assert fx.last["stretches"] > 1 and not np.array_equal(quick, whole)
    fx.afresh = threading.Event()
    fx.afresh.set()
    with pytest.raises(host.HostError):
        play(fx, changed)  # somebody waits: what is held stays
    fx.afresh = None
    assert np.array_equal(play(fx, changed), quick) and fx.last["how"] == "nothing changed"
    fx.afresh = threading.Event()
    assert np.array_equal(play(fx, changed), whole)
    fx.afresh = None
    assert np.array_equal(play(fx, changed), whole) and fx.last["how"] == "nothing changed"
    changed[:, 9 * RATE : 10 * RATE] = 0  # and the marks that it left are exact
    with host.open_device(device, tmp_path, RATE) as fresh:
        assert np.array_equal(play(fresh, changed)[:, : 10 * RATE], play(fx, changed)[:, : 10 * RATE])
    assert fx.last["how"] == "from marks"


def test_a_plug_in_that_has_come_to_rest_is_not_played_on(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.5, delay=2000)
    fx, sound = keep(device), song()
    sound[:, 8 * RATE :] = 0  # a drum pad that is not hit any more
    play(fx, sound)
    edited = sound.copy()
    edited[:, 7 * RATE :] = 0
    for exacting in (False, True):
        fx.exacting = exacting
        made = play(fx, edited)
        assert fx.last["to"] < 20 * RATE  # not to the song's end: it has been silent, as before
        with host.open_device(device, tmp_path, RATE) as fresh:
            assert np.abs(made - play(fresh, edited)).max() < 1e-6
        edited[:, 6 * RATE :] = 0
    quiet = np.zeros((2, 10 * RATE), dtype=np.float32)
    assert kept.gone_quiet(quiet, quiet, RATE) and not kept.gone_quiet(quiet, quiet + np.float32(1e-3), RATE)
    assert kept.gone_quiet(quiet, quiet + np.float32(1e-7), RATE)
    assert not kept.gone_quiet(quiet, quiet + np.float32(1e-7), RATE, exacting=True)


def test_what_is_played_into_goes_and_half_the_marks_may(built: Path, tmp_path: Path) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, delay=2000)
    seat = kept.Seat(device, tmp_path, RATE, 1, None)
    try:
        sound, asked = song(), {"events": [], "moves": [], "lag": 0}
        total = sound.shape[1]
        seat.shape(({"total": total, "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
        assert seat.song is not None
        seat.song.input[:] = sound
        seat.run({**asked, "changed": (0, total)})
        assert seat.song.slate is not None
        seat.tidy()
        assert seat.song.slate is None and seat.song.new.size == 0
        count = len(seat.marks)
        assert count > 3 and seat.thin(1) == count - count // 2 and seat.thin(100) == count - count // 2
        other = np.array(sound)
        other[:, 20 * RATE : 21 * RATE] = 0
        seat.song.input[:] = other
        did = seat.run({**asked, "changed": (20 * RATE, 21 * RATE)})
        assert did["how"] == "from marks" and did["from"] > 0
        right = kept.Seat(device, tmp_path, RATE, 1, None)
        try:
            right.shape(({"total": total, "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
            assert right.song is not None
            right.song.input[:] = other
            right.run({**asked, "changed": (0, total)})
            assert np.abs(right.song.old - seat.song.old).max() < 1e-6
        finally:
            right.close()
    finally:
        seat.close()


@pytest.mark.parametrize(("pace", "right"), [(1000.0, True), (0.0, False)])
def test_a_quick_plug_in_comes_from_as_far_back_as_it_has_to(
    built: Path, tmp_path: Path, pace: float, right: bool
) -> None:
    seat = kept.Seat(toy.device(built, tmp_path, feedback=0.3, delay=2000), tmp_path, RATE, 1, None)
    try:
        sound, asked = song(), {"events": [], "moves": [], "lag": 0}
        total = sound.shape[1]
        seat.shape(({"total": total, "tempo": 120.0, "start": 0.0, "fed": True, "pad": 0}, 64))
        assert seat.song is not None
        seat.song.input[:] = sound
        seat.run({**asked, "changed": (0, total)})
        for at in list(seat.marks):  # as where memory has room for few
            seat._dismiss(at)
        seat.pace = pace
        begin, until = 22 * RATE // 512 * 512, 26 * RATE // 512 * 512
        other = np.array(sound)
        other[:, 24 * RATE : 25 * RATE] = 0
        assert seat.listen({**asked, "begin": begin, "heed": begin, "until": until, "piece": other[:, begin:until],
                            "settle": False}) is not None  # fmt: skip
        assert seat.is_right() == right
    finally:
        seat.close()


def test_a_plug_in_that_is_as_before_again_rests(
    built: Path, tmp_path: Path, keep: Keep, monkeypatch: pytest.MonkeyPatch
) -> None:
    device = toy.device(built, tmp_path, feedback=0.5, delay=2000)
    fx, sound, played = keep(device), song(), list[int]()
    was = play(fx, sound)
    edited = sound.copy()
    edited[:, 5 * RATE : 6 * RATE] = 0
    edited[:, 25 * RATE : 26 * RATE] = 0  # after it rests: it has to go on after all
    listen = kept.KeptPlugin.listen
    monkeypatch.setattr(kept.KeptPlugin, "listen", lambda fx, a: (listen(fx, a), played.append(a["until"]))[0])
    one = kept.Listening(
        fx, (), 0, (), begin=4 * RATE, heed=4 * RATE, frames=SONG_S * RATE, start_beat=0.0, late=0
    )  # fmt: skip
    one.over, one.settles = 6 * RATE, True

    def heard(seconds: int) -> np.ndarray:
        frames = (seconds - 4) * RATE
        return one.run(edited[:, 4 * RATE : 4 * RATE + frames], frames=frames, tempo=TEMPO, start_beat=0.0)

    made = heard(20)[:, : 15 * RATE]
    assert played[-1] <= 11 * RATE and one.goes_on(2.0)
    with host.open_device(device, tmp_path, RATE) as fresh:
        right = play(fresh, edited)[:, 4 * RATE :]
    assert (kept.apart_db(right[:, RATE : 15 * RATE], made[:, RATE:]) or 0) < -120
    assert np.array_equal(made[:, 8 * RATE :], was[:, 12 * RATE : 19 * RATE])  # to the last bit
    del played[:]
    made = heard(28)[:, : 23 * RATE]
    assert len(played) > 6 and not one.goes_on(20.0)
    assert (kept.apart_db(right[:, RATE : 23 * RATE], made[:, RATE:]) or 0) < -120
    one.close()


def test_a_plug_in_rests_only_where_it_can_take_the_song_as_it_is(built: Path, tmp_path: Path, keep: Keep) -> None:
    device = toy.device(built, tmp_path, feedback=0.3, delay=2000)
    fx, sound = keep(device), song()
    sound[:, 12 * RATE :] = 0  # soon after the edit: what comes then is silent, now as before
    play(fx, sound)
    edited = sound.copy()
    edited[:, 10 * RATE : 11 * RATE] = 0
    one = kept.Listening(
        fx, (), 0, (), begin=9 * RATE, heed=9 * RATE, frames=SONG_S * RATE, start_beat=0.0, late=0
    )  # fmt: skip
    one.over, one.settles = 11 * RATE, True
    for until in (11, 12, 13, 13.7, 15, 17, 20, 25):  # as `first.First` asks for it
        frames = int((until - 9) * RATE)
        one.run(edited[:, 9 * RATE : 9 * RATE + frames], frames=frames, tempo=TEMPO, start_beat=0.0)
    assert one.goes_on(2.0) and one.accept()
    assert np.array_equal(kept._stereo_in(fx._blocks[0], SONG_S * RATE)[:, : 20 * RATE], edited[:, : 20 * RATE])
