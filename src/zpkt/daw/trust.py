"""Which plug-ins, and which of Live's own devices, the renderer may do itself: the ones whose sound has been checked
against Live's.

    trust.load()                      # {"Dist COLDFIRE (vst2)": {"ours": True, "checks": 3, "worst": "exact", ...}}
    trust.update(results)             # after zpkt.daw.validate.plugins: fold the new verdicts in

The rule: a plug-in is ours when every check of it so far passed ("exact", "inaudible", or "same sound" for a
plug-in that does not repeat itself in Live either). One failed check, or no check at all, and its stages are
patched out to Live, which is always right. The file is the rig's (<data_dir>/daw/trust.json), not a project's:
a plug-in proven on one song is proven on the next. `set_override` lets a person decide the other way.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw.model import Device

PASSING = ("exact", "inaudible", "same sound")
ORDER = ("exact", "inaudible", "same sound", "close", "differs")


def path() -> Path:
    return config.rig().data_dir / "daw" / "trust.json"


def key(device: Device) -> str:
    """The name a device earns trust under: a plug-in by its name and kind, a device of Live's that the renderer has
    its own version of (zpkt.daw.native) by what it is, whatever its track calls it."""
    if device.get("native") is not None and device["kind"] == "live":
        return f"{device['tag']} (native)"
    return f"{device['name']} ({device['kind']})"


def load(file: Path | None = None) -> dict[str, Any]:
    file = file or path()
    try:
        return dict(json.loads(file.read_text()))
    except (OSError, ValueError):
        return {}


def _rank(verdict: str) -> int:
    return next((i for i, name in enumerate(ORDER) if verdict.startswith(name)), len(ORDER))


def update(results: Iterable[dict[str, Any]], file: Path | None = None) -> dict[str, Any]:
    """Fold plug-in check results (zpkt.daw.validate.plugins) into the trust file and answer it."""
    file = file or path()
    book = load(file)
    for r in results:
        name = r.get("key") or f"{r['device']} ({r['kind']})"
        row = book.setdefault(name, {"checks": {}, "override": None})
        row["checks"][f"{r['track']}|{r['index']}|{r['start']:g}-{r['end']:g}"] = {
            "verdict": r["verdict"],
            "residual_db": r.get("residual_db"),
            "band_max_db": r.get("band_max_db"),
            "at": r.get("at"),
        }
    for row in book.values():
        verdicts = [c["verdict"] for c in row["checks"].values() if c["verdict"] != "silent"]  # silence proves nothing
        row["worst"] = max(verdicts, key=_rank) if verdicts else "unchecked"
        passed = bool(verdicts) and all(v.startswith(PASSING) for v in verdicts)
        row["ours"] = passed if row.get("override") is None else bool(row["override"])
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(book, indent=1, sort_keys=True))
    return book


def set_override(name: str, ours: bool | None, file: Path | None = None) -> dict[str, Any]:
    """A person's decision for one plug-in ("Serum 2 (vst3)"): True hosts it, False sends it to Live, None goes
    back to what the checks say."""
    file = file or path()
    book = load(file)
    book.setdefault(name, {"checks": {}})["override"] = ours
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(book, indent=1, sort_keys=True))
    return update([], file)


def trusted(file: Path | None = None) -> set[str]:
    return {name for name, row in load(file).items() if row.get("ours")}


def set_aside(file: Path | None = None) -> set[str]:
    """The plug-ins that a person said the renderer is not to host."""
    return {name for name, row in load(file).items() if row.get("override") is False}
