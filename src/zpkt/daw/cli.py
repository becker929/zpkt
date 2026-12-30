"""`zpkt daw ...`: the DAW of our own from the command line.

    zpkt daw new NAME --tempo 128  a song that starts from nothing: a tempo, a master, and no Live set (in_rust.py)
    zpkt daw import SET            make a project from a Live set (a set's name, or a path to an .als)
    zpkt daw list                  the projects on this rig
    zpkt daw plan PROJECT          what the renderer does itself and what it still asks of Live
    zpkt daw render PROJECT        render Main (or --track NAME ...) over --start/--end beats
    zpkt daw set PROJECT EDIT ...  edit the project ("Fills 4.volume=-6dB", "Kick bus/desk Sat.on=false"), its clips
                                   too ("Hats: move 16 32 to 48", "Bass: notes 32 36 36@0+0.5"; edits.py); --clear
                                   and new tracks and devices ("+track Lead midi", "Lead/+device from=Bass/2",
                                   "Lead/+device utility gain=-6dB"; parts.py)
    zpkt daw save PROJECT [NAME]   keep the song as it is as a version: its settings, and no sound (versions.py)
    zpkt daw versions PROJECT      the versions of a song
    zpkt daw open PROJECT VERSION  put a version into the song. What was there is saved first
    zpkt daw compare PROJECT VERSION [VERSION]   render a version, and another one or the song as it is now
    zpkt daw export PROJECT [FILE] the whole song as a file that stays until you delete it
    zpkt daw renders [PROJECT]     the renders on the disk; --clear deletes all but the latest ones (renders.py)
    zpkt daw say PROJECT "..."     an edit in plain words ("drop the hats 3 dB in bars 17 to 24"): a small model on this
                                   machine reads it, the edited place is rendered, and nothing is kept (say.py)
                                   in shadow mode `set` and `render --variant` need --prompt "...", the edit in plain
                                   words: that model's own edit is then shown beside the answer (shadow.py)
    zpkt daw parts PROJECT 33-40   what each track plays there, measured from its sound (zpkt-words/src/parts.rs, in Rust only)
    zpkt daw hear PROJECT "..."    a question about the sound ("does the bass mask the kick in bars 33 to 64?"), answered by
                                   measuring it, on this machine and with no model (zpkt-words/src/hear.rs, in Rust only)
    zpkt daw chat PROJECT ["..."]  a message in your own words becomes edits, they are kept, and the changed bars play. A
                                   model on the network reads it: off until `daw_chat = true` in rig.toml (chat.py)
    zpkt daw export-set PROJECT OUT.als   the project written back into a Live set: a new file, a copy of the set
                                   it came from with the edits in it (--substitutes: the stand-in plug-ins too); it
                                   is read back and held against the project, --null renders both as well
    zpkt daw check PROJECT         our sound against Live's: --song (Main and every stem against Live's own export),
                                   --warm (each stage of Live's again from the cache's files, as after an edit),
                                   --plugins (each hosted plug-in) or --track NAME ...
    zpkt daw trust                 which plug-ins the renderer hosts itself; `trust NAME --ours|--ableton-live|--auto`
    zpkt daw status [PROJECT]      what is running, done and failed, with the latest lines
    zpkt daw clean [PROJECT]       delete what runs left behind (old trip folders, old references, old cache)
    zpkt daw keep                  stay between renders with the plug-ins open: an edit then costs what it changes
    zpkt daw speed [PROJECT]       how many times faster than real time each hosted plug-in renders here (speed.py)
    zpkt daw lab PROJECT CASES     ask Live how its own devices sound, a track a case (how a device is taken over)

None of these opens Live by itself. A render uses the project's stand-ins for Live's devices (zpkt.daw.substitute) and
hosts every plug-in it can. Where a song still lacks something, it stops and names the track and the device.
Three commands can work with Live, and only with `--ableton-live` on the line: `render`, `check` and `lab` (and `queue
work`, which feeds Live the labs' jobs). They go through the running zpkt app (`zpkt app`), the only door to Live.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import (
    edits,
    importer,
    in_rust,
    lacks,
    logbook,
    places,
    plan,
    renders,
    runs,
    shadow,
    substitute,
    tidy,
    trust,
    versions,
    workers,
)
from zpkt.daw.model import VERSION, Project, ProjectError, sha


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="zpkt daw", description="A DAW of our own, without a window.")
    sub = p.add_subparsers(dest="command", required=True)

    def prompted(c: argparse.ArgumentParser) -> None:
        c.add_argument(
            "--prompt",
            action="append",
            metavar="WORDS",
            help=f"{shadow.HOW}; repeatable. In shadow mode an edit needs one: the small edit model reads it, and what "
            "it would have done is shown beside the answer, not applied (shadow.py)",
        )

    def project_command(name: str, about: str) -> argparse.ArgumentParser:
        c = sub.add_parser(name, help=about, description=about)
        c.add_argument("project", help="a project's name (zpkt daw list) or its folder")
        return c

    def span(c: argparse.ArgumentParser) -> None:
        c.add_argument("--start", type=float, default=0.0, help="the first beat (default 0)")
        c.add_argument("--end", type=float, help="the beat to stop before (default: the end of the last clip)")
        c.add_argument("--rate", type=int, default=44100, help="the sample rate (default 44100)")
        c.add_argument("--json", action="store_true", dest="as_json", help="print the answer as JSON")

    def stand_ins(c: argparse.ArgumentParser) -> None:
        way = c.add_mutually_exclusive_group()
        way.add_argument(
            "--substitutes",
            action="store_true",
            help="with the project's stand-ins for Live's devices (substitutes.json): the default without --ableton-live",
        )
        way.add_argument("--no-substitutes", action="store_true", help="without them")

    def with_live(c: argparse.ArgumentParser) -> None:
        c.add_argument("--ableton-live", action="store_true", help="needed: this command works in Ableton Live")

    c = sub.add_parser("new", help="a song that starts from nothing, with no Live set behind it")
    c.add_argument("name", help="the song's name")
    c.add_argument("--tempo", type=float, metavar="BPM", help="needed: how fast it is. It stays")
    c.add_argument("--bars", type=int, metavar="N", help="how long it is at least (default: as long as what is in it)")
    c.add_argument("--to", metavar="FOLDER", help="the song's folder (default: daw/<name> in the rig's sets_dir)")
    c = sub.add_parser("import", help="make a project from a Live set")
    c.add_argument("set", help="a set's name (found as zpkt ableton_live finds it) or a path to an .als")
    c.add_argument("--to", help="the project's folder (default: daw/<set name> beside the set)")
    c.add_argument("--name", help="the project's name (default: the set's)")
    sub.add_parser("list", help="the projects on this rig")
    c = project_command("plan", "what the renderer does itself in this project and what it still asks of Live")
    c.add_argument("--json", action="store_true", dest="as_json")
    c.add_argument("--all", action="store_true", help="host every plug-in, checked or not")
    stand_ins(c)
    c = project_command("render", "render tracks of the project to 32-bit float WAV files")
    c.add_argument("--track", action="append", help="a track to render (repeat; default Main)")
    c.add_argument("--pre", action="store_true", help="before the track's fader instead of after it")
    c.add_argument(
        "--ableton-live",
        action="store_true",
        help="render with Live's own devices and let Live make what is not in the cache (add --substitutes to keep the "
        "stand-ins)",
    )
    stand_ins(c)
    c.add_argument("--no-live", action="store_true", help="the default since 27 Dec 2026; kept so old commands run")
    c.add_argument(
        "--stay",
        action="store_true",
        help="leave the patch set in front in Live instead of opening the song again (10 to 14 s less); the next "
        "render without --stay brings the song back",
    )
    c.add_argument("--all-ours", action="store_true", help="host every plug-in, checked or not")
    c.add_argument(
        "--cold",
        action="store_true",
        help="render the range alone, its devices starting cold as in Live's own export of it; by default every "
        "stage is made over the whole song once and any range is cut out of that",
    )
    c.add_argument(
        "--rest",
        action="store_true",
        help="where a track can't be played yet, play the rest of the song and say what is left out",
    )
    c.add_argument("--fresh", action="store_true", help="render everything again, taking nothing from the cache")
    c.add_argument(
        "--whole-chains",
        action="store_true",
        help="run a plug-in chain over the whole song also where only a stretch of its input changed "
        "(by default only that stretch is run again and set into the sound the chain made before)",
    )
    c.add_argument(
        "--variant", action="append", default=[], metavar="EDITS",
        help='render the project with these edits made ("a.volume=-6dB; b.on=false", or "as is"); repeatable: '
        "all variants are made in one run and share one trip to Live",
    )  # fmt: skip
    c.add_argument(
        "--vary", action="append", default=[], metavar="EDIT", help='a variant per value: "a.volume=-6dB,-3dB,0dB"'
    )
    c.add_argument("--version", metavar="VERSION", help="render this version of the song (its number or its name)")
    c.add_argument("--state", metavar="FILE", help="render the song as it was in FILE, an earlier project.json of it")
    c.add_argument("--to", metavar="FILE", help="put the finished file here as well. zpkt never deletes it there")
    c.add_argument(
        "--into", metavar="FOLDER", help="put the files here, for who measures them. They are no render of the song's"
    )
    c.add_argument("--workers", type=int, help="plug-in chains rendered at once (default: the cores, less two)")
    c.add_argument("--on-its-own", action="store_true", help="render here even while `zpkt daw keep` runs")
    c.add_argument(
        "--exact",
        action="store_true",
        help="whole chains by new plug-ins, and nothing that was joined to the sound of before",
    )
    c.add_argument(
        "--hear", type=float, metavar="BEAT", help="while `zpkt daw keep` runs: the bars around this beat first"
    )
    c.add_argument("--until", type=float, metavar="BEAT", help="with --hear: at least until this beat, 8 bars at most")
    c.add_argument(
        "--play", action="store_true", help="while `zpkt daw keep` runs: play the edited place at once (a Mac)"
    )
    prompted(c)
    span(c)
    c = project_command("set", "edit the project: a fader, a balance, a send, a switch, the clips (see edits.py)")
    c.add_argument(
        "edit",
        nargs="*",
        help='"<track>.<field>=<value>", "<track>/<device>.on=false", "<track>: cut 16 32", "+track <name> audio|midi" '
        'or "<track>/+device utility gain=-6dB"',
    )
    c.add_argument("--clear", action="store_true", help="drop every edit: import the set again as it is")
    prompted(c)
    c = sub.add_parser("knobs", help="what the knobs of a song's plug-ins are called, and what they show")
    c.add_argument("project", nargs="?", help="a project (default: how many knobs each plug-in of every project has)")
    c.add_argument("of", nargs="?", help='a track, or one plug-in on it: "Kick bus/Decapitator"')
    c.add_argument(
        "--find", metavar="WORDS", help="only knobs with these words in their names (without a project: plug-ins)"
    )
    c.add_argument("--about", metavar="WORDS", help="only the knobs that this message may be about")
    c.add_argument(
        "--sure", action="store_true", help="without a project: also try whether each value is hit, and turn a few"
    )
    c.add_argument("--json", action="store_true", dest="as_json", help="print them as JSON")
    c = project_command("save", "keep the song as it is as a version: its settings, and no sound")
    c.add_argument("name", nargs="?", default="", help="what to call it")
    c.add_argument("--json", action="store_true", dest="as_json", help="print the version as JSON")
    c = project_command("versions", "the versions of a song, the oldest first")
    c.add_argument("--json", action="store_true", dest="as_json", help="print them as JSON")
    c = project_command("open", "put a version into the song; what was there is saved first, if it wasn't yet")
    c.add_argument("version", help="its number or its name")
    c.add_argument("--json", action="store_true", dest="as_json", help="print what was done as JSON")
    c = project_command("compare", "render two versions, and say which edits only one of them has")
    c.add_argument("version", help="a version's number or name, or `now` for the song as it is")
    c.add_argument("other", nargs="?", default=versions.NOW, help="another one (default: the song as it is)")
    c = project_command("export", "render the whole song into a file that stays until you delete it")
    c.add_argument("file", nargs="?", help="the file, or a folder for it (default: exports/ in the project's folder)")
    c.add_argument("--version", metavar="VERSION", help="this version of the song, and not the song as it is")
    c.add_argument("--rate", type=int, default=44100, help="the sample rate (default 44100)")
    c = project_command("say", "an edit in plain words, rendered and not kept (see say.py)")
    c.add_argument("words", nargs="+", help='what to change: "drop the hats 3 dB in bars 17 to 24"')
    c.add_argument("--lines", action="store_true", help="only say which edit was understood, and render nothing")
    c.add_argument("--track", action="append", help="a track to render (repeat; default Main)")
    c.add_argument("--hear", type=float, metavar="BEAT", help="the bars around this beat first, as for render")
    c.add_argument("--play", action="store_true", help="play the edited place at once, as for render")
    c.add_argument("--model", help="another model file than the rig's edit_model")
    c.add_argument("--device", default="", help="what llama.cpp runs the model on (none: only the processor)")
    c = project_command("hear", "answer a question about the sound by measuring it, on this machine and with no model")
    c.add_argument("words", nargs="*", help='the question: "does the bass mask the kick in bars 33 to 64?"')
    c.add_argument(
        "--said", action="append", default=[], metavar="WORDS",
        help='what was said before, the latest last, as in "the drop is bars 33 to 64"; repeatable',
    )  # fmt: skip
    c.add_argument("--ask", metavar="JSON", help="the question as an earlier answer gave it, in place of words")
    c.add_argument("--lines", action="store_true", help="only say what was understood, and measure nothing")
    c.add_argument("--json", action="store_true", dest="as_json", help="print the answer as JSON")
    c = project_command(
        "parts", "what each track plays, measured from its sound: a kick on every beat, hats between them"
    )
    c.add_argument("bars", nargs="?", help="only what sounds in these bars, such as 33-40")
    c.add_argument("--json", action="store_true", dest="as_json", help="print the answer as JSON")
    c = project_command("chat", "say what to change in your own words: it is changed, and plays (see chat.py)")
    c.add_argument("words", nargs="*", help="one message; none: a conversation, until ctrl-D")
    way = c.add_mutually_exclusive_group()
    way.add_argument("--undo", action="store_true", help="the song as it was before the last message that changed it")
    way.add_argument(
        "--keep", metavar="A", help="make this version of the last message: A, B, C or now, before or after"
    )
    way.add_argument("--new", action="store_true", help="forget the messages before this one")
    way.add_argument("--show", action="store_true", help="print what the message would send away, and send nothing")
    c.add_argument("--quiet", action="store_true", help="play nothing")
    c.add_argument("--json", action="store_true", dest="as_json", help="print what came of the message as JSON")
    c = project_command(
        "export-set", "write the project back into a Live set: a new file, a copy of the set it came from"
    )
    c.add_argument("out", help="the new set's file (.als); it must not be there yet")
    c.add_argument(
        "--substitutes", action="store_true", help="put the project's stand-in plug-ins in the place of Live's devices"
    )
    c.add_argument(
        "--null", action="store_true",
        help="also render the project and the set read back with the renderer and compare the audio (no Live)",
    )  # fmt: skip
    c.add_argument("--keep", help="keep the project made from the written set in this folder")
    span(c)
    c = project_command("check", "compare our sound with Live's and keep the verdicts")
    c.add_argument("--song", action="store_true", help="Main and every stem against Live's own export of the set")
    c.add_argument("--no-stems", action="store_true", help="with --song: Main only")
    c.add_argument(
        "--warm",
        action="store_true",
        help="each stage of Live's again, hearing its inputs from files, as after an edit",
    )
    c.add_argument("--plugins", action="store_true", help="check each hosted plug-in on the tracks named (or all)")
    c.add_argument("--takes", type=int, default=3, help="with --plugins: how often Live renders each (default 3)")
    c.add_argument("--track", action="append", help="a track to check (repeat)")
    with_live(c)
    span(c)
    c = sub.add_parser("trust", help="which plug-ins the renderer hosts itself")
    c.add_argument("name", nargs="?", help='a plug-in as the list names it, e.g. "Serum 2 (vst3)"')
    way = c.add_mutually_exclusive_group()
    way.add_argument("--ours", action="store_true", help="host it, whatever the checks say")
    way.add_argument("--ableton-live", action="store_true", help="always send it to Live")
    way.add_argument("--auto", action="store_true", help="go by the checks again")
    c = sub.add_parser("round", help="a listening round of versions zpkt daw rendered, on the app's /rounds/ page")
    c.add_argument("verb", choices=["new", "take", "ready", "read"])
    c.add_argument("set", help="the set the round is about (the app shows the rounds of the set it is on)")
    c.add_argument(
        "rest", nargs="*", help="new: SPEC.json {question, bars, versions}; take: N KEY MIX.wav; ready, read: N"
    )
    c.add_argument("--note", help="take: a JSON file saying how the version was made, kept with it")
    c.add_argument("--url", help="ready: the page's link, for the phone notification")
    c.add_argument("--wait", action="store_true", help="read: wait for the pick")
    c = sub.add_parser("queue", help="the one line for Live: add a lab job, wait for it, or be the worker")
    c.add_argument("verb", choices=["add", "wait", "work", "ls"])
    c.add_argument("target", nargs="?", help="add: the project; wait: the job's id")
    c.add_argument("cases", nargs="?", help='add: a JSON file {"cases": {name: [devices]}, "inputs": {name: "in.wav"}}')
    c.add_argument("--rate", type=int, default=44100)
    c.add_argument("--who", default="", help="who asks, for the progress page")
    c.add_argument("--wait", action="store_true", help="add: wait for the answer and print it")
    with_live(c)
    c = sub.add_parser("lab", help="ask Live how its devices sound: a track a case, against the renderer's own version")
    c.add_argument("project", help="a project whose set has the devices to copy")
    c.add_argument("cases", help='a JSON file: {"name": [{"device": "Eq8", "set": {"XML path": value}}, ...]}')
    c.add_argument("--rate", type=int, default=44100)
    c.add_argument("--json", action="store_true", dest="as_json")
    with_live(c)
    c = sub.add_parser("keep", help="stay between renders with the plug-ins open, so an edit costs what it changes")
    c.add_argument("--cores", type=int, help="how many one plug-in may use at once (default: the cores, less two)")
    c.add_argument(
        "--check",
        action="store_true",
        help="have the one that runs compare what each plug-in holds with a whole render",
    )
    c.add_argument("--stop", action="store_true", help="end the one that runs")
    c.add_argument("--idle", type=float, metavar="MINUTES", help="end after so long without a render")
    c = sub.add_parser("speed", help="how many times faster than real time each hosted plug-in renders here")
    c.add_argument("project", nargs="?", help="only this project's plug-ins (default: those of every project)")
    c.add_argument("--plugin", action="append", default=[], metavar="PATH", help="time this .vst or .vst3, as it opens")
    c.add_argument("--only", metavar="TEXT", help="only plug-ins with this in their name")
    c.add_argument("--no-profile", action="store_true", help="leave out where each plug-in spends its time")
    c.add_argument("--rate", type=int, default=44100)
    c.add_argument("--json", action="store_true", dest="as_json")
    c = sub.add_parser("renders", help="the renders of a song that are on the disk, and which of them can go")
    c.add_argument("project", nargs="?", help="a project (default: all)")
    c.add_argument("--clear", action="store_true", help=f"delete all but the latest {renders.KEEP}")
    c.add_argument("--keep", metavar="N", help="from now on, keep so many of each song and delete older ones, or `all`")
    c.add_argument("--json", action="store_true", dest="as_json", help="print each file as JSON")
    c = sub.add_parser("clean", help="delete what runs left behind: old trip folders, old references, old cache")
    c.add_argument("project", nargs="?", help="one project (default: all)")
    c.add_argument("--cache-gb", type=float, default=tidy.CACHE_GB, help="what the cache of a project may keep")
    c = sub.add_parser("fast", help="keep every project's cache and trip files on a fast disk (or say where they are)")
    c.add_argument("folder", nargs="?", help="a folder on the fast disk; none: say what is set")
    c.add_argument("--gb", type=float, help=f"what all the caches there may keep together (default {places.FAST_GB:g})")
    c.add_argument("--off", action="store_true", help="back to each project's own folder; the fast caches are deleted")
    c = sub.add_parser("status", help="what is running, done and failed")
    c.add_argument("project", nargs="?")
    c.add_argument("--json", action="store_true", dest="as_json")
    return p.parse_args(list(argv))


def _import(args: argparse.Namespace) -> int:
    rig = config.rig()
    als = Path(args.set).expanduser() if args.set.endswith(".als") else rig.set_path(args.set)
    if not als.is_file():
        print(f"no set at {als}", file=sys.stderr)
        return 1
    folder = Path(args.to).expanduser() if args.to else als.parent / "daw" / als.stem
    project = importer.from_als(als, folder, args.name)
    runs.register(project)
    totals = plan.coverage(project)["totals"]
    print(f"{project.data['name']}: {totals['tracks']} tracks, {totals['devices']} devices, in {project.dir}")
    return 0


_shas: dict[Path, tuple[tuple[int, int], str]] = {}  # of sets as they were read, each with the file's stamp


def _sha(als: Path) -> str:
    """A process that stays reads a set again only once it is another file: it may be on a slow disk."""
    found = als.stat()
    stamp = found.st_mtime_ns, found.st_size
    if (known := _shas.get(als)) is None or known[0] != stamp:
        known = _shas[als] = stamp, sha(als.read_bytes())
    return known[1]


def _current(key: str) -> Project:
    """The project, imported again first when the set it came from has changed since."""
    project = runs.find(key)
    source = project.data.get("source", {})
    als = Path(source.get("als", ""))
    if not als.is_file():
        return project
    if _sha(als) != source.get("sha"):
        print(f"{als.name} has changed since the import: importing it again", flush=True)
        project = _again(project)
    elif project.data.get("version") != VERSION:
        print(f"{project.data['name']} was imported by an older version: importing it again", flush=True)
        project = _again(project)
    return project


def _again(project: Project, keep_edits: bool = True) -> Project:
    """Import the project's set again; the project's own edits are made again on top (or dropped)."""
    if not (project.data.get("source") or {}).get("als"):
        raise ProjectError(
            f"{project.data['name']}: it was not made from a Live set, so there is none to go back to. An earlier state: "
            "zpkt daw versions"
        )
    made = project.data.get("edits", []) if keep_edits else []
    late = project.data.get("late")  # how late Live plays its returns: holds while the tracks and devices do
    project = importer.from_als(project.data["source"]["als"], project.dir, project.data["name"])
    if late:
        project.data["late"] = late
        project.save()
    if made:
        edits.keep(project, made)
    runs.register(project)
    return project


def _set(args: argparse.Namespace) -> int:
    with runs.alone(runs.find(args.project).dir):
        project = _current(args.project)
        if args.clear:
            project = _again(project, keep_edits=False)
        edits.keep(project, args.edit)
    for line in args.edit:  # "<track>: clips" asks what the track holds now
        hit = edits.ARRANGE.match(line)
        if hit and hit["verb"] == "clips":
            print(f"{hit['track']}:" + "".join(f"\n  {row}" for row in edits.listed(project.track(hit["track"]))))
    made = project.data.get("edits", [])
    print(f"{project.data['name']}: {len(made)} edit(s)" + "".join(f"\n  {line}" for line in made))
    return 0


def _when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(at))


def _version(row: dict[str, Any]) -> str:
    now = ", as the song is now" if row["now"] else ""
    return f"{versions.label(row)}: {_when(row['saved'])}, {row['edits']} edit(s){now}"


def _save(args: argparse.Namespace) -> int:
    project = _current(args.project)
    row = versions.save(project, args.name)
    if args.as_json:
        print(json.dumps(row, indent=1))
    elif row["new"]:
        print(f"saved as version {versions.label(row)}. To go back to it: zpkt daw open {args.project} {row['n']}")
    else:
        print(f"the song is version {versions.label(row)} already, so nothing was saved")
    return 0


def _versions(args: argparse.Namespace) -> int:
    rows = versions.listed(runs.find(args.project))
    if args.as_json:
        print(json.dumps(rows, indent=1))
    else:
        print("\n".join(map(_version, rows)) or f"no versions yet: zpkt daw save {args.project}")
    return 0


def _open(args: argparse.Namespace) -> int:
    with runs.alone(runs.find(args.project).dir):
        done = versions.put_back(runs.find(args.project), args.version)
    if args.as_json:
        print(json.dumps(done, indent=1))
        return 0
    print(f"the song is version {versions.label(done['opened'])} now")
    if done["saved"]:
        print(f"what was there is version {versions.label(done['saved'])}")
    for line in done["notes"]:
        print(f"note: {line}")
    return 0


def _compare(args: argparse.Namespace) -> int:
    """Two renders, one after the other: what they share is made once, because it is in the cache."""
    song, both = runs.find(args.project), [args.version, args.other]
    made = [_current(args.project) if key == versions.NOW else versions.taken(song, key)[1] for key in both]
    for key, lines in zip(both, versions.differs(*made), strict=True):
        print(f"only in {key}:" + ("".join(f"\n  {line}" for line in lines) or " nothing"), flush=True)
    for key in both:
        argv = ["render", args.project, *(["--version", key] if key != versions.NOW else [])]
        if code := _rendered(parse_args(argv), argv):
            return code
    return 0


def _export(args: argparse.Namespace) -> int:
    song, name = runs.find(args.project), ""
    if args.version and args.version != versions.NOW:
        name = versions.taken(song, args.version)[0]["name"] or f"version {args.version}"
    to = renders.export_to(song, args.file, name)
    argv = ["render", args.project, "--to", str(to), "--rate", str(args.rate)]
    argv += ["--version", args.version] if args.version else []
    return _render(parse_args(argv))


def _knobs(_args: argparse.Namespace) -> int:
    print("zpkt daw knobs is in zpkt in Rust: `make rust`, and then `zpkt daw knobs`", file=sys.stderr)
    return 1


def _renders(args: argparse.Namespace) -> int:
    if args.keep is not None:
        if args.keep != "all" and not (args.keep.isdigit() and int(args.keep)):
            raise ProjectError("--keep takes a number from 1, or `all`")
        places.set_renders(0 if args.keep == "all" else int(args.keep))
        if args.keep == "all":
            print("every render stays from now on")
        else:
            print(
                f"from now on the latest {args.keep} renders of each song stay, and older ones are deleted after a render."
            )
            print("What was made before now is only deleted with --clear.")
        if not args.project:
            return 0
    if args.clear and not args.project:
        raise ProjectError("name the song whose old renders are to be deleted: zpkt daw renders SONG --clear")
    keep = places.renders()[0] or renders.KEEP
    out = {}
    for name in [args.project] if args.project else sorted(runs.projects()):
        project = runs.find(name)
        rows = out[name] = renders.clear(project, keep) if args.clear else renders.found(project, keep)
        if not args.as_json:
            print("\n".join(_renders_said(name, rows, keep, args.clear)))
    if args.as_json:
        print(json.dumps(out, indent=1))
    return 0


def _renders_said(name: str, rows: list[dict[str, Any]], keep: int, cleared: bool) -> list[str]:
    def files(some: list[dict[str, Any]]) -> str:
        return f"{len(some)} file(s), {sum(row['bytes'] for row in some) / 1e9:.1f} GB"

    if cleared:
        return [f"{name}: deleted {files(rows)}"]
    if not rows:
        return [f"{name}: no renders"]
    goes, why = [row for row in rows if not row["stays"]], dict[str, int]()
    for row in rows:
        if row["stays"]:
            why[row["stays"]] = why.get(row["stays"], 0) + 1
    out = [f"{name}: {files(rows)}, from {_when(rows[0]['made'])} to {_when(rows[-1]['made'])}"]
    said = ", ".join(
        f"{n} {'of the latest ' + str(keep) + ' renders' if w == 'latest' else 'because ' + w}" for w, n in why.items()
    )
    out.append(f"  stay: {files([row for row in rows if row['stays']])} ({said})")
    if goes:
        out.append(f"  can go: {files(goes)}, the newest from {_when(goes[-1]['made'])}")
        out.append("  a deleted render can only be made again where its song was saved as a version")
        out.append(f"  to delete them: zpkt daw renders {name} --clear")
    return out


def _say(args: argparse.Namespace) -> int:
    """An edit in plain words: understood by a small model, printed as edit lines, and rendered as a variant."""
    from zpkt.daw import say, say_several

    rig, project, began = config.rig(), _current(args.project), time.perf_counter()
    model = say.the_rigs(rig, args.model or "", args.device)
    first = rig.edit_model_prompt if args.model else say.form(rig, model)
    if first == say_several.FIRST:  # what was not understood is said, and the rest is made
        got = say_several.understood(project, " ".join(args.words), model)
        for one in got.refused:
            print(f"left out: {say_several.as_said(one.edit)}. {one.why}")
        print("".join(f"open: {part}\n" for part in got.open), end="")
        made = got.lines or say_several.or_nothing(got)
    else:
        made = say.understood(project, " ".join(args.words), model, first)
    print(f"understood in {time.perf_counter() - began:.2f} s:" + "".join(f"\n  {line}" for line in made), flush=True)
    code = 0
    if not args.lines:
        argv = ["render", args.project, "--variant", "; ".join(made)]
        argv += [word for name in args.track or [] for word in ("--track", name)]
        argv += ["--hear", f"{args.hear:g}"] if args.hear is not None else []
        argv += ["--play"] if args.play else []
        code = _rendered(parse_args(argv), argv)
    if not code:
        asked = ["--prompt", " ".join(args.words)] if shadow.on() else []
        print(f"not kept. To keep it: {shlex.join(['zpkt', 'daw', 'set', args.project, *made, *asked])}")
    return code


def _chat(args: argparse.Namespace) -> int:
    from zpkt.daw import chat_cli

    return chat_cli.run(args, lambda: _current(args.project))


def _list() -> int:
    known = runs.projects()
    for name, folder in sorted(known.items()):
        print(f"{name}\t{folder}")
    if not known:
        print("no projects yet: zpkt daw new NAME --tempo 128, or zpkt daw import SET")
    return 0


def _plan(args: argparse.Namespace) -> int:
    project = _current(args.project)
    original = project
    if not args.no_substitutes:
        project = substitute.applied(project, _aside)
    if args.all:
        plan.use_trust(None)
    else:
        plan.alone(project)
    cover = plan.coverage(project)
    if args.as_json:
        print(json.dumps(cover, indent=1))
        return 0
    t = cover["totals"]
    print(
        f"heard: {t['sounding']} of {t['tracks']} tracks. {t['devices_ours']} of their {t['devices']} devices are ours; "
        f"{t['live_stages']} stages are missing; {t['all_ours']} of the tracks are whole"
    )
    for row in cover["tracks"]:
        if row["heard"] and (row["path"] or row["whole"]):
            whole = f"   (the whole track is missing: {', '.join(row['whole'])})" if row["whole"] else ""
            print(f"  {row['name'][:28]:28} {row['path']}{whole}")
    needed = ", ".join(f"{k} x{v}" for k, v in cover["live_devices"].items())
    print(f"devices that need a stand-in: {needed or 'none'}")
    if project is not original:
        print("the project's stand-ins are in place (--no-substitutes: the plan without them)")
    unheard = [row for row in cover["tracks"] if not row["heard"] and (row["path"] or row["whole"])]
    if unheard:
        names = ", ".join(row["name"] for row in unheard)
        stages = sum(row["live_stages"] for row in unheard)
        print(f"not heard in the song, and not counted: {len(unheard)} tracks ({stages} stages missing there): {names}")
    return 0


def _aside(line: str) -> None:
    """What a stand-in's table says wrong, beside the answer: `--json` stays JSON."""
    print(line, file=sys.stderr, flush=True)


