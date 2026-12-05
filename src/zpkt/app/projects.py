"""Projects: one record from its first sound to its release (Anthony, 4 December 2026).

Three levels. A project is one record. A step is one of the workflow's seven (zpkt.live.library.workflow), with
one working set. A version is one attempt inside a step (zpkt.app.moves_commands keeps the collage's).

Live sees nothing unusual: a project is an ordinary Live project folder in the rig's projects folder
(`Rig.projects`), with ordinary sets in it. Our own files lie beside Live's and are never written into them:

    <projects>/<id>/
      project.toml              title, state, the step in front, the set of each step
      <set>.als                 the sets, at the top of the folder as Live keeps them
      Samples/  Backup/         Live's own
      steps/<step>/             what the app keeps for that step (the collage's tray, clips and versions)

project.toml:

    title = "HW003"
    state = "open"              # or "released", "shelved"
    step = "collage"            # the step in front
    [steps.collage]
    set = "song_HW003_collage"  # a set's name; its file is in this folder, or still in sets_dir

A set's name tells it apart across projects, so a set is found by name alone (`Rig.set_path`), wherever it is.
A set that no project names is a song as before: its step files stay in `<sets_dir>/collage/<set>/`.

`project.list` is a read (`GET /api/projects`): every project with its steps, and the one Live's set belongs to.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.app import effects
from zpkt.app.bus import Command, Reply
from zpkt.live import config
from zpkt.live.library import workflow

if TYPE_CHECKING:
    from zpkt.app.bus import Bus
    from zpkt.app.desk import Desk

FILE = "project.toml"
STEPS: tuple[str, ...] = tuple(workflow.BY_KEY)
STATES = ("open", "released", "shelved")
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")


def read(folder: Path) -> dict[str, Any] | None:
    """One project: {"id", "title", "state", "step", "steps": {key: set name}, "folder"}. None when the folder has
    no project.toml that can be read, or its name is no id."""
    if not ID.fullmatch(folder.name):
        return None
    try:
        raw = tomllib.loads((folder / FILE).read_text())
    except (OSError, ValueError):
        return None
    listed = raw.get("steps")
    steps = {
        key: str(row["set"])
        for key, row in (listed.items() if isinstance(listed, dict) else [])
        if key in STEPS and isinstance(row, dict) and isinstance(row.get("set"), str) and row["set"]
    }
    step = raw.get("step")
    state = raw.get("state")
    return {
        "id": folder.name,
        "title": str(raw.get("title") or folder.name),
        "state": state if state in STATES else "open",
        "step": step if step in STEPS else next(iter(steps), STEPS[0]),
        "steps": steps,
        "folder": folder,
    }


def every() -> list[dict[str, Any]]:
    """The projects in the rig's projects folder, by id."""
    try:
        folders = sorted(f for f in config.rig().projects.iterdir() if f.is_dir())
    except OSError:
        return []
    return [p for p in map(read, folders) if p is not None]


def of_set(name: str) -> tuple[dict[str, Any], str] | None:
    """The project and the step a set belongs to, or None for a set no project names."""
    for project in every():
        for step, set_name in project["steps"].items():
            if set_name == name:
                return project, step
    return None


def step_dir(set_name: str) -> Path:
    """Where the app keeps a set's own files (the collage's tray, clips and versions): the step's folder of its
    project, else `<sets_dir>/collage/<set>` as before there were projects."""
    found = of_set(set_name)
    if found is None:
        return config.rig().sets_dir / "collage" / set_name
    project, step = found
    return Path(project["folder"]) / "steps" / step


def listing(front: str) -> dict[str, Any]:
    """Every project with its seven steps, and the one the set `front` belongs to."""
    rig = config.rig()
    current = None
    rows = []
    for project in every():
        steps = []
        for key in STEPS:
            set_name = project["steps"].get(key)
            here = bool(set_name) and set_name == front
            if here:
                current = project["id"]
            steps.append(
                {
                    "key": key,
                    "title": workflow.BY_KEY[key].name,
                    "numeral": workflow.BY_KEY[key].numeral,
                    "set": set_name,
                    "exists": bool(set_name) and rig.set_path(set_name).is_file(),
                    "front": key == project["step"],
                    "open": here,
                }
            )
        rows.append({"id": project["id"], "title": project["title"], "state": project["state"], "steps": steps})
    return {"current": current, "set": front, "projects": rows}


def project_list(desk: Desk, cmd: Command) -> Reply:
    return 200, {"ok": True, **listing(desk.settings.set_name)}


COMMANDS = {"project.list": project_list}


def register(bus: Bus, desk: Desk) -> None:
    for kind, handler in COMMANDS.items():

        def run(cmd: Command, handler: Any = handler) -> Reply:
            reply: Reply = handler(desk, cmd)
            return reply

        effects.register(bus, kind, run, touches_live=False)
