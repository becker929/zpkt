"""scripts/compile_transcripts.py, on transcripts made up here."""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from scripts import compile_transcripts as ct

ROOT = Path(__file__).resolve().parents[1]


def said(text: str, t: int, **more: Any) -> dict[str, Any]:
    stamp = f"2026-12-28T10:{t:02}:00Z"
    return {"type": "user", "uuid": f"u{t}{text[:4]}", "timestamp": stamp, "message": {"content": text}, **more}


def ran(command: str, t: int, ident: str = "x", **more: Any) -> dict[str, Any]:
    use = {"type": "tool_use", "id": ident, "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "timestamp": f"2026-12-28T10:{t:02}:30Z", "message": {"content": [use]}, **more}


def write(file: Path, *rows: dict[str, Any]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows))


@pytest.mark.parametrize(
    ("command", "edits", "song"),
    [
        ('uv run zpkt daw set songA "Hats.volume=-6dB" "Hats: cut 16 32"',
         [{"way": "zpkt daw", "did": ["Hats.volume=-6dB", "Hats: cut 16 32"]}], "songA"),
        ('cd x && .venv/bin/zpkt daw render songA --hear 8 --variant "a.on=false; b.pan=0" --play | tail -3',
         [{"way": "zpkt daw", "tried": ["a.on=false; b.pan=0"]}], "songA"),
        ("zpkt daw render songA --variant 'as is'; zpkt daw set songA 'Hats: clips'", [], "songA"),
        ("python -m zpkt.cli daw set songB a.pan=0.1", [{"way": "zpkt daw", "did": ["a.pan=0.1"]}], "songB"),
        ("zpkt daw list\nzpkt daw set songB a.pan=0.2\necho 'done'", [{"way": "zpkt daw", "did": ["a.pan=0.2"]}],
         "songB"),
        ("cd x && .venv/bin/hands set 'Hats/volume' 0.5", [{"way": "live", "did": ["set Hats/volume 0.5"]}], None),
        ("X=1 uv run hands open song_a", [], "song_a"),
        ("echo hands set 'Hats/volume' 0.5", [], None),
        ('zpkt ableton_live exec "result = song.tempo"', [], None),
        ("git commit -m 'zpkt daw set: faster'", [], None),
    ],
)  # fmt: skip
def test_the_edits_of_a_command(command: str, edits: list[Any], song: str | None) -> None:
    assert ct.of_shell(command)[:2] == (edits, song)


def test_live_edits_and_the_apps_tools() -> None:
    (edit,), _song, _cleared = ct.of_shell('zpkt ableton_live exec "song.tracks[0].mute = True"')
    assert edit["way"] == "live" and "mute = True" in edit["did"][0]
    assert ct.of_call("mcp__zpkt__daw_edit", {"lines": ["a.pan=0"], "project": "p"})[:2] == (
        [{"way": "zpkt daw", "did": ["a.pan=0"]}], "p",
    )  # fmt: skip
    assert ct.of_call("change_live", {"why": "louder"})[0][0]["way"] == "live"


@pytest.mark.parametrize(
    ("text", "sound"),
    [
        ("drop the hats 3 dB in bars 17 to 24", True),
        ("the kick is too loud", True),
        ("fix the failing tests and drop the old branch", False),
        ("make the bass page faster", False),
        ("what is the tempo", False),
    ],
)
def test_which_words_ask_for_a_sound(text: str, sound: bool) -> None:
    assert ct.asks_for_sound(text) is sound


def test_keys_and_addresses_are_taken_out() -> None:
    key = "sk-" + "ant-abcdef0123456789xyz"
    told = ct.clean(f"kick down, my key {key} and the password is hunter2, write to a@b.com")
    assert told == "kick down, my key [removed] and the password is [removed] write to [removed]"
    assert ct.clean("hats -3 dB in bars 17 to 24") == "hats -3 dB in bars 17 to 24"