def _quiet(_line: str) -> None:
    """It was said once already."""


def _door(args: argparse.Namespace) -> Any:
    if not args.ableton_live or args.no_live:
        return None  # a render stays out of Live unless it is told to go
    from zpkt.daw import livepatch

    return livepatch.Door(restore=not args.stay)


def _as_it_was(project: Project, file: Path) -> Project:
    """The song in an earlier project.json of it, with the sounds and the renders of the one that is there."""
    try:
        data = json.loads(file.read_bytes())
    except (OSError, ValueError) as why:
        raise ProjectError(f"{file.name} is no state of a song: {why}") from None
    if not isinstance(data, dict) or any(data.get(k) != project.data.get(k) for k in ("name", "version", "source")):
        raise ProjectError(f"{file.name} is no earlier state of {project.data['name']}")
    return Project(project.dir, data)


def _render(args: argparse.Namespace) -> int:
    from zpkt.daw import first, keep
    from zpkt.daw.render import NeedsLive, Render

    label, table = "", None
    if args.version and args.version != versions.NOW:
        if args.vary or args.variant or args.state:
            raise ProjectError("a version is rendered as it is: open it to try edits on it")
        row, project, table, changed = versions.taken(runs.find(args.project), args.version)
        label = f"version {row['n']}"
        for line in changed:
            _aside(f"{label}: {line}")
    else:
        project = _current(args.project)
        if args.state:
            project = _as_it_was(project, Path(args.state))
    original, targets = project, args.track or ["Main"]
    wanted = [(label, [])] if label else edits.variants(args.vary, args.variant)
    if args.to and len(targets) * max(1, len(wanted)) != 1:
        raise ProjectError("--to takes one file: name one track and one version")
    to = renders.place(project, args.to) if args.to else None
    if args.substitutes or not (args.no_substitutes or args.ableton_live):
        project = substitute.applied(project, _aside, table)
    stood_in = project is not original
    keep.reached("to read the song")

    def varied(lines: list[str]) -> Project:
        if not lines:
            return project
        return substitute.edited(original, lines, _quiet) if stood_in else edits.apply(project, lines)

    known = dict[tuple[str, ...], tuple[Project, lacks.Without]]()

    def played(render: Render, lines: list[str]) -> tuple[Project, lacks.Without]:
        """The song with these edits, as this render can play it (--rest)."""
        if not args.rest or args.ableton_live:
            return varied(lines), lacks.Without()
        if (key := tuple(lines)) not in known:
            known[key] = lacks.rest(render, varied(lines), targets)
        return known[key]

    unchecked: list[str] = []
    if args.all_ours:
        plan.use_trust(None)
    elif args.ableton_live and not args.no_live:
        plan.use_trust(trust.trusted())
    else:
        unchecked = plan.alone(project)
    asked = {
        "tracks": targets,
        "start": args.start,
        "end": args.end,
        "rate": args.rate,
        "live": args.ableton_live and not args.no_live,
    }
    if wanted:
        asked["variants"] = [label for label, _lines in wanted]
    with runs.Run(project, "render", asked) as run:
        run.echo = not args.as_json
        if unchecked:
            run.log(f"hosted, though no check has compared them with Live yet: {', '.join(unchecked)}")
        quick = workers.hired is not None  # this is `zpkt daw keep`
        whole = args.whole_chains or args.exact or args.to or args.ableton_live  # what goes to Live is exact too
        keep.reached("to begin its record")
        if quick:
            keep.prover.make_way()
            keep.reached("until the plug-ins were free")
        render = Render(
            project, args.start, args.end, rate=args.rate, workers=args.workers, live=_door(args), log=run.log,
            salt=str(time.time()) if args.fresh else "", whole=not args.cold, merge=not stood_in, ranges=not whole,
            quick=quick,
        )  # fmt: skip
        render.into = Path(args.into) if args.into else None

        def go(render: Render) -> tuple[dict[str, Any], dict[tuple[str, str], str | None]]:
            """Everything that was asked for, with this render, and the fingerprint of each variant's tracks."""
            forks = [(label, render.fork(played(render, lines)[0])) for label, lines in wanted]
            if args.rest and not forks:
                render = render.fork(played(render, [])[0])
            made = {
                (label, name): (fork.pre(fork.project.track(name)) if args.pre else fork.post(fork.project.track(name)))
                for label, fork in forks
                for name in targets
            }
            extra = [fp for fp in made.values() if fp]
            return render.run([] if forks else targets, stage="pre" if args.pre else "post", extra=extra), made

        edited = wanted[0][1] if wanted else []
        song, without = played(render, edited)  # with several variants, what the first one goes without
        for line in without.lines():
            run.log(line)
        house = keep.house()
        heard_first = not label or args.hear is not None  # nothing is new in a version, so somebody has to say where
        if quick and house is not None and len(wanted) <= 1 and not args.pre and not args.as_json and heard_first:
            state = render.fork(song)
            keep.reached("to make the edit")
            waited = keep.got_ready()
            first.hear(
                state, house, targets, run.log, at=args.hear, until=args.until, play=args.play, saved=played(render, [])[0],
                tell=lambda f: run.log(
                    f"first, beats {f.begin:g} to {f.end:g} of {f.name}: {f.file} "
                    f"(in {f.seconds:.2f} s, its first piece in {f.soon:.2f} s, after {waited:.2f} s to get ready)"
                ),
            )  # fmt: skip
        try:
            done, made = go(render)
        except NeedsLive as exc:
            run.result(missing=exc.missing)
            raise
        files: dict[str, dict[str, Any]] = {}
        prints = {}
        for name, path in done["files"].items():
            files[name], prints[name] = {"file": str(path)}, (name, done["fingerprints"][name])
            run.log(f"{name}: {path}")
        for (label, name), fp in made.items():
            what = f"{name} [{label}]"
            files[what], prints[what] = {"file": str(render.write(name, fp)), "variant": label}, (name, fp)
            run.log(f"{what}: {files[what]['file']}")
        if to is not None:
            [made_file] = [Path(row["file"]) for row in files.values()]
            renders.put(made_file, to)
            files[next(iter(files))]["exported"] = str(to)
            run.log(f"exported: {to}")
        answer = {"files": files, "counts": done["counts"], "seconds": done["seconds"], "spent": done["spent"]}
        if args.rest:
            answer |= {"left_out": without.tracks, "played_without": without.devices}
        if not done["counts"]["live"] and (earlier := lacks.borrowed(render, [fp for _name, fp in prints.values()])):
            answer["made_by_live_earlier"] = earlier
            run.log(lacks.borrowed_said(earlier))
        if args.into:  # the record names no files, so they are nobody's latest
            run.result(**{name: value for name, value in answer.items() if name != "files"})
            if args.as_json:
                print(json.dumps(answer, indent=1))
            return 0
        run.result(**answer)

        def measure() -> None:
            began = time.time()
            for what, (name, fp) in prints.items():
                path = Path(files[what]["file"])
                files[what].update(logbook.rendered(project, name, path, fp, render.asked_start, render.asked_end))
            run.result(files=files, measured=round(time.time() - began, 2))

        if args.as_json:
            measure()
        else:
            keep.later(measure)  # a second or two that nobody waits for while `zpkt daw keep` runs
        if quick:

            def exact() -> Render:
                return Render(
                    project, args.start, args.end, rate=args.rate, workers=args.workers, whole=not args.cold,
                    merge=not stood_in,
                )  # fmt: skip

            def prove(render: Render) -> None:
                _done, made = go(render)
                for (_label, name), fp in made.items():
                    render.write(name, fp)
                run.result(proven=[{k: v for k, v in row.items() if k != "devices"} for row in render.proven])
                measure()

            keep.prover.prove(exact, prove, keep.say, lambda: tidy.trim(project), render)
        if not done["exact"] and not quick:
            run.log("quick: an edit was joined to the sound of before; --exact renders the same whole")
        c, s = done["counts"], done["spent"]
        run.log(
            f"{done['seconds']} s: {c['jobs']} jobs, {c['cached']} from the cache, {c['ours']} plug-in chains ours, "
            f"{c['live']} stages by Live in {c['waves']} waves"
        )
        if c["waves"] or s["back"] >= 1:
            run.log(
                f"of that: Live {s['live']} s, the song back in front {s['back']} s, our own jobs {s['ours']} s, "
                f"writing files {s['files']} s"
            )
        if args.fresh:
            render.discard()  # a fresh run's audio will never be asked for again
        if not quick:
            tidy.trim(project)
    if args.as_json:
        print(json.dumps(answer, indent=1))
    return 0


