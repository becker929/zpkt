"""The words the person sees are the chosen ones (docs/words.md): no screen and no help text says an old one."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from zpkt.app import effects
from zpkt.app.bus import RENAMED, Bus, Command, Spec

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