def test_the_file_and_what_is_printed(tmp_path: Path) -> None:
    home, folder = tmp_path / "home", tmp_path / "home/.claude/projects/-Users-x"
    write(
        folder / "one.jsonl",
        said("<system-reminder>zpkt</system-reminder>lower the hats by 3 dB", 1),
        ran('zpkt daw set songA "Hats.volume=-9dB"', 1),
        said("no, put it back, that is worse", 2),
        said("now refactor the parser", 3),
        ran("zpkt daw status", 3),
        said("raise the clap by 2 dB", 4),
        said("raise the clap by 20 dB", 5, entrypoint="sdk-cli"),  # a program's
    )
    write(folder / "one-again.jsonl", said("lower the hats by 3 dB", 1), {"type": "x", "note": "zpkt"})
    side = {"isSidechain": True, "sessionId": "one"}
    write(
        folder / "one/subagents/agent-1.jsonl",
        said("Make the clap louder by 2 dB", 4, **side),  # another agent's order
        ran('zpkt daw set songA "Clap.volume=-4dB"', 4, **side),
    )
    write(folder / "other.jsonl", said("lower the hats by 6 dB in my Ableton set", 1))  # nothing of zpkt's
    write(
        home / ".gemini/tmp/zpkt/chats/s.jsonl",
        {"id": "a", "timestamp": "2026-12-28T11:00:00Z", "type": "user", "content": [{"text": "mute the ride"}]},
        {"id": "b", "timestamp": "2026-12-28T11:00:09Z", "type": "gemini", "content": "", "toolCalls": [
            {"id": "c", "name": "run_shell_command", "status": "error", "args": {"command": "zpkt daw set songA Ride.on=off"}}
        ]},
    )  # fmt: skip
    write(
        tmp_path / "ask/sessions/s.jsonl",
        {"type": "prompt", "text": "pan the bass left", "t": 1798455600000},
        {"type": "tool_use", "tool_name": "daw_render", "parameters": {"project": "songB", "edits": ["Bass.pan=-0.3"]}},
    )
    env = {"ZPKT_DATA_DIR": str(tmp_path / "data"), "ZPKT_ASK_DIR": str(tmp_path / "ask"), "PATH": "/usr/bin:/bin",
           "PYTHONPATH": f"{ROOT / 'src'}", "HOME": str(home), "ZPKT_RIG_CONFIG": "/nowhere"}  # fmt: skip
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts/compile_transcripts.py"), "--workers", "1"],
        env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert not done.returncode, done.stderr
    out = tmp_path / "data/daw/transcripts.jsonl"
    rows = {row["asked"]: row for row in map(json.loads, out.read_text().splitlines())}
    assert set(rows) == {"lower the hats by 3 dB", "raise the clap by 2 dB", "mute the ride", "pan the bass left"}
    hats = rows["lower the hats by 3 dB"]
    assert hats["song"] == "songA" and hats["kept"] == "taken back" and hats["then"].startswith("no, put it back")
    assert rows["raise the clap by 2 dB"]["edits"] == [{"way": "zpkt daw", "did": ["Clap.volume=-4dB"]}]
    assert rows["mute the ride"]["edits"][0]["failed"] and rows["mute the ride"]["kept"] is None
    assert rows["pan the bass left"]["kept"] == "tried" and rows["pan the bass left"]["song"] == "songB"
    assert {asked: row["song_from"] for asked, row in rows.items()} == dict.fromkeys(rows, ct.OWN)
    assert "songs, for 4 of the 4 asks" in done.stdout
    assert stat.S_IMODE(out.stat().st_mode) == 0o600
    for words in (*rows, "songA", "parser"):  # counts only
        assert words not in done.stdout


def test_a_script_in_the_command_that_changes_live_is_an_edit() -> None:
    writes = "python - <<'EOF'\nfrom zpkt.ableton_live import transport\nlive.exec('t.mute = True')\nEOF"
    (edit,) = ct.of_shell(writes)[0]
    assert edit["way"] == "live" and "t.mute = True" in edit["did"][0]
    assert ct.of_shell("python - <<'EOF'\nfrom zpkt.ableton_live import mix\nprint(mix)\nEOF")[0] == []


def test_what_ran_is_told_by_name_alone() -> None:
    command = (
        "cd /x && uv run zpkt daw render secret_song --json | tail -3; A=1 .venv/bin/python scripts/a.py 'my words'"
    )
    assert ct.used("Bash", {"command": command}) == ["zpkt", "python"]
    broken = """python3 -c 'print("my song')"' ; make the hats quieter; My-Topic: hats"""
    assert set(ct.used("Bash", {"command": broken})) <= {"python3", "make", "something else"}
    assert ct.used("a tool called: my words", {}) == ["a tool"]
    assert ct.used("mcp__live__run", {"code": "x"}) == ["mcp__live__run"]