def _export_set(args: argparse.Namespace) -> int:
    from zpkt.daw import liveset

    project = _current(args.project)
    # With substitutes the set read back holds the stand-ins as plug-ins like any other, which no check against
    # Live has trusted yet: the comparison hosts every plug-in on both sides.
    plan.use_trust(None if args.substitutes else trust.trusted())
    with runs.Run(project, "export-set", {"out": args.out, "substitutes": args.substitutes}) as run:
        run.echo = not args.as_json
        made = liveset.export(project, args.out, args.substitutes, run.log)
        wrote = ", ".join(f"{n} {what}" for what, n in made["written"].items()) or "nothing changed"
        run.log(f"{made['set']}: a copy of {Path(made['source']).name} with {wrote}")
        for line in made["left"]:
            run.log(f"left out: {line}")
        back = liveset.verify(
            project, made["set"], args.substitutes, made["left"], args.null, args.start, args.end, args.rate,
            args.keep, run.log,
        )  # fmt: skip
        run.log(
            f"read back without Live: {back['tracks']} tracks, {back['clips']} clips, {back['devices']} devices; "
            + (f"{len(back['differences'])} differences from the project" if back["differences"] else "as the project")
        )
        for line in back["differences"]:
            run.log(f"  differs: {line}")
        rows = back.get("null", {}).get("rows", [])
        for row in rows:
            logbook.checked(
                project,
                {**row, "start": args.start, "end": args.end if args.end is not None else project.end_beat(),
                 "device": "set written back"},
            )  # fmt: skip
        if args.null:
            null = back["null"]
            heard = [r for r in rows if r.get("residual_db") is not None]
            worst = max((r["residual_db"] for r in heard), default=None)
            peak = max((r.get("peak", 0.0) for r in heard), default=0.0)
            run.log(
                f"the project rendered against the set read back ({null['compared']}): {len(heard)} compared, "
                f"the worst difference {worst} dB (-inf: the same samples), the loudest peak {peak:g}"
                + (
                    f"; {len(null['needs_live'])} tracks need Live and were not compared"
                    if null.get("needs_live")
                    else ""
                )
            )
        run.log("Not checked: whether Live opens the file as it stands. Open it in Live once before relying on it.")
        answer = {**made, "read_back": back}
        run.result(**answer)
    if args.as_json:
        print(json.dumps(answer, indent=1))
    return 1 if back["differences"] else 0


