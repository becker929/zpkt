"""Questions about the sound in `zpkt daw chat`, and loudness to reach, answered by measuring and with no model.

"Does the bass mask the kick in the drop?" goes to `zpkt daw hear`, in Rust (zpkt-words/src/hear.rs says what it can). It
says by the words alone whether the message is one of its own. Any other goes on to the model, as ever.

**What was measured stays on this machine.** Such a turn is marked `here`. When a later message goes to the model, what this
one said is left out, and so are the sizes of its edits (`left_here`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

Row = dict[str, Any]
Run = Callable[[Sequence[str], Callable[[str], object]], int]

# A message that has none of these is no question of this kind, so nobody has to be asked. What is one, Rust says.
MAYBE = re.compile(
    r"\?|\blufs\b|^\W*(?:(?:and|so|ok(?:ay)?|hey|now|but|also|then|wait)\W+)*(?:how|what|which|where|why|is|are|does|do|did|has|have|measure|check|tell)\b",
    re.I,
)
SPAN = re.compile(r"\b(\d+)\s*(?:-|\u2013|to|through|until)\s*(\d+)\b")
YES = re.compile(
    r"\W*(?:(?:yes|yeah|yep|yup|sure|ok(?:ay)?|please|go(?: ahead| for it)?|do (?:it|that)|sounds good|great)\b\W*)+(?:please)?\W*",
    re.I,
)
MOST_SAID = 40  # earlier messages that tell where a part of the song is


def ask(run: Run, folder: Path, words: str, said: Sequence[str], after_one: bool = False) -> Row | None:
    """The answer, or None: this asks nothing of the sound. {"text", "offer", "edits", "again"}, or {"failed"}.
    `after_one`: the message before was such a question, so "33 to 64" may tell where the drop is."""
    if not (MAYBE.search(words) or (after_one and SPAN.search(words))):
        return None
    return _heard(run, ["hear", "--json", *(f"--said={one}" for one in said), "--", str(folder), words])


def again(run: Run, folder: Path, asked: Row) -> str:
    """The same question once more, after its edits."""
    got = _heard(run, ["hear", "--json", f"--ask={json.dumps(asked)}", "--", str(folder)])
    return f"Now: {got['text']}" if got and got.get("text") else ""


def _heard(run: Run, argv: list[str]) -> Row | None:
    lines = list[str]()
    if run(argv, lines.append):
        return None  # no zpkt in Rust here
    for line in reversed(lines):
        if line.startswith('{"'):
            got: Row = json.loads(line)
            return got if got.pop("mine", False) else None
    return None


def said_before(prompts: Sequence[str]) -> list[str]:
    """The earlier messages that a question may need, the latest last: those with bars in them, and the last ones."""
    placed = [text for text in prompts[:-4] if SPAN.search(text)]
    return [*placed[-MOST_SAID:], *prompts[-4:]]


def left_here(edits: Sequence[Row]) -> str:
    """What the model hears of a turn like this: which tracks were changed, and no number that was measured."""
    kept = [{k: v for k, v in edit.items() if k not in ("by", "to", "hz", "db", "unit")} for edit in edits]
    made = "\n".join(json.dumps(edit, ensure_ascii=False) for edit in kept)
    return f"{made}\n(by a size that was measured)" if made else "(answered by measuring)"
