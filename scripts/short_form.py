"""The same answers in fewer tokens, to see whether a model can write them as well and sooner.

    {"edits":[{"do":"level","track":"Hats","by":-3,"bars":[33,48]},{"do":"eq","track":"Bass","band":"hp","hz":120}]}
    level|Hats|-3|@33-48
    eq|Bass|hp|120

One line for each edit, its fields in the order of `say_several.EDITS`. A change has its sign, a new value a "=": "+2",
"=-12". What is left out stays out at the end, or is empty in between. No edit is "-". `longer` gives back the JSON that
zpkt reads, so nothing after the model knows the difference. `grammar` lets a llama-server write nothing else.
"""

from __future__ import annotations

import json
from typing import Any

from zpkt.daw import orders, say_several

Edit = dict[str, Any]
FIRST = (
    "Write the edits this message asks for, one a line, in order. Copy its numbers. "
    "If a part is unclear, ask. If zpkt has no edit for a part, say cannot."
)
NOTHING = "-"


def _number(value: Any) -> str:
    return f"{value:g}" if abs(value) < 1e5 else str(value)


def _slots(do: str) -> list[str]:
    """The fields of an edit but its bars, which come last."""
    return [name.rstrip("?") for name in say_several.EDITS[do].split() if name.rstrip("?") not in ("bars",)]


def _line(edit: Edit) -> str:
    out = [edit["do"]]
    for name in _slots(edit["do"]):
        if name == "by|to":
            out.append(f"{edit['by']:+g}" if "by" in edit else f"={_number(edit['to'])}")
        elif name in edit:
            out.append(
                _number(edit[name]) if isinstance(edit[name], int | float) else str(edit[name]).replace("|", "/")
            )
        else:
            out.append("")
    while out[-1] == "":
        out.pop()
    if "bars" in edit:
        out.append(f"@{edit['bars'][0]}-{edit['bars'][1]}")
    return "|".join(out)


def shorter(edits: list[Edit]) -> str:
    return "\n".join(map(_line, edits)) or NOTHING


def _value(text: str) -> float | int:
    value = float(text)
    return int(value) if value.is_integer() else value


def _edit(line: str) -> Edit:
    do, *rest = line.split("|")
    out: Edit = {"do": do}
    if rest and rest[-1].startswith("@"):
        first, last = rest.pop()[1:].split("-")
        out["bars"] = [int(first), int(last)]
    for name, text in zip(_slots(do), rest, strict=False):
        if not text:
            continue
        if name == "by|to":
            out["to" if text[0] == "=" else "by"] = _value(text.lstrip("="))
        elif name in ("far", "hz", "db", "from", "to", "goal"):
            out[name] = _value(text)
        else:
            out[name] = text
    return out


def longer(text: str) -> str:
    """The JSON of a short answer. A line that is none stays as an edit that nobody knows, and is refused."""
    out = list[Edit]()
    for line in text.strip().splitlines():
        if line.strip() == NOTHING:
            continue
        try:
            out.append(_edit(line.strip()))
        except (ValueError, KeyError, IndexError):
            out.append({"do": "?"})
    return json.dumps({"edits": out}, separators=(",", ":"), ensure_ascii=False)


def messages(song: say_several.Song, text: str) -> list[dict[str, str]]:
    said = say_several.messages(song, text)
    return [{**said[0], "content": said[0]["content"].replace(say_several.FIRST, FIRST)}, said[1]]


def grammar(song: say_several.Song) -> str:
    """What a llama-server may write for this song (GBNF)."""

    def one_of(names: list[str]) -> str:
        return "(" + " | ".join(json.dumps(name.replace("|", "/"), ensure_ascii=False) for name in names) + ")"

    kinds = {
        "track": one_of([*song.tracks, *song.returns]), "return": one_of(song.returns or ["?"]), "by|to": "(signed | set)",
        "side": one_of(["left", "right", "center"]), "band": one_of(list(orders.BANDS)), "for": one_of(["amount", "meaning"]),
        "goal": "whole", "part": "words",
    }  # fmt: skip
    lines = list[str]()
    for do, fields in say_several.EDITS.items():
        if (not song.returns and "return" in fields.split()) or do == "knob":
            continue
        out = f'"{do}"'
        names = [name for name in fields.split() if name.rstrip("?") != "bars"]
        for k, name in enumerate(names):
            kind = kinds.get(name.rstrip("?"), "number")
            if name.endswith("?") and k + 1 < len(names):  # it is empty, because another one follows
                out += f' "|" {kind}?'
            else:
                out += f' ("|" {kind})?' if name.endswith("?") else f' "|" {kind}'
        if "bars" in fields.split() or "bars?" in fields.split():
            out += " bars" + ("?" if "bars?" in fields.split() else "")
        lines.append(out)
    for track, held in song.devices.items():
        for device, names in held.items():
            if names:
                lines.append(
                    f'"knob|{json.dumps(track, ensure_ascii=False)[1:-1]}|{json.dumps(device, ensure_ascii=False)[1:-1]}|" {one_of(names)} "|" (signed | set) bars?'
                )
    return "\n".join(
        [
            f'root ::= "{NOTHING}" | line ("\\n" line){{0,{say_several.MOST - 1}}}',
            "line ::= " + " | ".join(f"l{n}" for n in range(len(lines))),
            *(f"l{n} ::= {line}" for n, line in enumerate(lines)),
            'bars ::= "|@" whole "-" whole',
            "whole ::= [1-9] [0-9]{0,3}",
            'number ::= "-"? [0-9]{1,5} ("." [0-9]{1,2})?',
            'signed ::= ("+" | "-") [0-9]{1,5} ("." [0-9]{1,2})?',
            'set ::= "=" number',
            "words ::= [^|\\n]{1,300}",
        ]
    )
