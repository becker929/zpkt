"""The desk follows a set opened in Live itself (the monkey test, 8 December 2026)."""

from __future__ import annotations

from typing import Any

from zpkt.app import desk as desk_module
from zpkt.app import projects, songs


def test_the_desk_follows_another_of_its_songs_and_leaves_strangers_alone(rig: Any, monkeypatch: Any) -> None:
    desk = rig.desk
    was = desk.settings.set_name
    moved: list[str] = []
    monkeypatch.setattr(desk, "use_song", moved.append)
    monkeypatch.setattr(songs, "remember", lambda name, **_: None)
    known = {"song_other"}
    monkeypatch.setattr(songs, "entry", lambda data, name: {"name": name} if name in known else None)
    monkeypatch.setattr(songs, "read_index", lambda: {"songs": []})
    monkeypatch.setattr(projects, "of_set", lambda name: None)

    for live_set, want in (("", None), (was, None), ("someone_elses", None), ("song_other", "song_other")):
        monkeypatch.setattr(desk_module.openset, "open_set_name", lambda conn, s=live_set: s)
        assert desk.follow_live_set() == want
    assert moved == ["song_other"]

    desk.bus._holder = "song.open"  # an open under way moves the desk itself
    assert desk.follow_live_set() is None and moved == ["song_other"]
