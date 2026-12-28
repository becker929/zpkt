"""Songs: make a new one, save it, save it under another name, open another (Anthony, 27 November 2026).

A song is a Live set in the rig's sets_dir, or in a project's folder (zpkt.app.projects). The ones the app knows are listed in `<sets_dir>/songs.json`, with the
title the person gave and whether the mix desk's own pages and reference tracks belong to it (`desk`: the HW002 sets
that `contrib/mixdesk/sources.json` was written for). A new song's file is `song_<title in letters>.als`, so the
rig's guards take it as one of ours (`set_prefixes` must hold `song_`).

The desk follows the song: after a new, a save as or an open it is moved onto that set (`Desk.use_song`), so its
History, checkpoints, surfaces and the wrong-set guard are that song's. Each command saves the song in front first
when it is one of the files here, so Live never asks about unsaved changes and nothing is lost.

Commands (zpkt.app.effects): `song.list` is a read; `song.new`, `song.save`, `song.save_as` and `song.open` are moves:
an agent cannot change which song is open (the agent rule refuses its moves).
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from zpkt.ableton_live import config, export, openset, session, ui
from zpkt.app import effects
from zpkt.app.bus import BadRequest, Command, Reply

if TYPE_CHECKING:
    from zpkt.ableton_live.transport import McpTransport
    from zpkt.app.bus import Bus

PREFIX = "song_"
MAX_TITLE = 48


class OpenSong(Protocol):
    """The song the app is on, and what has to follow when that is another one. This is all that the commands here
    and the projects' (zpkt.app.projects) use of the desk."""

    @property
    def set_name(self) -> str: ...

    @property
    def home_set(self) -> str:
        """The set the mix desk's own pages and references were made for."""

    @property
    def conn(self) -> McpTransport: ...

    def use_song(self, name: str) -> None:
        """Move the app onto this set."""

    def push_app(self, msg: dict[str, Any]) -> None:
        """Tell every open page something."""

    def forget_arrangement(self) -> None:
        """The clips are read again: the set is not what it was."""


def index_file() -> Path:
    return config.rig().sets_dir / "songs.json"


def read_index(path: Path | None = None) -> dict[str, Any]:
    """{"current": the song the desk is on (or None), "songs": [{"name", "title", "desk"}]}."""
    path = path or index_file()
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):  # none yet, or a broken file: no songs known (the sets themselves are untouched)
        raw = {}
        if path.is_file() and not path.with_suffix(".broken").exists():
            with contextlib.suppress(OSError):  # kept once, before the next write replaces it
                path.with_suffix(".broken").write_bytes(path.read_bytes())
    raw = raw if isinstance(raw, dict) else {}
    current = raw.get("current")
    listed = raw.get("songs")
    rows: list[Any] = listed if isinstance(listed, list) else []
    seen: set[str] = set()
    kept = []
    for s in rows:  # only whole rows, each song once
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not s["name"] or s["name"] in seen:
            continue
        seen.add(s["name"])
        kept.append({"name": s["name"], "title": str(s.get("title") or s["name"]), "desk": bool(s.get("desk"))})
    return {"current": current if isinstance(current, str) else None, "songs": kept}