def _hosted_tracks(project: Project) -> list[str]:
    return [t["name"] for t in project.tracks if any(s["by"] == "ours" for s in plan.stages(t))]


def _check(args: argparse.Namespace) -> int:
    from zpkt.daw import livepatch, validate

    project = _current(args.project)
    end = args.end if args.end is not None else project.end_beat()
    asked = {"plugins": args.plugins, "warm": args.warm, "tracks": args.track, "start": args.start}
    with runs.Run(project, "check", asked) as run:
        run.echo = not args.as_json
        if args.song:
            plan.use_trust(trust.trusted())
            done = validate.song(
                project, args.start, end, live=livepatch.Door(), rate=args.rate, stems=not args.no_stems, log=run.log
            )
            results = done["results"]
        elif args.warm:
            plan.use_trust(trust.trusted())
            done = validate.warm(project, args.start, end, live=livepatch.Door(), rate=args.rate, log=run.log)
            results = done["results"]
        elif args.plugins:
            plan.use_trust(None)
            names = args.track or _hosted_tracks(project)
            done = validate.plugins(
                project, names, args.start, end, live=livepatch.Door(), rate=args.rate, log=run.log, takes=args.takes
            )
            results = done["results"]
        else:
            if not args.track:
                print("say what to check: --song, --warm, --plugins or --track NAME", file=sys.stderr)
                return 2
            plan.use_trust(trust.trusted())
            done = validate.tracks(
                project, args.track, args.start, end, live=livepatch.Door(), rate=args.rate, log=run.log
            )
            results = list(done["results"].values())
        for r in results:
            logbook.checked(project, r)
            what = r["track"] + (f" / {r['device']}" if r.get("device") else "")
            cold = f"; from an empty cache {r['cold_db']} dB" if r.get("warm") else ""
            run.log(f"{what}: {r['verdict']} (residual {r.get('residual_db')} dB{cold})")
        run.result(results=results, counts=done["counts"], seconds=done["seconds"])
        tidy.trim_cache(project)  # a check fills the cache as a render does
        tidy.trim_fast()
    if args.as_json:
        print(json.dumps(results, indent=1))
    return 0


