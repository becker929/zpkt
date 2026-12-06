"""Songs (zpkt.app.songs): names, the index, which songs carry the desk's own pages, and the desk moved onto a song."""

from __future__ import annotations

from pathlib import Path

import pytest

from zpkt.app import songs
from zpkt.app.bus import BadRequest
from zpkt.app.desk import Settings


def test_file_name_is_prefixed_letters_and_digits() -> None:
    assert songs.file_name("Night Drive (v2)") == "song_night_drive_v2"
    assert songs.file_name("  Ölmond 124  ") == "song_lmond_124"
    with pytest.raises(BadRequest):
        songs.file_name("!!!")


def test_clean_title_refuses_empty_and_long() -> None:
    assert songs.clean_title("  Night   Drive ") == "Night Drive"
    with pytest.raises(BadRequest):
        songs.clean_title("   ")
    with pytest.raises(BadRequest):
        songs.clean_title("x" * (songs.MAX_TITLE + 1))


def test_remember_adds_once_and_moves_current(tmp_path: Path) -> None:
    index = tmp_path / "songs.json"
    songs.remember("song_a", "A", desk=False, path=index)
    songs.remember("song_b", "B", desk=False, path=index)
    songs.remember("song_a", path=index)
    data = songs.read_index(index)
    assert [s["name"] for s in data["songs"]] == ["song_a", "song_b"]
    assert data["current"] == "song_a"
    assert songs.entry(data, "song_a") == {"name": "song_a", "title": "A", "desk": False}


def test_desk_song_is_the_home_set_or_one_marked(tmp_path: Path) -> None:
    index = tmp_path / "songs.json"
    songs.remember("HW002_copy", "copy", desk=True, path=index)
    songs.remember("song_new", "new", desk=False, path=index)
    assert songs.is_desk_song("HW002_home", "HW002_home", path=index)
    assert songs.is_desk_song("HW002_copy", "HW002_home", path=index)
    assert not songs.is_desk_song("song_new", "HW002_home", path=index)
    assert not songs.is_desk_song("song_unknown", "HW002_home", path=index)


def test_settings_for_song_moves_every_per_set_folder(tmp_path: Path) -> None:
    s = Settings(
        set_name="HW002_home",
        viz_dir=tmp_path,
        http_port=1,
        udp_port=2,
        meter_port=3,
        live_port=None,
        history_dir=tmp_path / "h",
        checkpoints_dir=tmp_path / "c" / "HW002_home",
        surfaces_dir=tmp_path / "s" / "HW002_home",
        pages_dir=tmp_path / "p" / "HW002_home",
    )
    t = s.for_song("song_night")
    assert t.set_name == "song_night"
    assert t.home_set == "HW002_home"
    assert t.checkpoints_dir.name == "song_night"
    assert t.surfaces_dir.name == "song_night"
    assert t.pages_dir is not None and t.pages_dir.name == "song_night"
    assert t.changes_file is None  # a desk that writes no change stream does not start one
    assert t.for_song("song_other").home_set == "HW002_home"


def test_a_new_song_starts_from_lives_newest_default_set(tmp_path, monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    for version in ("Live 12.4.6", "Live 12.4.16", "Live 12.4.7"):
        base = tmp_path / "Library/Preferences/Ableton" / version / "BaseFiles"
        base.mkdir(parents=True)
        (base / "DefaultLiveSet.als").write_bytes(version.encode())
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(songs, "config", SimpleNamespace(rig=lambda: SimpleNamespace(live_app="No Such Live")))
    assert songs.default_set().read_bytes() == b"Live 12.4.16"


def test_a_new_song_starts_from_the_live_apps_own_default_set_when_preferences_have_none(tmp_path, monkeypatch):
    """Live writes Preferences/.../BaseFiles/DefaultLiveSet.als only at a File > New of its current run, so it is
    often missing; the copy inside the app is always there (6 Dec 2026: song.new fell back to the Save panel)."""
    from pathlib import Path
    from types import SimpleNamespace

    app = tmp_path / "Ableton Live 12 Suite.app"
    builtin = app / "Contents/App-Resources/Builtin/Templates"
    builtin.mkdir(parents=True)
    (builtin / "DefaultLiveSet.als").write_bytes(b"builtin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(songs, "config", SimpleNamespace(rig=lambda: SimpleNamespace(live_app=str(app))))
    assert songs.default_set().read_bytes() == b"builtin"
    monkeypatch.setattr(songs, "config", SimpleNamespace(rig=lambda: SimpleNamespace(live_app="No Such Live")))
    assert songs.default_set() is None
    assert songs.live_app_dir() == Path("/Applications/No Such Live.app")


def test_a_new_song_starts_from_the_empty_set_of_the_newest_schema(tmp_path, monkeypatch):
    """Live will not plainly save a set of an older schema than its own, and its own DefaultLiveSet.als is one
    (6 Dec 2026: every song build stopped at song.save on that prompt). Its Default MIDI Track.als is current."""
    import gzip
    from pathlib import Path
    from types import SimpleNamespace

    def a_set(path, minor):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            gzip.compress(f'<?xml version="1.0"?>\n<Ableton MajorVersion="5" MinorVersion="{minor}">'.encode())
        )
        return path

    app = tmp_path / "Ableton Live 12 Suite.app"
    old = a_set(app / "Contents/App-Resources/Builtin/Templates/DefaultLiveSet.als", "12.0_12117")
    track = app / "Contents/App-Resources/Core Library/Defaults/Creating Tracks/MIDI Track/Default MIDI Track.als"
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(songs, "config", SimpleNamespace(rig=lambda: SimpleNamespace(live_app=str(app))))
    assert songs.set_schema(old) == (12, 0, 12117)
    assert songs.default_set() == old  # the only one there
    a_set(track, "12.0_12402")
    assert songs.default_set() == track  # the newer schema wins
    prefs = a_set(tmp_path / "home/Library/Preferences/Ableton/Live 12.4.16/BaseFiles/DefaultLiveSet.als", "12.0_12402")
    assert songs.default_set() == prefs  # among equals, the first place
    assert songs.set_schema(tmp_path / "nothing.als") == ()


def test_no_new_song_over_unsaved_work_in_no_file(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from zpkt.app.bus import Command

    rig = SimpleNamespace(set_path=lambda n: tmp_path / f"{n}.als", is_ours=lambda n: True, sets_dir=tmp_path)
    monkeypatch.setattr(songs, "config", SimpleNamespace(rig=lambda: rig))
    monkeypatch.setattr(songs, "_front", lambda: "Untitled")
    monkeypatch.setattr(songs.ui, "menu_enabled", lambda *a: True)
    monkeypatch.setattr(songs, "_save_front", lambda: (_ for _ in ()).throw(AssertionError("touched Live")))
    code, body = songs.song_new(SimpleNamespace(), Command("song.new", "agent", {"title": "mossy x9"}))
    assert code == 409 and "a person decides" in body["error"]
