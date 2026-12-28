"""The guides point at files that are there. Dated journals and reports are left as they were written."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent.parent
LINK = re.compile(r"\]\(([^)\s]+)\)")
DATED = ("contrib/docs/journal/", "audio/mlab/reports/", "audio/mlab/spikes/")


def guides() -> list[str]:
    listed = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [name for name in listed.splitlines() if not name.startswith(DATED)]


def test_every_link_in_a_guide_leads_somewhere() -> None:
    found, checked = [], 0
    for name in guides():
        path = ROOT / name
        if not path.is_file():
            continue
        text = re.sub(r"```.*?```", "", path.read_text(), flags=re.DOTALL)
        for target in LINK.findall(text):
            place = target.split("#")[0]
            if not place or re.match(r"[a-z]+:", place) or place.startswith("/"):
                continue
            checked += 1
            if not (path.parent / place).exists():
                found.append(f"{name}: {target}")
    assert checked > 50, "the test found almost no links: its pattern is wrong"
    assert found == []


def test_both_agents_read_the_same_rules() -> None:
    """Claude Code reads CLAUDE.md, Gemini CLI reads AGENTS.md. One file holds the rules, so they can't drift apart."""
    assert (ROOT / "CLAUDE.md").read_text() == "@AGENTS.md\n"


def test_an_owners_own_guidance_is_loaded_and_stays_out_of_git(tmp_path: Path) -> None:
    """`make local-guidance` links one file under the two names that agents load, and git ignores both."""
    names = json.loads((ROOT / ".gemini" / "settings.json").read_text())["context"]["fileName"]
    assert names == ["AGENTS.md", "AGENTS.local.md"]
    assert "AGENTS.local.md" in (ROOT / "AGENTS.md").read_text()
    (tmp_path / "mine.md").write_text("only this way\n")
    make = ["make", "-s", "-C", str(tmp_path), "-f", str(ROOT / "Makefile"), "local-guidance"]
    assert subprocess.run([*make, "FROM=nothing.md"], capture_output=True).returncode != 0
    for _ in range(2):  # a second run changes nothing
        subprocess.run([*make, "FROM=mine.md"], check=True, capture_output=True)
    for name in ("AGENTS.local.md", "CLAUDE.local.md"):
        assert (tmp_path / name).read_text() == "only this way\n"
        assert subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode == 0
    (tmp_path / "CLAUDE.local.md").unlink()
    (tmp_path / "CLAUDE.local.md").write_text("written by hand\n")
    assert subprocess.run([*make, "FROM=mine.md"], capture_output=True).returncode != 0
    assert (tmp_path / "CLAUDE.local.md").read_text() == "written by hand\n"


def test_contrib_guidance_is_not_loaded_for_everyone() -> None:
    """Gemini CLI loads every AGENTS.md below the root, so one in contrib would be a rule for every clone."""
    listed = subprocess.run(["git", "ls-files", "*AGENTS*.md", "*CLAUDE.md"], cwd=ROOT, capture_output=True, text=True)
    assert [n for n in listed.stdout.splitlines() if n.startswith("contrib/")] == []


def test_both_ways_to_work_stand_side_by_side() -> None:
    for name in ("README.md", "AGENTS.md", "docs/agent-quickstart.md", "docs/getting-started.md"):
        text = (ROOT / name).read_text()
        assert "zpkt daw" in text and "zpkt ableton_live" in text, name