def _trust(args: argparse.Namespace) -> int:
    if args.name and (args.ours or args.ableton_live or args.auto):
        trust.set_override(args.name, None if args.auto else bool(args.ours))
    for name, row in sorted(trust.load().items()):
        who = "ours" if row.get("ours") else "Live"
        forced = "" if row.get("override") is None else "  (a person's decision)"
        print(f"{who:5} {name:40} {row.get('worst', 'unchecked')}, {len(row.get('checks', {}))} checks{forced}")
    return 0


def _status(args: argparse.Namespace) -> int:
    names = [args.project] if args.project else sorted(runs.projects())
    out = {name: runs.recent(runs.find(name), 8) for name in names}
    if args.as_json:
        print(json.dumps(out, indent=1))
        return 0
    for name, records in out.items():
        print(name)
        for r in records:
            print(f"  {r['state']:8} {r['id']}" + (f"  {r['error']}" if r.get("error") else ""))
            if r["state"] == "running":
                for line in r["lines"][-5:]:
                    print(f"           {line}")
    return 0


def _lab(args: argparse.Namespace) -> int:
    from zpkt.daw import lab

    project = _current(args.project)
    cases = json.loads(Path(args.cases).expanduser().read_text())
    with runs.Run(project, "lab", {"cases": len(cases), "file": args.cases}) as run:
        run.echo = not args.as_json
        out = project.dir / "lab" / time.strftime("%Y%m%d-%H%M%S")
        began = time.time()
        files = lab.run(project, cases, out, rate=args.rate)
        run.log(f"live  {len(files)} cases in {time.time() - began:.1f} s: {out}")
        rows = lab.report(cases, files, project, rate=args.rate)
        (out / "report.json").write_text(json.dumps({"cases": cases, "rows": rows}, indent=1))
        for row in rows:
            said = "not taken over" if row["residual_db"] is None else f"{row['residual_db']} dB from Live"
            run.log(f"{row['case']} ({' > '.join(row['devices']) or 'no device'}): {said}")
        taken = [r["residual_db"] for r in rows if r["residual_db"] is not None]
        run.log(f"{len(taken)} of {len(rows)} cases are the renderer's too; the worst is {max(taken, default=None)} dB")
        run.result(rows=rows, folder=str(out))
    if args.as_json:
        print(json.dumps(rows, indent=1))
    return 0


