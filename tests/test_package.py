"""One package, one command: what skills and habits rely on."""

from __future__ import annotations

import importlib
import importlib.util
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

from zpkt import program

BIN = Path(sys.executable).parent


@pytest.mark.parametrize(("script", "says"), [("zpkt", "zpkt COMMAND"), ("zpkt-python", "zpkt COMMAND")])
def test_each_console_script_is_installed_and_prints_help(script: str, says: str) -> None:
    res = subprocess.run([str(BIN / script), "--help"], capture_output=True, text=True, env={"COLUMNS": "200"})
    assert res.returncode == 0, res.stderr
    assert says in res.stdout


def test_zpkt_is_the_program_in_rust_where_that_was_built(tmp_path: Path) -> None:
    """`uv sync` may put Python's command in the place of the program (`make rust`). It starts the program then."""
    built = tmp_path / "bin/zpkt-rust"
    built.parent.mkdir()
    built.write_text('#!/bin/sh\necho "rust: $*"\n')
    built.chmod(0o755)

    def said(entry: str, **env: str) -> str:
        code = f"import sys; from zpkt import start; sys.prefix = {str(tmp_path)!r}; sys.argv = ['zpkt', '--help']; start.{entry}()"
        kept = {name: value for name, value in os.environ.items() if name != "ZPKT_DAW_RUST"}
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=kept | env).stdout

    assert said("main") == "rust: --help\n"
    assert "usage: zpkt COMMAND" in said("main", ZPKT_DAW_RUST="off")
    assert "usage: zpkt COMMAND" in said("only_python")
    built.unlink()
    assert "usage: zpkt COMMAND" in said("main")


def test_the_command_that_python_installs_is_not_the_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "zpkt"
    monkeypatch.setenv("ZPKT_PROGRAM", str(file))
    monkeypatch.delenv("ZPKT_DAW_RUST", raising=False)
    assert program.in_rust() is None
    file.write_text('#!/bin/sh\nexec /there/zpkt "$@"\n')
    file.chmod(0o755)
    assert program.in_rust() == file
    monkeypatch.setenv("ZPKT_DAW_RUST", "off")
    assert program.in_rust() is None
    monkeypatch.delenv("ZPKT_DAW_RUST")
    file.write_text("#!/there/bin/python\nimport sys\nfrom zpkt.start import main\n")
    assert program.in_rust() is None


def _words(text: str) -> list[str]:
    """Help text without its box drawing and padding (rich pads the box to the usage line's length)."""
    return [w for w in text.split() if w.strip("─│╭╮╰╯")]


def test_zpkt_refuses_an_unknown_part() -> None:
    res = subprocess.run([str(BIN / "zpkt"), "eyes"], capture_output=True, text=True)
    assert res.returncode == 2 and "ableton_live" in res.stdout and "audio" in res.stdout


@pytest.mark.parametrize("part", ["ableton_live", "audio"])
def test_each_part_prints_help(part: str) -> None:
    res = subprocess.run([str(BIN / "zpkt"), part, "--help"], capture_output=True, text=True, env={"COLUMNS": "200"})
    assert res.returncode == 0 and f"zpkt {part}" in res.stdout, res.stderr


@pytest.mark.parametrize("old", ["hands", "ears", "mlab", "zpkt.live"])
def test_the_old_names_are_gone(old: str) -> None:
    assert importlib.util.find_spec(old) is None and not (BIN / old).exists()


def test_the_watchdogs_launch_file_runs_a_command_that_exists() -> None:
    """launchd runs lib/rig's plist with nobody watching: a renamed command would only fail in its log."""
    root = Path(__file__).resolve().parents[1]
    plist = plistlib.loads((root / "lib" / "rig" / "me.anthonybecker.zpkt-watch.plist").read_bytes())
    program, *args = plist["ProgramArguments"]
    assert program.endswith("/.venv/bin/zpkt")
    res = subprocess.run([str(BIN / "zpkt"), *args, "--help"], capture_output=True, text=True, env={"COLUMNS": "200"})
    assert res.returncode == 0 and "rig watch" in res.stdout, res.stdout + res.stderr


def test_live_imports_nothing_from_audio() -> None:
    """zpkt[ableton_live] installs without the audio extra, so the live CLI must not import its libraries."""
    code = (
        "import sys, zpkt.ableton_live.cli, zpkt.ableton_live.testing.fakelive, zpkt.ableton_live.state;"
        "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('scipy', 'librosa', 'pyloudnorm', 'onnxruntime')"
        " or m.startswith('zpkt.audio'));"
        "print(bad); sys.exit(1 if bad else 0)"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr


def test_python_m_runs_the_meters_command() -> None:
    for module in ("zpkt.audio.meters",):
        res = subprocess.run([sys.executable, "-m", module, "--help"], capture_output=True, text=True)
        assert res.returncode == 0 and "usage:" in res.stdout, (module, res.stderr)


def test_zpkt_app_starts_the_app() -> None:
    """`zpkt app` was reserved ("not built yet") until the desk's server moved in (24 Nov 2026)."""
    import zpkt.app

    res = subprocess.run([str(BIN / "zpkt"), "app", "--help"], capture_output=True, text=True)
    assert res.returncode == 0 and "--adapters" in res.stdout and "--port" in res.stdout
    usage = subprocess.run([str(BIN / "zpkt")], capture_output=True, text=True).stdout
    assert "app" in usage and "reserved" not in usage and "not built" not in usage
    assert zpkt.app.__doc__ and "only door to Live" in zpkt.app.__doc__


def test_zpkt_live_reaches_the_live_group_without_saying_live_twice() -> None:
    from zpkt.cli import live_args

    commands, live_commands = ["ableton_live", "rig", "record"], ["ping", "exec", "state"]
    assert live_args(["ping"], commands, live_commands) == ["ableton_live", "ping"]
    assert live_args(["exec", "--json", "result = 1"], commands, live_commands) == [
        "ableton_live",
        "exec",
        "--json",
        "result = 1",
    ]
    assert live_args(["ableton_live", "ping"], commands, live_commands) == ["ableton_live", "ping"]
    assert live_args(["rig", "check"], commands, live_commands) == ["rig", "check"]
    assert live_args(["--help"], commands, live_commands) == ["--help"]
    assert live_args([], commands, live_commands) == []
    assert live_args(["record"], commands, [*live_commands, "record"]) == [
        "record"
    ]  # zpkt.ableton_live's own command wins


def test_zpkt_ableton_live_ping_help_does_not_say_live_twice() -> None:
    env = {"COLUMNS": "200"}
    short = subprocess.run(
        [str(BIN / "zpkt"), "ableton_live", "ping", "--help"], capture_output=True, text=True, env=env
    )
    long = subprocess.run(
        [str(BIN / "zpkt"), "ableton_live", "ableton_live", "ping", "--help"], capture_output=True, text=True, env=env
    )
    assert short.returncode == 0, short.stderr
    assert "Usage: zpkt ableton_live ping" in short.stdout and "ableton_live ableton_live" not in short.stdout
    assert short.stdout == long.stdout.replace("zpkt ableton_live ableton_live ping", "zpkt ableton_live ping")


def test_no_live_command_shares_a_name_with_a_top_command() -> None:
    import typer

    from zpkt.ableton_live.cli import app

    group = typer.main.get_group(app)
    assert not set(group.commands) & set(group.commands["ableton_live"].commands)  # type: ignore[attr-defined]
