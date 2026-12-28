"""The words the person sees are the chosen ones (docs/words.md): no screen and no help text says an old one."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from zpkt.ableton_live.cli import app as live_app
from zpkt.app import effects, songbuild_cli
from zpkt.app import parse_args as parse_app_args
from zpkt.app.bus import RENAMED, Bus, Command, Spec
from zpkt.daw import cli as daw_cli

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "src" / "zpkt" / "app" / "static"
SCREENS = [p for p in STATIC.rglob("*") if p.suffix in (".html", ".js") and "vendor" not in p.parts]
OLD_DESK = ROOT / "contrib" / "mixdesk" / "static" / "index.html"
COMMENT = re.compile(r"/\*.*?\*/|<!--.*?-->|(?<![:\"'`\\])//[^\n]*", re.DOTALL)

# Where an old word is no text to read: a route, a key, a block's name in an old transcript, a folder's name.
KEYS = re.compile(
    r"/api/surface/\w+|[\"']surface[\"']|zpkt-surface|\.surface\b|project's surfaces folder|to the surfaces folder"
)


def left(path: Path, word: str) -> list[str]:
    """The lines of a page or a script that still say the word, its comments and keys aside."""
    source = COMMENT.sub("", path.read_text())
    return [ln.strip() for ln in source.splitlines() if re.search(rf"\b{word}\b", KEYS.sub("", ln), re.IGNORECASE)]


@pytest.mark.parametrize("path", [*SCREENS, OLD_DESK], ids=lambda p: p.name)
def test_a_set_of_controls_is_a_page_on_every_screen(path: Path) -> None:
    assert left(path, "surfaces?") == []


def test_the_reader_of_screens_finds_an_old_word(tmp_path: Path) -> None:
    """The test above can fail: it reads tags, labels and messages, and passes over comments and keys."""
    page = tmp_path / "page.html"
    page.write_text(
        "<!-- a surface --><h3>Surfaces</h3>\n// a surface\n/* a\nsurface */\nsay(`No surface ${x}`);\n"
        'post("/api/surface/save", {t: "surface"}, pg.surface);'
    )
    assert left(page, "surfaces?") == ["<h3>Surfaces</h3>", "say(`No surface ${x}`);"]


def test_the_agent_says_page_to_the_person() -> None:
    guide = (STATIC / "ask" / "agent-guide.md").read_text()
    assert '**Say "page" to the person**' in guide


def test_a_command_still_answers_to_its_old_name() -> None:
    """The old name runs the same command, with the new name's checks, and is not in the list of commands."""
    for old, new in RENAMED.items():
        asked: list[Command] = []
        bus = Bus()
        bus.register(new, Spec(lambda cmd, asked=asked: (asked.append(cmd), (200, {"ok": True}))[1], "make"))
        assert bus.submit(Command(old, args={"a": 1})) == (200, {"ok": True})
        assert [(c.kind, c.args) for c in asked] == [(new, {"a": 1})] and bus.kinds() == [new]
        assert new in effects.EFFECTS and old not in effects.EFFECTS
        assert bus.log[-1]["kind"] == new


# The commands of `zpkt ableton_live` that have a new name: the new one -> the old one, which still works.
COMMANDS = {("sound-test",): ("panel",), ("ableton_live", "checkpoint"): ("ableton_live", "state")}


def help_of(*words: str) -> str:
    result = CliRunner().invoke(live_app, [*words, "--help"], prog_name="zpkt", env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    return result.output


@pytest.mark.parametrize(("new", "old"), COMMANDS.items(), ids=lambda words: " ".join(words))
def test_an_old_command_is_the_new_one_and_is_not_listed(new: tuple[str, ...], old: tuple[str, ...]) -> None:
    listed = {line.split()[0] for line in help_of(*new[:-1]).splitlines() if line.startswith("  ") and line.split()}
    assert new[-1] in listed and old[-1] not in listed
    assert help_of(*old).splitlines()[1:] == help_of(*new).splitlines()[1:]  # all but the line with its name


def helps(command: typer.core.TyperCommand | typer.core.TyperGroup, name: str) -> Iterator[tuple[str, str]]:
    """Every command's own help and its options', by the command's name."""
    yield name, " ".join([command.help or "", *(getattr(p, "help", None) or "" for p in command.params)])
    for sub, inner in getattr(command, "commands", {}).items():
        yield from helps(inner, f"{name} {sub}")


def test_no_help_text_says_an_old_word() -> None:
    old = re.compile(r"\bpanels?\b(?! (NAME|nd-))|\b(mix|a|the|compare) states?\b", re.IGNORECASE)
    said = {name: old.findall(text) for name, text in helps(typer.main.get_command(live_app), "zpkt")}
    assert len(said) > 60 and {name for name, found in said.items() if found} == set()


def test_the_daws_help_says_renderer(capsys: pytest.CaptureFixture[str]) -> None:
    said = str(daw_cli.__doc__)
    for words in ([], ["plan"], ["render"], ["trust"], ["check"], ["lab"], ["round"], ["set"], ["list"]):
        with pytest.raises(SystemExit):
            daw_cli.parse_args([*words, "--help"])
        said += capsys.readouterr().out
    assert "renderer" in said and "engine" not in said.lower()


def test_a_song_spec_goes_to_motl_and_the_old_option_still_works(tmp_path: Path) -> None:
    text = dict(helps(typer.main.get_command(songbuild_cli.app), "zpkt build"))
    said = " ".join(text.values()).replace("zpkt.engine", "").replace("`engine` takes", "")  # MotL's own program
    assert "--motl" in said and "engine" not in said.replace("--engine", "").lower()
    assert "--engine" not in CliRunner().invoke(songbuild_cli.app, ["run", "--help"], env={"COLUMNS": "200"}).output
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"id": "words", "bars": 200}))
    now, before = (CliRunner().invoke(songbuild_cli.app, ["check", way, str(spec)]) for way in ("--motl", "--engine"))
    assert now.output == before.output and "'bars'" not in now.output
    assert "'bars'" in CliRunner().invoke(songbuild_cli.app, ["check", str(spec)]).output


def test_no_command_and_no_message_says_pager(capsys: pytest.CaptureFixture[str]) -> None:
    """The script in Live is the MiniLab link. Its file and its name inside Live keep the old word."""
    with pytest.raises(SystemExit):
        parse_app_args(["--help"])
    assert "MiniLab link" in " ".join(capsys.readouterr().out.split())
    old = re.compile(r"(?<![\w`'\"/$#.])pagers?\b(?!\.|_|-|`)", re.IGNORECASE)
    sources = [p for p in (ROOT / "src" / "zpkt").rglob("*.py") if p.name != "bus.py"]
    assert [f"{p.name}: {ln.strip()}" for p in sources for ln in p.read_text().splitlines() if old.search(ln)] == []


def test_no_message_names_a_removed_command() -> None:
    """`hands`, `ears` and `mlab` were commands until 27 December 2026. What the code says must not send anyone there."""
    old = re.compile(r"""[`'" ](hands|ears|mlab) (command|reads|live|panel|plan|hyp|refs|probe)\b""")
    package = ROOT / "src" / "zpkt"
    found = [
        f"{path.relative_to(package)}:{n}: {line.strip()}"
        for path in sorted(package.rglob("*.py"))
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if old.search(line)
    ]
    assert found == []