def _keep(args: argparse.Namespace) -> int:
    from zpkt.daw import keep

    if args.check:
        code = keep.ask(["keep", "--check"])
        if code is None:  # this is that process, or there is none
            print("\n".join(keep.check()) or "no plug-in is open: start `zpkt daw keep` and render something with it")
        return code or 0

    if args.stop:
        print("ended" if keep.end() else "none runs")
        return 0

    def ended(*_: object) -> None:
        raise KeyboardInterrupt  # told to end some other way than ctrl-C: the plug-ins are closed all the same

    signal.signal(signal.SIGTERM, ended)
    keep.serve(
        main, args.cores or max(1, (os.cpu_count() or 4) - 2), lambda line: print(line, flush=True),
        args.idle and args.idle * 60,
    )  # fmt: skip
    return 0


def _alone(args: argparse.Namespace) -> bool:
    """Is this a render that the process which keeps the plug-ins open does not make?"""
    return bool(args.ableton_live or args.on_its_own or args.exact or args.whole_chains or args.fresh or args.into)


def _rendered(args: argparse.Namespace, argv: Sequence[str]) -> int:
    """A render, by the process that keeps the plug-ins open when there is one (zpkt.daw.keep)."""
    if not _alone(args):
        from zpkt.daw import keep

        keep.start()
        code = keep.ask(argv)
        if code is not None:
            return code
    return _render(args)


