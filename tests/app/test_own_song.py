"""An agent may build a song of its own (song_mossy_...) without your word; never one of yours (zpkt#234)."""

from __future__ import annotations

from types import SimpleNamespace

from zpkt.app import effects, songs
from zpkt.app.bus import OK, Bus, Command


def _bus(on: str) -> Bus:
    desk = SimpleNamespace(settings=SimpleNamespace(set_name=on))
    bus = Bus(owns=lambda cmd: songs.owns(desk, cmd))  # type: ignore[arg-type]
    for kind in ("song.new", "song.open", "steps.line", "tempo.set", "live.run"):
        effects.register(bus, kind, lambda cmd: OK)
    return bus


def test_an_agent_builds_its_own_song_without_your_word() -> None:
    bus = _bus("song_mossy_r1_s01")
    for kind, args in (("steps.line", {}), ("tempo.set", {"bpm": 124}), ("song.new", {"title": "mossy r1 s02"})):
        assert bus.submit(Command(kind, "agent", args))[0] == 200, kind
    assert bus.submit(Command("song.open", "agent", {"name": "song_mossy_r1_s01"}))[0] == 200


def test_never_on_your_songs_and_never_code() -> None:
    bus = _bus("song_midnight_relay_r220149")
    for kind, args in (("steps.line", {}), ("tempo.set", {"bpm": 124}), ("song.new", {"title": "midnight 2"})):
        code, body = bus.submit(Command(kind, "agent", args))
        assert code == 403 and "on its own" in body["error"], kind
    assert bus.submit(Command("song.open", "agent", {"name": "song_midnight_relay_r220149"}))[0] == 403
    assert _bus("song_mossy_x").submit(Command("live.run", "agent", {"code": "1"}))[0] == 403


def test_the_own_song_list_holds_moves_only_and_keeps_code_out() -> None:
    moves = {k for k, v in effects.EFFECTS.items() if v == "move"}
    assert effects.OWN_SONG_MAY.issubset(moves)
    assert not {"live.run", "live.propose", "song.save_as", "live.open_set"} & effects.OWN_SONG_MAY
