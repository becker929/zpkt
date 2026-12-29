"""The wall: no `zpkt daw` command reaches Ableton Live unless `--ableton-live` is on its line.

Every way to Live is watched (tests/live_watch.py) while the real commands run on a small song. A new command has to be
added to COMMANDS, or the first test fails.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

import pytest

from tests import live_watch
from tests.daw.test_liveset import a_set
from zpkt import program
from zpkt.ableton_live import als, config
from zpkt.daw import cli, plan, runs, substitute

SRC = Path(cli.__file__).parent

# Each command as a person or an agent types it, and what it ends with: 0, or words of what it says.
# With the program there it answers 0, and without it says what is missing.
IN_RUST = 0 if program.there() else "make rust"
COMMANDS: dict[str, list[tuple[list[str], int | str]]] = {
    "new": [(["song2", "--tempo", "128"], IN_RUST)],
    "import": [(["{set}", "--name", "again", "--to", "{tmp}/again"], 0)],
    "list": [([], 0)],
    "plan": [(["song"], 0), (["song", "--no-substitutes", "--all", "--json"], 0)],
    "render": [
        (["song"], "cannot play"),  # the MIDI track has no instrument
        (["song", "--track", "au", "--end", "1"], 0),
        (["song", "--track", "au", "--variant", "au/Limiter.on=false"], 0),  # by the name of what is stood in for
        (["song", "--track", "au", "--variant", "au.volume=-6dB", "--exact", "--fresh", "--json"], 0),
        (["song", "--track", "au", "--no-substitutes", "--no-live"], "au: Limiter"),
    ],
    "set": [(["song", "au.volume=-3dB", "au/Limiter.on=false"], 0)],
    "save": [(["song", "one"], 0)],
    "versions": [(["song"], 0), (["song", "--json"], 0)],
    "open": [(["song", "2"], "there is no version 2")],
    "compare": [(["song", "now"], "cannot play")],
    "export": [(["song", "{tmp}/out.wav"], "cannot play")],
    "renders": [([], 0), (["song"], 0), (["song", "--clear"], 0)],
    "say": [(["song", "au", "down", "3", "dB"], "no model")],
    "hear": [(["song", "how loud is au in bar 1?"], IN_RUST)],
    "parts": [(["song", "1"], IN_RUST)],
    "chat": [
        (["song", "--show", "au", "down", "3", "dB"], 0),
        (["song", "au", "down", "3", "dB"], "zpkt daw chat is off"),
    ],
    "export-set": [(["song", "{tmp}/out.als", "--null"], 0)],
    "check": [(["song", flag], "only with --ableton-live") for flag in ("--song", "--warm", "--plugins")],
    "lab": [(["song", "{tmp}/cases.json"], "only with --ableton-live")],
    "queue": [
        (["add", "song", "{tmp}/cases.json", "--who", "test"], 0),
        (["ls"], 0),
        (["work"], "only with --ableton-live"),
    ],
    "trust": [([], 0), (["Serum 2 (vst3)", "--ours"], 0)],
    "round": [(["read", "song", "1"], 1)],
    "keep": [(["--check"], 0)],
    "speed": [([], 1)],  # the song has no plug-in to time
    "clean": [([], 0)],
    "fast": [([], 0)],
    "knobs": [([], 1)],  # it is in the Rust program only, and says so
    "status": [([], 0)],
}


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    return live_watch.watch(monkeypatch)


@pytest.fixture
def song(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """A song with a sound behind a Limiter of Live's that has a stand-in, and a MIDI track that nothing plays."""
    monkeypatch.setenv("ZPKT_SETS_DIR", str(tmp_path / "sets"))
    config.rig.cache_clear()
    source, _wav = a_set(tmp_path)
    tree = als.load(source)
    sound, limited = (t.find("DeviceChain/DeviceChain/Devices") for t in tree.iter("AudioTrack"))
    assert sound is not None and limited is not None
    sound.extend(limited)
    source.unlink()  # a set that is there is never written over
    als.save(tree, source)
    (tmp_path / "cases.json").write_text(json.dumps({"cases": {"one": []}}))
    with pytest.raises(SystemExit) as end:
        cli.main(["import", str(source), "--to", str(tmp_path / "proj")])
    assert not end.value.code
    project = runs.find("song")
    row = {"track": "au", "index": 0, "tag": "Limiter", "with": []}
    (project.dir / substitute.FILE).write_text(json.dumps([row]))
    return {"set": str(source), "tmp": str(tmp_path)}


def commands() -> set[str]:
    """The commands that `zpkt daw` has, from its own parser."""
    found: list[argparse.ArgumentParser] = []
    real = argparse.ArgumentParser.parse_args
    try:
        argparse.ArgumentParser.parse_args = lambda self, *_: found.append(self)  # type: ignore[method-assign,assignment]
        cli.parse_args([])
    finally:
        argparse.ArgumentParser.parse_args = real  # type: ignore[method-assign]
    (sub,) = [a for a in found[0]._actions if isinstance(a, argparse._SubParsersAction)]
    return set(sub.choices)


def test_every_command_is_tried() -> None:
    assert commands() == set(COMMANDS)


@pytest.mark.parametrize("command", COMMANDS)
def test_no_command_reaches_live(
    command: str, song: dict[str, str], reached: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    try:
        for asked, ends in COMMANDS[command]:
            with pytest.raises(SystemExit) as end:
                cli.main([command, *(word.format(**song) for word in asked)])
            code = end.value.code
            assert (ends in str(code)) if isinstance(ends, str) else (code or 0) == ends, f"{asked}: {code}"
            assert reached == [], f"zpkt daw {command} {' '.join(asked)}"
            told = capsys.readouterr()
            if ends != "only with --ableton-live":
                assert "--ableton-live" not in told.out + told.err + str(code), "nothing sends anybody to Live"
    finally:
        plan.use_trust(None)


def test_the_watch_sees_live_when_a_render_is_told_to_go(song: dict[str, str], reached: list[str]) -> None:
    """The test above proves something only when these ways are the ones to Live."""
    with pytest.raises((SystemExit, OSError)):
        cli.main(["render", "song", "--track", "au", "--ableton-live"])
    plan.use_trust(None)
    assert reached


def test_only_these_modules_know_how_to_reach_live() -> None:
    """The rest of zpkt.daw reads and writes Live's files, and nothing more."""
    doors = {"app_transport", "bounce", "export", "openset", "render", "rig", "session", "transport", "ui"}
    found = set()
    for file in SRC.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("zpkt.ableton_live"):
                names = {(node.module or "").rpartition(".")[2], *(a.name for a in node.names)}
                if names & doors:
                    found.add(file.name)
    assert found == {"lab.py", "livepatch.py", "validate.py"}