def _speed(args: argparse.Namespace) -> int:
    from zpkt.daw import speed

    jobs = [(speed.as_it_opens(path), path.parent) for path in (Path(p).expanduser() for p in args.plugin)]
    if not jobs:
        found = [runs.find(name) for name in ([args.project] if args.project else sorted(runs.projects()))]
        seen: set[str] = set()
        for project in found:
            for device in speed.unique(d for t in project.tracks for d in t["devices"]):
                if trust.key(device) not in seen:
                    seen.add(trust.key(device))
                    jobs.append((device, project.dir / "blobs"))
    jobs = [j for j in jobs if (args.only or "").lower() in j[0]["name"].lower()]
    if not jobs:
        print("no hosted plug-ins to time: name a project that has some, or --plugin PATH", file=sys.stderr)
        return 1
    here = speed.machine()

    def say(line: str) -> None:
        if not args.as_json:
            print(line, flush=True)

    under = ", this Python runs under Rosetta" if here["translated"] else ""
    say(f"{here['chip']}, {here['cores']} cores, {here['process']}{under}")
    rows = speed.measure(jobs, rate=args.rate, profile=not args.no_profile, log=say)
    kept = speed.keep(rows)
    if args.as_json:
        print(json.dumps({"machine": here, "plugins": rows}, indent=1))
    say(f"kept in {kept}")
    return 0 if any("error" not in row for row in rows) else 1


