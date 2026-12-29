"""The DAW of our own (zpkt.daw) as commands on the bus: `daw.render` and `daw.edit`.

Anthony, 27 December 2026: "we don't go to Live by default. We build inside our own daw by default going forward."
These two are how an agent does that from the app: it renders a project's tracks with the renderer, and it edits the
project a line at a time (zpkt.daw.edits). Neither touches Live. A render uses the project's stand-ins for Live's
devices, and names the devices it still lacks. An edit changes the project's own file, never the Live set it came from.
Both are makes (zpkt.app.effects).

Every file a render makes is measured and written to the audio log (zpkt.daw.logbook), under the set the project
came from and the fingerprint of the job that made it, so `audio.known` answers for it afterwards.

In shadow mode (zpkt.daw.shadow) an agent's edit needs `prompts` too: the small edit model reads them meanwhile, and
the reply has its own edits as `edit_model`, never applied. You on the page are no agent, and are not asked.
"""

from __future__ import annotations

import contextlib
import logging
import math
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from zpkt.app import effects
from zpkt.app.ask.store import Refused
from zpkt.app.bus import BadRequest, Bus, Command, Reply
from zpkt.daw import cli as daw_cli
from zpkt.daw import edits, first, keep, lacks, logbook, plan, runs, shadow, substitute, tidy
from zpkt.daw.model import Project, ProjectError
from zpkt.daw.render import NeedsLive, Render

if TYPE_CHECKING:
    from zpkt.app.desk import Desk

log = logging.getLogger(__name__)
MOST_TRACKS = 4  # files a call, as a bounce
BEATS_PER_BAR = logbook.BEATS_PER_BAR
stood_in: dict[str, bool] = {}  # by its folder, whether the last render of a project had stand-ins for Live's devices
ONE = threading.Lock()  # one `zpkt daw` job of the app's at a time: a render uses every core, an edit saves the project


def the_project(desk: Desk, args: Mapping[str, Any]) -> Project:
    """The project asked for by name or folder; with none named, the one that came from the set the desk is on."""
    key = args.get("project")
    known = runs.projects()
    if key is None:
        on = str(desk.settings.set_name or "")
        mine = [name for name, folder in known.items() if on and _from_set(folder / "project.json", on)]
        if len(mine) != 1:
            raise BadRequest(
                f"name the 'project': {len(mine)} projects came from the set {on!r}; "
                f"the projects are {', '.join(sorted(known)) or '(none: zpkt daw import SET)'}"
            )
        key = mine[0]
    try:
        return daw_cli._current(str(key))
    except KeyError as exc:
        raise BadRequest(str(exc.args[0])) from None


def _from_set(file: Any, set_name: str) -> bool:
    try:
        return logbook.set_name(Project.load(file.parent)) == set_name
    except (OSError, ValueError, KeyError):
        return False


def the_span(args: Mapping[str, Any], project: Project) -> tuple[float, float | None]:
    """`bars`: [first, last], whole bars from 1 with both included, as a bounce's; none is the whole song."""
    bars = args.get("bars")
    if bars is None or bars == "song":
        return 0.0, None
    ok = isinstance(bars, list) and len(bars) == 2 and all(isinstance(b, int) and not isinstance(b, bool) for b in bars)
    if not ok or bars[0] < 1 or bars[1] < bars[0]:
        raise BadRequest("'bars' is \"song\" or [first, last]: whole bars counted from 1, both included")
    return (bars[0] - 1) * BEATS_PER_BAR, min(bars[1] * BEATS_PER_BAR, max(project.end_beat(), BEATS_PER_BAR))


def the_lines(args: Mapping[str, Any], key: str) -> list[str]:
    lines = args.get(key) or []
    if isinstance(lines, str):
        lines = [lines]
    if not isinstance(lines, list) or not all(isinstance(line, str) and line.strip() for line in lines):
        if key == "prompts":
            raise BadRequest(f"'prompts' is a list: {shadow.HOW}")
        raise BadRequest(f'\'{key}\' is a list of edit lines, such as "Hats.volume=-6dB" or "Hats: move 16 32 to 48"')
    return [line.strip() for line in lines]


