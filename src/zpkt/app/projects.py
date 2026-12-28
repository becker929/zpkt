"""Projects: one record from its first sound to its release (Anthony, 4 December 2026).

Three levels. A project is one record. A step is one of the workflow's seven (zpkt.ableton_live.library.workflow), with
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
`project.open {id, step}` opens a step's set, and `project.advance` starts the next step of the project Live's set
belongs to: the set as it stands is saved and copied to `song_<id>_<step>.als` beside it, project.toml names it and
puts that step in front, and Live opens it. So the next step begins with what this one handed over, and this step's
set stays as it was. Both are moves for the person only, as the songs' are (zpkt.app.songs): they change which set
Live has, so the wrong-set check lets them through.
"""

from __future__ import annotations

import json
import re
import shutil
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.ableton_live import config, session
from zpkt.ableton_live.library import workflow
from zpkt.app import effects
from zpkt.app.bus import BadRequest, Command, Reply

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


def write(project: dict[str, Any]) -> None:
    """project.toml from the model (the file holds nothing else)."""
    q = json.dumps  # a TOML basic string is written as a JSON one
    lines = [f"title = {q(project['title'])}", f"state = {q(project['state'])}", f"step = {q(project['step'])}"]
    for key in STEPS:
        if key in project["steps"]:
            lines += ["", f"[steps.{key}]", f"set = {q(project['steps'][key])}"]
    path = Path(project["folder"]) / FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(path)


def step_title(project: dict[str, Any], step: str) -> str:
    return f"{project['title']} {workflow.BY_KEY[step].numeral} {workflow.BY_KEY[step].name}"


def project_open(desk: Desk, cmd: Command) -> Reply:
    """Open the set of a project's step: {"id", "step"}; no step: the one it is at. The step becomes the one in front."""
    from zpkt.app import songs

    ident, step = cmd.args.get("id"), cmd.args.get("step")
    if not isinstance(ident, str) or not ident:
        raise BadRequest(
            f"say which project with 'id'; the projects are {', '.join(p['id'] for p in every()) or 'none'}"
        )
    project = next((p for p in every() if p["id"] == ident), None)
    if project is None:
        raise BadRequest(f"no project {ident!r}; the projects are {', '.join(p['id'] for p in every()) or 'none'}")
    if step is None:  # no step named: the step the project is at (an agent, the monkey, a lab copy say only the id)
        step = project.get("step")
    name = project["steps"].get(step) if isinstance(step, str) else None
    if not name:
        raise BadRequest(f"{project['id']} has no set for the step {step!r}; it has {', '.join(project['steps'])}")
    if not config.rig().set_path(name).is_file():
        raise BadRequest(f"the set {name} of {project['id']}'s step {step} has no file")
    data = songs.read_index()
    if songs.entry(data, name) is None:  # the songs' list learns it; `current` moves only once it is open
        data["songs"].append({"name": name, "title": step_title(project, str(step)), "desk": False})
        songs.write_index(data)
    more = {"unsaved": "discard"} if cmd.args.get("unsaved") == "discard" else {}
    code, body = songs.song_open(desk, Command("song.open", cmd.who, {"name": name, **more}))
    if code == 200 and project["step"] != step:
        project["step"] = step
        write(project)
    return code, ({**body, **listing(desk.settings.set_name)} if code == 200 else body)


def project_advance(desk: Desk, cmd: Command) -> Reply:
    """Start the next step of the project Live's set belongs to, from the set as it stands."""
    from zpkt.app import songs

    rig = config.rig()
    was = desk.settings.set_name
    found = of_set(was)
    if found is None:
        raise BadRequest(f"{was} belongs to no project")
    project, step = found
    at = STEPS.index(step)
    if at == len(STEPS) - 1:
        raise BadRequest(f"{step} is the last step")
    nxt = STEPS[at + 1]
    if nxt in project["steps"]:
        raise BadRequest(f"{project['id']} has a set for {nxt} already ({project['steps'][nxt]}): open it")
    name = f"{songs.PREFIX}{project['id']}_{nxt}"
    src = rig.set_path(was)
    dst = src.with_name(f"{name}.als")
    if dst.exists():
        raise BadRequest(f"there is a set {name} already")
    if not rig.is_ours(name):
        raise BadRequest(f"the rig does not take {songs.PREFIX}… sets as its own: add {songs.PREFIX!r} to set_prefixes")
    front = songs._front()
    if front != was or not src.is_file():
        return 409, {"error": f"Live has {front or 'an unsaved set'} open, not {was}"}
    try:
        session.save(front)
        shutil.copy2(src, dst)
        seconds = session.open_set(desk.conn, name, save_current=False)
    except (session.Guard, OSError) as exc:
        dst.unlink(missing_ok=True)
        return 409, {"error": str(exc)}
    project["steps"][nxt], project["step"] = name, nxt
    write(project)
    songs.remember(name, step_title(project, nxt), desk=songs.is_desk_song(was, desk.home_set))
    from zpkt.app import line_commands

    line_commands.copy(was, name)  # the next step starts with this one's timeline
    desk.use_song(name)
    return 200, {"ok": True, "name": name, "step": nxt, "seconds": round(seconds, 2), **listing(name)}


COMMANDS = {"project.list": project_list, "project.open": project_open, "project.advance": project_advance}
CHANGE_THE_SET = ("project.open", "project.advance")


def finished(set_name: str) -> bool:
    """Does the set belong to a project that is released or shelved? The rig never saves such a set for you
    (zpkt.ableton_live.session.keep_as_is)."""
    found = of_set(set_name)
    return found is not None and found[0]["state"] != "open"


def register(bus: Bus, desk: Desk) -> None:
    session.keep_as_is = finished
    for kind, handler in COMMANDS.items():

        def run(cmd: Command, handler: Any = handler) -> Reply:
            reply: Reply = handler(desk, cmd)
            return reply

        if kind in CHANGE_THE_SET:  # as the songs' commands: they are how Live gets to a set
            effects.register(bus, kind, run, touches_live=True, guarded=False)
        else:
            effects.register(bus, kind, run, touches_live=False)
