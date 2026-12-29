"""The post hoc model adapters of `zpkt daw say`: small rules that put right what the edit model gets wrong again and again.

The trained model stays as it is. A rule here looks at the words of the order after the model has answered. It corrects
the answer, or turns it down. When to add one, how, and when to take it out again: "Post hoc model adapters" in
README.md. These are not adapters in the sense of LoRA: nothing here is trained.
"""

from __future__ import annotations

import math
import re

from zpkt.daw.words import Said, Unclear

# ---- a mute or a cut? The model said "cut" for loose words ---------------------------------------------------------------

MUTING = {"mute", "mutes", "muted", "muting", "silence", "silenced", "silent"}
CLIPS = {"clip", "clips", "note", "notes", "delete", "deleted", "deleting", "erase", "erased"}
CUTTING = CLIPS | {
    "cut", "remove", "removed", "removing", "clear", "cleared", "clearing", "wipe", "strip", "chop", "trim", "slice", "rip",
    "empty", "emptied", "part", "parts",
}  # fmt: skip


def muted_or_cut(said: Said, do: str) -> str:
    """A mute and a cut both make bars silent, but an echo on the track rings on into a cut. So the words decide where
    they can: "delete the clips" is a cut, and "mute" is a mute. A loose word ("drop the hats in bars 17 to 24") is a
    mute, for it works on a group too. Where the words say both, the model's answer stands."""
    muting, clips = bool(said.words & MUTING), bool(said.words & CLIPS)
    if muting != clips:
        return "mute" if muting else "cut"
    return "mute" if do == "cut" and not said.words & CUTTING else do


# ---- where a fade starts and ends. The model took "from -20 dB" for the end ----------------------------------------------

ENDS = {  # the numbers of a fade that are certain: where it starts, and where it ends
    "from": re.compile(r"\b(?:from|start(?:s|ing)? (?:at|from))(?: about| around)? (?:minus )?[-+]?(\d+(?:\.\d+)?)", re.I),
    "to": re.compile(r"\bto(?: about| around)? (?:minus )?[-+]?(\d+(?:\.\d+)?)", re.I),
}  # fmt: skip


def right_end(text: str, name: str, value: float) -> None:
    """A fade from -20 dB is no fade to -20 dB, whatever the model says."""
    text = re.sub(r"\bbars? \d+ to \d+", "", text)
    told = {end: any(math.isclose(float(n), abs(value)) for n in rule.findall(text)) for end, rule in ENDS.items()}
    if told["to" if name == "from" else "from"] and not told[name]:
        raise Unclear(
            f"does the fade start or end at {value:g}? Say both, as in: from -12 dB to -6 dB over bars 9 to 16"
        )
