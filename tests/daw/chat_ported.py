"""Which chat in Python the chat in Rust was ported from (zpkt-daw/crates/zpkt-chat).

The chat gets its new kinds of edits in Python first, by several people at once. Then they are ported in one go. So the tests
that hold the two against each other run while Python's files are those that were ported, and step aside while they are newer.
After a port: `uv run python -m tests.daw.chat_ported COMMIT` writes the files' marks down anew."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).parents[2]
MARKS = REPO / "zpkt-daw/crates/zpkt-chat/ported.json"


def files() -> list[str]:
    """Every file of the chat, a kind of edit that came since too."""
    parts = [*(REPO / "src/zpkt/daw").glob("chat*.py"), *(REPO / "src/zpkt/app/static/chat").iterdir()]
    more = ["src/zpkt/daw/openrouter.py", "src/zpkt/daw/offline.py", "src/zpkt/app/chat_page.py",
            "src/zpkt/daw/timeline.py", "src/zpkt/app/outline.py"]  # fmt: skip
    return sorted([*(str(part.relative_to(REPO)) for part in parts), *more])


def marks() -> dict[str, str]:
    return {file: hashlib.sha256((REPO / file).read_bytes()).hexdigest()[:16] for file in files()}


def newer() -> list[str]:
    """The files that were changed since the port."""
    held = json.loads(MARKS.read_text())["files"]
    return [file for file, mark in marks().items() if held.get(file) != mark]


if __name__ == "__main__":
    MARKS.write_text(json.dumps({"commit": sys.argv[1], "files": marks()}, indent=2) + "\n")
