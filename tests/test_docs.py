"""The guides point at files that are there. Dated journals and reports are left as they were written."""

from __future__ import annotations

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