@pytest.mark.parametrize(
    ("args", "song"),
    [({"command": 'open "/Users/me/Music/sets/AB003 v2.als"'}, "AB003 v2"), ({"command": "ls 'a one.als' 'b two.als'"}, None),
     ({"command": "cp /x/AB003.als /y/AB003_copy.als"}, "AB003_copy"), ({"project": "AB003"}, "AB003"),
     ({"command": "ls"}, None), ("x", None)],
)  # fmt: skip
def test_the_song_that_a_call_names(args: Any, song: str | None) -> None:
    assert ct.names_a_song(args) == song


def test_the_song_of_an_ask_is_found_or_nobody_knows() -> None:
    def ask(t: float, session: str = "s", song: str | None = None, how: str = "") -> ct.Ask:
        return ct.Ask("app", session, t, f"ask {t}", song=song, song_from=how)

    day = 86400.0
    known = [
        (1 * day, "ab001", "a render"),
        (2 * day, "ab002", "a save in Live"),
        (3 * day, "ab001", "x"),
        (3 * day, "ab002", "x"),
    ]
    before, own = ask(1 * day + 60, song="AB001 v2", how=ct.EARLIER), ask(5 * day, song="AB001", how=ct.OWN)
    stale = ask(2 * day + 60, "t", song="AB001", how=ct.EARLIER)  # the files show another song by then
    silent, alone, both = ask(5 * day + 9), ask(2 * day + 60, "u"), ask(3 * day, "v")
    ct.find_songs([before, own, stale, silent, alone, both], known)
    assert (before.song, before.song_from) == ("AB001 v2", ct.EARLIER) and own.song == "AB001"
    assert stale.song is None and (silent.song, silent.song_from) == ("AB001 v2", ct.SESSION)
    assert (alone.song, alone.song_from) == ("ab002", "a save in Live near that time") and both.song is None


@pytest.mark.parametrize(
    "text",
    [
        "[(0, 'Kick'), (1, 'Hats'), (2, \"Lead's\")]", '[[0, "Kick"], [1, "Hats"], [2, "Lead\'s"]]',
        '{"result": "[(0, \\"Kick\\"), (1, \\"Hats\\"), (2, \\"Lead\'s\\")]"}',
        '[{"index": 0, "name": "Kick"}, {"index": 1, "name": "Hats"}, {"index": 2, "name": "Lead\'s"}]',
        "0: Kick\n1: Hats\n2: Lead's",
    ],
)  # fmt: skip
def test_the_names_behind_the_numbers_of_tracks(text: str) -> None:
    assert ct.numbered(text) == {"0": "Kick", "1": "Hats", "2": "Lead's"}


def test_a_list_with_a_hole_is_no_list() -> None:
    assert ct.numbered("[(0, 'Kick'), (2, 'Hats')]") == {} == ct.numbered("done, 3 tracks")


def test_a_track_by_its_number_gets_the_name_that_live_told_before(tmp_path: Path) -> None:
    def answered(text: str, t: int, ident: str) -> dict[str, Any]:
        told = {"type": "tool_result", "tool_use_id": ident, "content": text}
        return {"type": "user", "timestamp": f"2026-12-28T10:{t:02}:40Z", "message": {"content": [told]}}

    listing = "zpkt ableton_live exec 'result = [(i, t.name) for i, t in enumerate(song.tracks)]'"
    file = tmp_path / "s.jsonl"
    write(
        file, said("mute the hats", 1), ran(listing, 2, "a"), answered("[(0, 'Kick'), (1, 'Hats')]", 2, "a"),
        ran("zpkt ableton_live exec 'song.tracks[1].mute = True'", 3, "b"),
        ran("zpkt ableton_live exec 'song.delete_track(0)'", 4, "c"),
        ran("zpkt ableton_live exec 'song.tracks[1].mute = True'", 5, "d"),
    )  # fmt: skip
    _source, (ask,), _counts = ct.read(("claude code", file))
    assert [edit.get("tracks") for edit in ask.edits] == [{"0": "Kick", "1": "Hats"}, None, None]
