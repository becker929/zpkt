"""The way back: what a History row can hold, and the one function that puts it in Live.

A row holds the values it moved ("moves") and a batch's devices ("devices"). Those two go together, since a value may
sit on a device that comes or goes (zpkt.app.change.replay). Anything else a row holds is a `Part`
(zpkt.app.history): one object that knows how to take it back as one act and how to put it in Live.

A new kind of change needs three things, all beside its own commands: a row (`History.keep`), a `Part` for the field
that holds it, and its name in PARTS. Undo, redo and "Go back" then all have it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from zpkt.app import change, collage_commands, history, line_commands, steps_commands
from zpkt.app.history import Entry, Part

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

# In the order they are put back.
PARTS: tuple[Part, ...] = (steps_commands.SPANS, collage_commands.LANES, collage_commands.FX, line_commands.LINE)


def put(desk: Desk, pairs: list[list[Any]], entry: Entry | None, *, forward: bool) -> tuple[list[str], list[str]]:
    """Make Live hold a row's far side (`forward`: a redo, a going back) or its near one (an undo). `pairs` are the
    values to write, as History gave them; `entry` is the row (None: values alone). Returns the keys Live did not
    take, and what else could not be done, in words."""
    held = entry or {}
    devices = held.get("devices") or []
    missing, notes = change.replay(desk, pairs, devices if forward else history.turned(devices))
    for part in PARTS:
        if held.get(part.key):
            notes = [*notes, *part.put(desk, held, forward)]
    return missing, notes