def play_edited(
    cmd: Command,
    render: Render,
    name: str,
    say: Callable[[str], None],
    *,
    saved: Project | None = None,
    before: Project | None = None,
) -> None:
    """Give the chat a player with the edited bars of this track (`first.hear`), while the song is still to be made."""
    house = keep.house()
    if house is None or cmd.tell is None:
        return

    def tell(heard: first.Heard) -> None:
        assert cmd.tell is not None
        bars = f"bars {int(heard.begin // BEATS_PER_BAR) + 1} to {math.ceil(heard.end / BEATS_PER_BAR)}"
        of = "" if heard.name == "Main" else f"{heard.name}, "
        with contextlib.suppress(OSError, Refused):  # a chat that is gone does not stop the render
            cmd.tell({"type": "heard", "file": str(heard.file), "name": f"The edited place: {of}{bars}"})

    first.hear(render, house, [name], say, saved=saved, before=before, apart=True, tell=tell)


def daw_render(desk: Desk, cmd: Command) -> Reply:
    args = cmd.args
    what = args.get("what", "Main")
    names = ["Main" if n == "mix" else n for n in ([what] if isinstance(what, str) else list(what or []))]
    if not names or len(names) > MOST_TRACKS or not all(isinstance(n, str) for n in names):
        raise BadRequest(f"'what' is \"mix\", a track's name, or a list of up to {MOST_TRACKS} names")
    lines = the_lines(args, "edits")
    with ONE:
        original = project = the_project(desk, args)
        if args.get("substitutes", True):  # its stand-ins for Live's devices, unless they are not wanted
            project = substitute.applied(project, log.info)
        stands_in = project is not original
        try:
            variant = (
                project
                if not lines
                else edits.apply(project, lines)
                if not stands_in
                else substitute.edited(original, lines, log.info)
            )
            for name in names:
                variant.track(name)
        except (ProjectError, KeyError, ValueError) as exc:
            return 422, {"ok": False, "error": str(exc.args[0] if exc.args else exc)}
        start, end = the_span(args, project)
        unchecked = plan.alone(project)
        asked = {"tracks": names, "start": start, "end": end, "live": False, "by": "app", "edits": lines}
        with runs.Run(project, "render", asked) as run:
            run.echo = False
            keep.at_home()  # the app stays, and so do the plug-ins: an edit renders only what it changed
            quick = not args.get("exact")
            keep.prover.make_way()
            merge = not stands_in
            render = Render(variant, start, end, log=run.log, whole=True, merge=merge, quick=quick)
            stood_in[str(project.dir)] = stands_in
            if quick:
                play_edited(cmd, render, names[0], run.log, saved=project)
            try:
                done = render.run(names)
            except NeedsLive as exc:
                run.result(missing=exc.missing)
                return 409, {"ok": False, "project": project.data["name"], "missing": exc.missing, "error": str(exc)}
            except ProjectError as exc:
                return 422, {"ok": False, "project": project.data["name"], "error": str(exc)}
            files = []
            for name, path in done["files"].items():
                sheet = logbook.rendered(
                    project, name, path, done["fingerprints"][name], render.asked_start, render.asked_end,
                    blocks=not quick or done["exact"],  # else once the song is proved
                )  # fmt: skip
                files.append({"what": name, "file": str(path), "bars": logbook.bars(start, render.asked_end), **sheet})
            counts = done["counts"]
            earlier = lacks.borrowed(render, list(done["fingerprints"].values()))
            run.result(files={f["what"]: f for f in files}, counts=counts, seconds=done["seconds"])

            def prove(exact: Render) -> None:
                """The same, whole: its files take the place of the quick ones, and are measured again."""
                again = exact.run(names)
                for name, path in again["files"].items():
                    fp = again["fingerprints"][name]
                    logbook.rendered(project, name, path, fp, exact.asked_start, exact.asked_end)
                run.result(proven=[{k: v for k, v in row.items() if k != "devices"} for row in exact.proven])

            if quick and not done["exact"]:
                keep.prover.prove(
                    lambda: Render(variant, start, end, whole=True, merge=merge), prove, run.log,
                    lambda: tidy.trim(project), render,
                )  # fmt: skip
            else:
                tidy.trim(project)
    return 200, {
        "ok": True,
        "project": project.data["name"],
        "by": "the renderer (zpkt.daw); Live was not used",
        "files": files,
        "seconds": done["seconds"],
        "jobs": counts["jobs"],
        "from_cache": counts["cached"],
        **({"made_by_live_earlier": earlier} if earlier else {}),  # sound of the cache that Live once made
        **({"unchecked_plugins": unchecked} if unchecked else {}),  # no check has compared these with Live
        "exact": not quick,  # a quick one is rendered again whole within the minute, into the same files
        **({"edits": lines, "kept": False} if lines else {}),
    }


