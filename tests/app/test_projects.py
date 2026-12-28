"""Projects (zpkt.app.projects) and the versions of a Moves piece (zpkt.app.moves_commands)."""

from __future__ import annotations

import json

import pytest

from zpkt.app import moves_commands, projects
from zpkt.app.bus import Command
from zpkt.ableton_live import config


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("ZPKT_SETS_DIR", str(tmp_path / "sets"))
    monkeypatch.setenv("ZPKT_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("ZPKT_RIG_CONFIG", str(tmp_path / "none.toml"))
    config.rig.cache_clear()
    (tmp_path / "sets").mkdir(exist_ok=True)
    yield tmp_path
    config.rig.cache_clear()


def project(root, ident, text, sets=()):
    folder = root / "projects" / ident
    folder.mkdir(parents=True)
    (folder / "project.toml").write_text(text)
    for name in sets:
        (folder / f"{name}.als").write_bytes(b"")
    return folder


def test_the_projects_folder_is_beside_the_sets_unless_named(tmp_path):
    rig = config.load({"ZPKT_SETS_DIR": str(tmp_path / "a" / "sets")}, tmp_path / "none.toml")
    assert rig.projects == tmp_path / "a" / "projects"
    named = config.load(
        {"ZPKT_SETS_DIR": str(tmp_path / "s"), "ZPKT_PROJECTS_DIR": str(tmp_path / "p")}, tmp_path / "x"
    )
    assert named.projects == tmp_path / "p"


def test_a_set_is_found_by_its_name_in_its_project_or_in_the_sets(rig):
    folder = project(rig, "HW9", 'title = "Nine"\n[steps.collage]\nset = "song_nine"\n', sets=["song_nine"])
    assert config.rig().set_path("song_nine") == folder / "song_nine.als"
    assert config.rig().set_path("song_other") == rig / "sets" / "song_other.als"


def test_a_project_lists_its_seven_steps_and_knows_the_open_one(rig):
    project(rig, "HW9", 'title = "Nine"\nstep = "drums"\n[steps.collage]\nset = "song_nine"\n', sets=["song_nine"])
    project(rig, "HW8", 'state = "released"\n[steps.mix]\nset = "gone"\n[steps.nonsense]\nset = "x"\n')
    (rig / "projects" / "not a project").mkdir()
    got = projects.listing("song_nine")
    assert got["current"] == "HW9" and [p["id"] for p in got["projects"]] == ["HW8", "HW9"]
    nine = got["projects"][1]
    assert [s["key"] for s in nine["steps"]] == list(projects.STEPS) and len(projects.STEPS) == 7
    collage, drums = nine["steps"][0], nine["steps"][1]
    assert collage == {**collage, "set": "song_nine", "exists": True, "open": True, "front": False}
    assert drums["front"] and drums["set"] is None and not drums["exists"]
    eight = got["projects"][0]
    assert eight["title"] == "HW8" and eight["state"] == "released"
    assert [s["key"] for s in eight["steps"] if s["set"]] == ["mix"] and not eight["steps"][4]["exists"]
    assert projects.listing("song_elsewhere")["current"] is None


def test_a_steps_files_are_in_its_project_and_a_plain_songs_where_they_were(rig):
    folder = project(rig, "HW9", '[steps.collage]\nset = "song_nine"\n')
    assert projects.step_dir("song_nine") == folder / "steps" / "collage"
    assert projects.step_dir("song_plain") == rig / "sets" / "collage" / "song_plain"


class Desk:
    class settings:
        set_name = "song_plain"


def ask(kind, **args):
    return moves_commands.COMMANDS[kind](Desk, Command(kind, "you", args))


def test_versions_zero_is_empty_and_never_kept(rig):
    assert ask("moves.read")[1] == {"ok": True, "on": 0, "slots": [], "st": None, "origin": None}
    with pytest.raises(Exception, match="slot"):
        ask("moves.keep", slot=0, st={"hist": []})
    one = ask("moves.add", st={"root": {"id": 1}, "origin": 101, "hist": []})[1]
    assert one["on"] == 1 and one["slots"] == [1] and one["st"]["root"] == {"id": 1} and one["origin"] == 101
    two = ask("moves.add")[1]  # a copy of the one it is on
    assert two["on"] == 2 and two["st"] == one["st"]
    ask("moves.keep", slot=2, st={"root": {"id": 9}, "origin": 101, "hist": []})
    zero = ask("moves.go", slot=0)[1]
    assert zero["on"] == 0 and zero["st"] is None and zero["origin"] == 101 and zero["slots"] == [1, 2]
    assert ask("moves.go", slot=1)[1]["st"]["root"] == {"id": 1}  # the first is as it was left
    file = rig / "sets" / "collage" / "song_plain" / "versions.json"
    assert json.loads(file.read_text())["slots"]["2"]["root"] == {"id": 9}


def test_a_dropped_version_is_kept_aside_and_its_number_is_not_used_again(rig):
    ask("moves.add", st={"hist": [], "n": 1})
    ask("moves.add", st={"hist": [], "n": 2})
    gone = ask("moves.drop", slot=2)[1]
    assert gone["on"] == 0 and gone["slots"] == [1]
    assert ask("moves.add", st={"hist": []})[1]["on"] == 3
    kept = json.loads((rig / "sets" / "collage" / "song_plain" / "versions.json").read_text())
    assert kept["gone"] == [{"slot": 2, "st": {"hist": [], "n": 2}}]
    with pytest.raises(Exception, match="slot"):
        ask("moves.go", slot=2)


def test_there_are_at_most_eight_versions_and_a_broken_file_is_no_versions(rig):
    for _ in range(moves_commands.MAX_SLOTS):
        ask("moves.add", st={"hist": []})
    with pytest.raises(Exception, match="take one away"):
        ask("moves.add", st={"hist": []})
    (rig / "sets" / "collage" / "song_plain" / "versions.json").write_text("{not json")
    assert ask("moves.read")[1]["slots"] == []


def test_project_toml_is_written_as_it_is_read(rig):
    folder = project(
        rig, "HW9", 'title = "Nine \\"9\\""\nstate = "shelved"\nstep = "collage"\n[steps.collage]\nset = "song_nine"\n'
    )
    one = projects.read(folder)
    one["steps"]["drums"], one["step"] = "song_HW9_drums", "drums"
    projects.write(one)
    assert projects.read(folder) == one
    assert projects.step_title(one, "drums") == 'Nine "9" II drums'


def test_a_forgotten_version_leaves_no_trace(rig):
    ask("moves.add", st={"hist": []})
    ask("moves.add", st={"hist": []})
    ask("moves.drop", slot=2, forget=True)
    ask("moves.drop", slot=1, forget=True)
    kept = json.loads((rig / "sets" / "collage" / "song_plain" / "versions.json").read_text())
    assert kept == {"on": 0, "next": 1, "slots": {}, "gone": []}


class FakeDesk:
    home_set = "HW002_home"
    conn = None

    def __init__(self, name):
        self.settings = type("S", (), {"set_name": name})()

    def use_song(self, name):
        self.settings.set_name = name

    def push_app(self, message):
        pass


@pytest.fixture
def stage(rig, monkeypatch):
    """HW9 with its collage set open in a Live that saves and opens at once."""
    from zpkt.app import songs
    from zpkt.ableton_live import session

    monkeypatch.setenv("ZPKT_SET_PREFIXES", "song_")
    config.rig.cache_clear()
    folder = project(rig, "HW9", 'title = "Nine"\n[steps.collage]\nset = "song_nine"\n', sets=["song_nine"])
    (folder / "song_nine.als").write_bytes(b"the collage")
    live = {"front": "song_nine", "saved": [], "opened": []}
    monkeypatch.setattr(songs, "_front", lambda: live["front"])
    monkeypatch.setattr(session, "save", lambda name: live["saved"].append(name) or True)

    def open_set(conn, name, save_current=True, **more):
        assert config.rig().set_path(name).is_file()
        live["opened"].append(name)
        live["front"] = name
        return 1.0

    monkeypatch.setattr(session, "open_set", open_set)
    monkeypatch.setattr(songs.openset, "open_set_name", lambda conn: live["front"])
    return folder, live, FakeDesk("song_nine")


def test_the_next_step_starts_from_the_set_as_it_stands(stage):
    folder, live, desk = stage
    code, body = projects.project_advance(desk, Command("project.advance", "you", {}))
    assert code == 200 and body["name"] == "song_HW9_drums" and body["step"] == "drums", body
    assert (folder / "song_HW9_drums.als").read_bytes() == b"the collage"  # a copy, made after the save
    assert live["saved"] == ["song_nine"] and live["opened"] == ["song_HW9_drums"]
    assert desk.settings.set_name == "song_HW9_drums" and body["current"] == "HW9"
    now = projects.read(folder)
    assert now["step"] == "drums" and now["steps"] == {"collage": "song_nine", "drums": "song_HW9_drums"}
    steps = body["projects"][0]["steps"]
    assert [s["open"] for s in steps[:3]] == [False, True, False] and steps[0]["exists"]
    with pytest.raises(Exception, match="belongs to no project"):
        projects.project_advance(FakeDesk("song_plain"), Command("project.advance", "you", {}))


def test_a_step_that_has_a_set_is_opened_and_not_started_again(stage):
    folder, live, desk = stage
    projects.project_advance(desk, Command("project.advance", "you", {}))
    code, body = projects.project_open(desk, Command("project.open", "you", {"id": "HW9", "step": "collage"}))
    assert code == 200 and live["front"] == "song_nine" and desk.settings.set_name == "song_nine", body
    assert projects.read(folder)["step"] == "collage"
    with pytest.raises(Exception, match="has a set for drums already"):
        projects.project_advance(desk, Command("project.advance", "you", {}))
    with pytest.raises(Exception, match="no set for the step"):
        projects.project_open(desk, Command("project.open", "you", {"id": "HW9", "step": "mix"}))
    with pytest.raises(Exception, match="no project"):
        projects.project_open(desk, Command("project.open", "you", {"id": "HW1", "step": "mix"}))


def test_no_step_named_opens_the_step_the_project_is_at(stage):
    """The monkey test (8 December 2026) opened its lab copy by id alone and was told 'no set for the step None'."""
    folder, live, desk = stage
    projects.project_advance(desk, Command("project.advance", "you", {}))  # now at drums, Live on its set
    projects.project_open(desk, Command("project.open", "you", {"id": "HW9", "step": "collage"}))
    assert projects.read(folder)["step"] == "collage"
    code, body = projects.project_open(desk, Command("project.open", "you", {"id": "HW9"}))
    assert code == 200 and live["front"] == "song_nine", body


def test_live_on_another_set_starts_nothing(stage):
    folder, live, desk = stage
    live["front"] = "someone_elses"
    code, body = projects.project_advance(desk, Command("project.advance", "you", {}))
    assert code == 409 and "someone_elses" in body["error"]
    assert not (folder / "song_HW9_drums.als").exists() and projects.read(folder)["steps"] == {"collage": "song_nine"}


def test_an_open_over_unsaved_changes_names_the_set_and_can_drop_them(stage, monkeypatch):
    """The page shows "Open without saving" for the set the reply names, and sends the open again with it."""
    from zpkt.ableton_live import session

    _, live, desk = stage
    projects.project_advance(desk, Command("project.advance", "you", {}))
    asked = []

    def open_set(conn, name, save_current=True, **more):
        asked.append(save_current)
        if save_current:
            raise session.Unsaved("Untitled", "open: Untitled has unsaved changes")
        live["front"] = name
        return 1.0

    monkeypatch.setattr(session, "open_set", open_set)
    code, body = projects.project_open(desk, Command("project.open", "you", {"id": "HW9", "step": "collage"}))
    assert code == 409 and body["unsaved"] == "Untitled", body
    code, body = projects.project_open(
        desk, Command("project.open", "you", {"id": "HW9", "step": "collage", "unsaved": "discard"})
    )
    assert code == 200 and asked == [True, False] and desk.settings.set_name == "song_nine", body


def test_a_released_projects_sets_are_finished(monkeypatch):
    from zpkt.app import projects

    found = {
        "HW002_mix": ({"id": "HW002", "state": "released"}, "mix"),
        "HW003_c": ({"id": "HW003", "state": "open"}, "collage"),
    }
    monkeypatch.setattr(projects, "of_set", found.get)
    assert projects.finished("HW002_mix") and not projects.finished("HW003_c") and not projects.finished("other")
