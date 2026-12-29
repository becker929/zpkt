"""What zpkt.daw measures goes into the audio log (zpkt.audio.audiolog), as every measurement of the sound does.

A render's files get the short sheet and the bar-by-bar loudness, under the set the project came from, the source
"daw" and the render's own fingerprint as the state. A check's numbers (our sound against Live's) go in as a
reading with the detail "check". Without the audio extra, or with no log to write to, nothing is written.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw.model import Project

SOURCE = "daw"
BEATS_PER_BAR = 4.0


def _log(file: Path | None) -> Any:
    from zpkt.audio import audiolog

    return audiolog.AudioLog(file or config.rig().data_dir / audiolog.FILE)


def set_name(project: Project) -> str:
    """The Live set the project came from (what the audio log files its sound under), else the project's name."""
    als = project.data.get("source", {}).get("als")
    return Path(als).stem if als else str(project.data["name"])


def bars(start: float, end: float) -> list[float]:
    return [start / BEATS_PER_BAR + 1, end / BEATS_PER_BAR]


def rendered(
    project: Project, what: str, path: Path, state: str | None, start: float, end: float, file: Path | None = None,
    blocks: bool = True,
) -> dict[str, Any]:  # fmt: skip
    """Measure one rendered file, write it to the audio log and answer its sheet ({} when it cannot be measured).
    `blocks`: with the numbers of each few bars, which nobody is told now."""
    try:
        from zpkt.audio import audiolog, brief
    except ImportError:
        return {}
    try:
        sheet: dict[str, Any] = brief.short_sheet(path)
    except brief.BriefError:
        return {}
    log, span = _log(file), bars(start, end)
    name = set_name(project)
    log.add_reading(
        set_name=name, what=what, source=SOURCE, detail="summary", numbers=sheet, file=str(path), bars=span,
        state=state,
    )  # fmt: skip
    if blocks and state and float(span[0]).is_integer():
        x, sr = brief.read(path)
        bar_s = BEATS_PER_BAR * 60.0 / project.tempo
        log.add_blocks(
            set_name=name, what=what, state=state, source=SOURCE,
            bars=audiolog.bar_blocks(x, sr, int(span[0]), bar_s),
        )  # fmt: skip
    return sheet


def checked(project: Project, result: dict[str, Any], file: Path | None = None) -> None:
    """One check's numbers (zpkt.daw.validate) into the audio log."""
    try:
        log = _log(file)
    except ImportError:
        return
    what = result["track"] + (f" / {result['device']}" if result.get("device") else "")
    log.add_reading(
        set_name=set_name(project), what=what, source=f"{SOURCE}-check", detail="check", numbers=result,
        bars=bars(float(result["start"]), float(result["end"])),
    )  # fmt: skip


def late(project: Project, found: dict[int, int], rate: int, file: Path | None = None) -> None:
    """How many samples late Live plays each return in the track it plays into (zpkt.daw.returns)."""
    try:
        log = _log(file)
    except ImportError:
        return
    for ident, samples in found.items():
        ret = project.track(ident)
        into = project.track(int(str(ret["out"]).split(":")[1]))
        log.add_reading(
            set_name=set_name(project), what=ret["name"], source=f"{SOURCE}-check", detail="delay",
            numbers={"late_samples": int(samples), "rate": rate, "into": into["name"]},
        )  # fmt: skip