def _queue(args: argparse.Namespace) -> int:
    from zpkt.daw import queue

    if args.verb == "work":
        queue.work(lambda line: print(f"{time.strftime('%H:%M:%S')} {line}", flush=True))
    elif args.verb == "ls":
        print(json.dumps(queue.status(), indent=1))
    elif args.verb == "wait":
        print(json.dumps(queue.wait(args.target), indent=1))
    else:
        asked = json.loads(Path(args.cases).expanduser().read_text())
        inputs = {name: Path(path).expanduser() for name, path in asked.get("inputs", {}).items()}
        job = queue.add(runs.find(args.target), asked["cases"], args.rate, inputs, args.who)
        print(json.dumps(queue.wait(job), indent=1) if args.wait else job)
    return 0


def _clean(args: argparse.Namespace) -> int:
    names = [args.project] if args.project else sorted(runs.projects())
    for name in names:
        project = runs.find(name)
        done = tidy.tidy(project, args.cache_gb)
        freed = ", ".join(f"{what} {n / 1e9:.1f} GB" for what, n in done["freed"].items() if n) or "nothing"
        left = ", ".join(f"{what} {n / 1e9:.1f} GB" for what, n in done["left"].items())
        print(f"{project.data['name']}: freed {freed}; left: {left}")
    return 0


def _fast(args: argparse.Namespace) -> int:
    was = places.fast()
    if args.off:
        places.set_fast(None)
        if was and was.is_dir():  # all of it can be made again, and nothing reads it from here on
            freed = tidy.size(was)
            for folder in was.iterdir():
                if folder.is_dir() and ((folder / "cache").is_dir() or (folder / "patch").is_dir()):
                    shutil.rmtree(folder)
            print(f"off: caches are each project's own again; {freed / 1e9:.1f} GB deleted from {was}")
        return 0
    if args.folder or args.gb is not None:
        named = Path(args.folder).expanduser().resolve() if args.folder else was
        if named is None:
            print("name a folder: zpkt daw fast DIR", file=sys.stderr)
            return 1
        places.set_fast(named, args.gb)
    now = places.fast()
    if now is None:
        print("no fast folder: each project keeps its cache and its trips' files in its own folder")
        return 0
    free = shutil.disk_usage(now).free if now.is_dir() else 0
    print(f"{now}: {tidy.size(now) / 1e9:.1f} of {places.fast_gb():g} GB used, {free / 1e9:.0f} GB free on its disk")
    for folder in sorted(now.iterdir()) if now.is_dir() else []:
        if folder.is_dir():
            print(f"  {folder.name}: {tidy.size(folder) / 1e9:.1f} GB")
    return 0


def works_in_live(args: argparse.Namespace) -> bool:
    """The commands that are about Live: they compare with it, or ask it how its devices sound."""
    return args.command in ("check", "lab") or (args.command == "queue" and args.verb == "work")


def _no_round(_args: argparse.Namespace) -> int:
    print("zpkt daw round: the rounds page is the app's, so run this as `zpkt daw round`", file=sys.stderr)
    return 1


def main(
    argv: Sequence[str] | None = None, *, listening_round: Callable[[argparse.Namespace], int] = _no_round
) -> None:
    """`listening_round` runs `zpkt daw round`. The app keeps the rounds and sits above this package, so the `zpkt`
    command hands it in (zpkt.cli)."""
    argv = sys.argv[1:] if argv is None else argv
    args = parse_args(argv)
    if works_in_live(args) and not args.ableton_live:
        sys.exit(f"`zpkt daw {args.command}` works in Ableton Live, so it runs only with --ableton-live on the line.")
    if workers.asker is not None and (args.command != "render" or _alone(args)):
        raise workers.NotHere(f"zpkt daw {args.command}")
    with shadow.beside(args, argv):
        _run(args, argv, listening_round)


def _run(args: argparse.Namespace, argv: Sequence[str], listening_round: Callable[[argparse.Namespace], int]) -> None:
    try:
        commands: dict[str, Callable[[], int]] = {
            "new": lambda: in_rust.run(argv),
            "import": lambda: _import(args),
            "list": _list,
            "plan": lambda: _plan(args),
            "render": lambda: _rendered(args, argv),
            "export-set": lambda: _export_set(args),
            "check": lambda: _check(args),
            "trust": lambda: _trust(args),
            "status": lambda: _status(args),
            "set": lambda: _set(args),
            "knobs": lambda: _knobs(args),
            "save": lambda: _save(args),
            "versions": lambda: _versions(args),
            "open": lambda: _open(args),
            "compare": lambda: _compare(args),
            "export": lambda: _export(args),
            "renders": lambda: _renders(args),
            "say": lambda: _say(args),
            "hear": lambda: in_rust.run(argv),
            "parts": lambda: in_rust.run(argv),
            "chat": lambda: _chat(args),
            "clean": lambda: _clean(args),
            "fast": lambda: _fast(args),
            "lab": lambda: _lab(args),
            "speed": lambda: _speed(args),
            "keep": lambda: _keep(args),
            "queue": lambda: _queue(args),
            "round": lambda: listening_round(args),
        }
        code = commands[args.command]()
    except KeyError as exc:
        sys.exit(str(exc.args[0]))
    except RuntimeError as exc:
        plain = hasattr(exc, "missing") or (args.command in ("say", "chat") and isinstance(exc, ProjectError))
        sys.exit(str(exc) if plain else f"{type(exc).__name__}: {exc}")
    sys.exit(code)