def write_index(data: dict[str, Any], path: Path | None = None) -> None:
    path = path or index_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def file_name(title: str) -> str:
    """The set's name for a title: song_ and the title's letters and digits, lower case, joined by _."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    if not words:
        raise BadRequest("give the song a name with at least one letter or digit")
    return PREFIX + "_".join(words)[:MAX_TITLE]


def clean_title(raw: Any) -> str:
    title = " ".join(str(raw or "").split())
    if not title:
        raise BadRequest("give the song a name")
    if len(title) > MAX_TITLE:
        raise BadRequest(f"a song's name has at most {MAX_TITLE} letters")
    return title


def entry(data: dict[str, Any], name: str) -> dict[str, Any] | None:
    return next((s for s in data["songs"] if s["name"] == name), None)


def remember(name: str, title: str | None = None, desk: bool | None = None, path: Path | None = None) -> None:
    """Put `name` in the index (once) and make it the current song."""
    data = read_index(path)
    e = entry(data, name)
    if e is None:
        e = {"name": name, "title": title or name, "desk": bool(desk)}
        data["songs"].append(e)
    else:
        if title:
            e["title"] = title
        if desk is not None:
            e["desk"] = desk
    data["current"] = name
    write_index(data, path)


def is_desk_song(name: str, home: str, path: Path | None = None) -> bool:
    """Whether the mix desk's own pages and reference tracks belong to this set: the set sources.json names, or one
    the index marks so (a copy of it)."""
    if name == home:
        return True
    e = entry(read_index(path), name)
    return bool(e and e.get("desk"))


def listing(front: str) -> dict[str, Any]:
    """The songs the app knows, newest file first, with the one the desk is on (`front`)."""
    data = read_index()
    rig = config.rig()
    rows = []
    for s in data["songs"]:
        f = rig.set_path(s["name"])  # in its project's folder, or in sets_dir
        if not f.exists():
            continue
        rows.append({**s, "modified": f.stat().st_mtime, "current": s["name"] == front})
    rows.sort(key=lambda r: -r["modified"])
    return {"current": front, "songs": rows}


# ---- the steps in Live ----------------------------------------------------------------------------------------------
def _front() -> str:
    try:
        return ui.front_title() or ""
    except ui.UiError:
        return ""


def _save_front() -> bool:
    """Save the set in front when it is a file in sets_dir the rig may save (session.savable: never a finished
    project's). False when there was nothing to save or it is not ours to save."""
    front = _front()
    if not session.savable(front):
        return False
    return session.save(front)


def _wait(test: Callable[[], bool], seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not test():
        if time.monotonic() > deadline:
            raise session.Guard(f"{what} did not happen in {seconds:g} s")
        time.sleep(0.2)


def _new_empty_set(conn: Any) -> None:
    """File > New Live Set, after the set in front was saved: Live shows an empty, unnamed set."""
    before = _front()
    if not ui.menu("File", "New Live Set"):
        raise session.Guard("File > New Live Set stayed disabled")
    _wait(lambda: _front() != before or session._discard_prompt(), 30, "a new empty set")
    _wait(lambda: _front() != before, 30, "a new empty set")
    _wait(lambda: _answers(conn), 30, "Live answering in the new set")


def _answers(conn: Any) -> bool:
    try:
        conn.run("result = 1")
        return True
    except Exception:
        return False


# ---- the commands ---------------------------------------------------------------------------------------------------
def song_list(song: OpenSong, cmd: Command) -> Reply:
    return 200, listing(song.set_name)


def default_set() -> Path | None:
    """The empty set a new song starts as, or None. A new song is a copy of it, opened: no Save panel (whose Where
    popup cannot reach a sets folder on an external drive, 1 Dec 2026), so one step fewer that only a person could
    finish.

    Live ships more than one empty set, and they are not of one age. It refuses a plain Save on a set of an older
    schema than its own ("created with a version of Live that is either older or has fewer features ... please save
    your Set as a new file": Cancel or Save As), and in Live 12.4.16 its DefaultLiveSet.als is such a set
    (MinorVersion 12.0_12117) while its Default MIDI Track.als, one empty MIDI track, is current (12.0_12402). On
    6 Dec 2026 that prompt stopped every song build at song.save. So: of the empty sets that are there, the one of
    the newest schema; among equals the first of
      1. Preferences/Ableton/Live <newest>/BaseFiles/DefaultLiveSet.als (Live writes it only at a File > New Live
         Set of its current run, so it is often not there),
      2. the same file inside the Live app,
      3. the app's Default MIDI Track.als."""
    prefs = sorted(
        Path.home().glob("Library/Preferences/Ableton/Live */BaseFiles/DefaultLiveSet.als"),
        key=lambda p: [int(x) if x.isdigit() else 0 for x in re.findall(r"\d+", p.parent.parent.name)],
    )
    resources = live_app_dir() / "Contents/App-Resources"
    found = [
        p
        for p in (
            *prefs[-1:],
            resources / "Builtin/Templates/DefaultLiveSet.als",
            resources / "Core Library/Defaults/Creating Tracks/MIDI Track/Default MIDI Track.als",
        )
        if p.is_file()
    ]
    if not found:
        return None
    newest = max(set_schema(p) for p in found)
    return next(p for p in found if set_schema(p) == newest)


def set_schema(path: Path) -> tuple[int, ...]:
    """A set file's schema as numbers: the MinorVersion of its root ("12.0_12402" is (12, 0, 12402)). () for a file
    that is not a set."""
    import gzip

    try:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
            head = f.read(600)
    except (OSError, EOFError):
        return ()
    m = re.search(r'MinorVersion="([^"]+)"', head)
    return tuple(int(x) for x in re.findall(r"\d+", m.group(1))) if m else ()


def live_app_dir() -> Path:
    """The Live app's folder: the rig's live_app, a path to the app or its name in /Applications."""
    app = Path(config.rig().live_app)
    return app if app.is_absolute() else Path("/Applications") / f"{app.name.removesuffix('.app')}.app"


def song_new(song: OpenSong, cmd: Command) -> Reply:
    title = clean_title(cmd.args.get("title"))
    name = file_name(title)
    rig = config.rig()
    if rig.set_path(name).exists():
        raise BadRequest(f"there is a song called {title} already; open it, or choose another name")
    if not rig.is_ours(name):
        raise BadRequest(f"the rig does not take {PREFIX}… sets as its own: add {PREFIX!r} to set_prefixes")
    front = _front()
    if not (front and rig.set_path(front).exists()) and ui.menu_enabled("File", "Save Live Set"):
        return 409, {
            "error": f"Live has {front or 'an unsaved set'} in front with changes that are in no file; a new song "
            "would make Live ask what to do with them. Save or close it in Live first (a person decides)."
        }
    template = default_set()
    try:
        _save_front()
        if template is not None:
            import shutil

            rig.sets_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(template, rig.set_path(name))
            session.open_set(song.conn, name, save_current=True)
        else:
            _new_empty_set(song.conn)
            export.save_as(rig.sets_dir, name, project=False)
    except (session.Guard, ui.UiError, OSError) as exc:
        return 409, {"error": str(exc)}
    remember(name, title, desk=False)
    song.use_song(name)
    return 200, {"ok": True, "name": name, "title": title, **listing(song.set_name)}


def song_save(song: OpenSong, cmd: Command) -> Reply:
    front = _front()
    if front != song.set_name:
        return 409, {"error": f"Live has {front or 'an unsaved set'} open, not {song.set_name}"}
    try:
        saved = session.save(front)
    except session.Guard as exc:
        return 409, {"error": str(exc)}
    return 200, {"ok": True, "saved": saved, "name": front}


def song_save_as(song: OpenSong, cmd: Command) -> Reply:
    title = clean_title(cmd.args.get("title"))
    name = file_name(title)
    rig = config.rig()
    if rig.set_path(name).exists():
        raise BadRequest(f"there is a song called {title} already; choose another name")
    was = song.set_name
    try:
        export.save_as(rig.sets_dir, name, project=False)
    except (session.Guard, ui.UiError) as exc:
        return 409, {"error": str(exc)}
    remember(name, title, desk=is_desk_song(was, song.home_set))
    from zpkt.app import line_commands

    line_commands.copy(was, name)  # a new version starts with the timeline it was saved from
    song.use_song(name)
    return 200, {"ok": True, "name": name, "title": title, **listing(song.set_name)}


def song_open(song: OpenSong, cmd: Command) -> Reply:
    name = str(cmd.args.get("name") or "").removesuffix(".als")
    if entry(read_index(), name) is None:
        raise BadRequest(f"no song called {name}")
    if _front() == name:  # Live will not reload the set it has: the desk just follows it
        song.use_song(name)
        remember(name)
        return 200, {"ok": True, "name": name, "seconds": 0.0, **listing(song.set_name)}
    discard = cmd.args.get("unsaved") == "discard"  # the caller chose to drop the front set's unsaved changes
    was = _front() if discard else None
    song.push_app({"t": "busy", "what": "Opening"})  # every page's Songs sheet waits, not only the one that asked
    try:
        seconds = session.open_set(song.conn, name, save_current=not discard)
    except session.Unsaved as exc:
        return 409, {"error": str(exc), "unsaved": exc.front}
    except session.Guard as exc:
        return 409, {"error": str(exc)}
    finally:
        song.push_app({"t": "busy", "what": ""})
    remember(name)
    song.use_song(openset.open_set_name(song.conn) or name)
    dropped = {"unsaved_dropped": was or "an unsaved set"} if discard else {}  # any changes it had are gone
    return 200, {"ok": True, "name": name, "seconds": round(seconds, 2), **dropped, **listing(song.set_name)}


def song_reload(song: OpenSong, cmd: Command) -> Reply:
    """Open the song Live has in front again from its file, after the file was edited offline (a Serum preset written
    with zpkt.ableton_live.serum2, automation with zpkt.ableton_live.als.automate). Live's own unsaved changes are not saved: the
    file is newer. Behind the countdown a person at the Mac can cancel (session.reload_set)."""
    front = _front()
    if front != song.set_name:
        return 409, {"error": f"Live has {front or 'an unsaved set'} open, not {song.set_name}"}
    path = config.rig().set_path(front)
    if not path.exists():
        return 409, {"error": f"there is no file for {front} to open again"}
    try:
        session.reload_set(path, live=song.conn, save_first=False)
    except session.Guard as exc:
        return 409, {"error": str(exc)}
    song.forget_arrangement()
    return 200, {"ok": True, "name": front}


def owns(front: str, cmd: Command) -> bool:
    """Is the command on a song of the agent's own (zpkt.app.effects.OWN_SONG_PREFIX)? song.new and song.open by the
    song they name; every other command by the song the desk is on (`front`)."""
    from zpkt.app.effects import OWN_SONG_PREFIX

    try:
        if cmd.kind == "song.new":
            return file_name(clean_title(cmd.args.get("title"))).startswith(OWN_SONG_PREFIX)
        if cmd.kind == "song.open":
            return str(cmd.args.get("name") or "").removesuffix(".als").startswith(OWN_SONG_PREFIX)
    except BadRequest:
        return False
    return front.startswith(OWN_SONG_PREFIX)


COMMANDS = {
    "song.list": (song_list, False),
    "song.new": (song_new, True),
    "song.save": (song_save, True),
    "song.save_as": (song_save_as, True),
    "song.open": (song_open, True),
    "song.reload": (song_reload, True),
}


def register(bus: Bus, song: OpenSong) -> None:
    for kind, (handler, touches) in COMMANDS.items():

        def run(cmd: Command, handler: Callable[[OpenSong, Command], Reply] = handler) -> Reply:
            return handler(song, cmd)

        spec: dict[str, Any] = {"touches_live": touches}
        if touches:
            spec["guarded"] = False  # they are how Live gets to a set; an agent is refused by the agent rule
        effects.register(bus, kind, run, **spec)


__all__ = ["COMMANDS", "PREFIX", "file_name", "listing", "read_index", "register", "remember"]