def daw_edit(desk: Desk, cmd: Command) -> Reply:
    lines = the_lines(cmd.args, "lines")
    if not lines:
        raise BadRequest("'lines' needs at least one edit line")
    with ONE:
        project = the_project(desk, cmd.args)
        try:
            edits.apply(project, lines)  # the whole batch is tried on a copy first: a bad line keeps nothing
            before = edits.apply(project, [])
            edits.keep(project, lines)
        except (ProjectError, KeyError, ValueError) as exc:
            return 422, {"ok": False, "error": str(exc.args[0] if exc.args else exc), "kept": 0}
        stands_in = stood_in.get(str(project.dir))
        if stands_in is not None:  # it was rendered since the app started, so its plug-ins are open: heard at once
            try:
                keep.prover.make_way()
                plan.alone(project)
                was, now = (substitute.applied(p) if stands_in else p for p in (before, project))
                render = Render(now, whole=True, merge=not stands_in, quick=True)
                play_edited(cmd, render, "Main", log.info, before=was)
                if render.joined:
                    render.settle()
                    keep.prover.catch_up(render, log.info)
            except Exception:  # the edit is kept all the same
                log.warning("app: the edited place could not be played", exc_info=True)
    return 200, {
        "ok": True,
        "project": project.data["name"],
        "kept": len(lines),
        "edits": list(project.data.get("edits", [])),
        "note": "kept in the project; the Live set is as it was (`zpkt daw export-set` writes a set with the edits)",
    }


def beside_the_model(desk: Desk, cmd: Command, handler: Callable[[Desk, Command], Reply], key: str) -> Reply:
    """The command, and in shadow mode the edit model's options in its reply. `key`: where its edit lines are."""
    lines, prompts = the_lines(cmd.args, key), shadow.cleaned(the_lines(cmd.args, "prompts"))
    if not shadow.on() or not (prompts or (lines and cmd.who != "you")):
        return handler(desk, cmd)
    if not prompts:
        raise BadRequest(f"shadow mode: an edit needs 'prompts', a list: {shadow.HOW}")
    before = the_project(desk, cmd.args)  # as it is before the edit
    chat = (cmd.group or "").removeprefix("ask-") if (cmd.group or "").startswith("ask-") else ""
    asked = shadow.Beside("app", cmd.kind, prompts, [lines] if lines else [], lambda: before, chat)
    code = 500
    try:
        code, body = handler(desk, cmd)
    finally:
        options = asked.done(worked=code == 200, kept=cmd.kind == "daw.edit")
    return code, {**body, "edit_model": options}


def register(bus: Bus, desk: Desk) -> None:
    """Put the `zpkt daw` commands on the bus. Neither touches Live."""
    for kind, handler, key in (("daw.render", daw_render, "edits"), ("daw.edit", daw_edit, "lines")):

        def run(cmd: Command, handler: Any = handler, key: str = key) -> Reply:
            return beside_the_model(desk, cmd, handler, key)

        effects.register(bus, kind, run, touches_live=False)
