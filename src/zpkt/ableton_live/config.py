"""Rig settings: what Live is called on this Mac and where its sets and data live.

They differ per machine, so none of them is in the repo. Each key comes from its environment
variable, else from ~/.config/zpkt/rig.toml (or the file $ZPKT_RIG_CONFIG names), else a neutral
default:

    key             env                  default
    live_app        ZPKT_LIVE_APP        Ableton Live 12 Suite
    live_port       ZPKT_LIVE_PORT       16619                  the AbletonLiveMCP Remote Script's port; a test
                                                                points it at a FakeLive (zpkt.ableton_live.testing)
    sets_dir        ZPKT_SETS_DIR        ~/Music/zpkt/sets      the Live sets zpkt.ableton_live opens, copies, saves
    projects_dir    ZPKT_PROJECTS_DIR    <sets_dir>/../projects one Live project folder per record, each with a
                                                                project.toml (zpkt.app.projects); a set in one of
                                                                them is found by its name, as one in sets_dir is
    data_dir        ZPKT_DATA_DIR        ~/Music/zpkt/data      probe kits, renders, bench.jsonl
    renders_dir     ZPKT_RENDERS_DIR     ~/Music/zpkt/renders   where `zpkt ableton_live export NAME` writes
    set_prefixes    ZPKT_SET_PREFIXES    zpkt_                  sets the guards accept as ours (comma-
                                                                separated in the environment); new sets
                                                                are named with the first one
    live_prefs_dir  ZPKT_LIVE_PREFS_DIR  the newest ~/Library/Preferences/Ableton/Live */ (Log.txt)
    library_dir     ZPKT_LIBRARY_DIR     ~/Music/zpkt/library   work-in-progress Live projects, one folder per
                                                                track; read-only (zpkt ableton_live library inventory)
    mixdesk_dir     ZPKT_MIXDESK_DIR     (empty: contrib/mixdesk of a source checkout)   the desk's own files
                                                                (desk.json, sources.json, pager.py)
    arranger_dir    ZPKT_ARRANGER_DIR    ~/Music/zpkt/arranger  the arranger's data, read for the Song
                                                                (ARRANGER_DATA still works)
    ask_dir         ZPKT_ASK_DIR         ~/Music/zpkt/ask       Ask's sessions and files
    records_file    ZPKT_RECORDS_FILE    <library_dir>/records.toml   what you have declared done per track,
                                                                which beats the inventory's guess
    abilities_dir   ZPKT_ABILITIES_DIR   <sets_dir>/abilities   code for Live you allowed an agent to run for good
                                                                (the app's abilities), one file each; not per set
    scratch_dir     ZPKT_SCRATCH_DIR     ~/_agent_scratch       the desk's working files (History, surface jobs, the
                                                                renders sources.json names): a "~/_agent_scratch/..."
                                                                path in sources.json is read under it (scratch_path)
    app_live        ZPKT_APP_LIVE        true                   false: `zpkt app` runs without Live, as with
                                                                `--without-live` (src/zpkt/app/README.md)
    edit_model      ZPKT_EDIT_MODEL      (none)                 the small model of `zpkt daw say`: a GGUF file
    edit_model_prompt    ZPKT_EDIT_MODEL_PROMPT    (none)       the sentence that model was trained to read first
    edit_model_runner    ZPKT_EDIT_MODEL_RUNNER    llama-completion   llama.cpp's program that runs it
    edit_model_url  ZPKT_EDIT_MODEL_URL  (none)                 a llama-server that holds the model open, such as
                                                                http://127.0.0.1:8080: asked instead of the file
    edit_model_shadow    ZPKT_EDIT_MODEL_SHADOW    false        true: an agent's edit in `zpkt daw` needs a prompt for
                                                                the model too (shadow mode, zpkt.daw.shadow)
    daw_chat        ZPKT_DAW_CHAT        false                  true: `zpkt daw chat` may ask a model over the network.
                                                                Your words and the song's track list go to OpenRouter
    daw_chat_key    ZPKT_DAW_CHAT_KEY    ~/openrouter.txt       the file that holds your OpenRouter key
    daw_chat_dollars     ZPKT_DAW_CHAT_DOLLARS     2            what `zpkt daw chat` may spend in a day
    daw_chat_program     ZPKT_DAW_CHAT_PROGRAM     (none)       another `zpkt` that makes its edits and renders. None: the
                                                                program in Rust, if you have built it
    daw_chat_offline     ZPKT_DAW_CHAT_OFFLINE     (none)       a small model's file (GGUF) that takes simple messages
                                                                when there is no internet; none: nobody does
    daw_chat_tells  ZPKT_DAW_CHAT_TELLS  (none)                 what else the chat may tell its model, by kind of edit,
                                                                as "notes knobs" (zpkt.daw.chat_kinds)
    daw_chat_rust   ZPKT_DAW_CHAT_RUST   false                  true: `zpkt daw chat` is answered by the program in
                                                                Rust, with no Python (zpkt-daw/crates/zpkt-chat)
    daw_chat_claude  ZPKT_DAW_CHAT_CLAUDE  (none)               the model that Claude Code on this Mac answers the
                                                                chat's page with, as "sonnet"; none: it isn't asked
    daw_chat_passes_on  ZPKT_DAW_CHAT_PASSES_ON  true           on that page, a model that isn't sure passes your
                                                                message to the next one: LFM3, DeepSeek, Claude

A front set without one of the prefixes means someone else is using Live, so the session guards
stop rather than act on it. A key that is retired (RETIRED) is still accepted in the file, and ignored.
A key that this zpkt does not know is told and passed over, unless it is nearly one of the names above.
"""

from __future__ import annotations

import functools
import os
import re
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from difflib import get_close_matches
from pathlib import Path
from typing import Any

CONFIG_FILE = "~/.config/zpkt/rig.toml"
DEFAULTS = {
    "live_app": "Ableton Live 12 Suite",
    "live_port": 16619,
    "sets_dir": "~/Music/zpkt/sets",
    "projects_dir": "",
    "data_dir": "~/Music/zpkt/data",
    "renders_dir": "~/Music/zpkt/renders",
    "set_prefixes": ["zpkt_"],
    "live_prefs_dir": "",
    "library_dir": "~/Music/zpkt/library",
    "records_file": "",
    "mixdesk_dir": "",
    "arranger_dir": "~/Music/zpkt/arranger",
    "ask_dir": "~/Music/zpkt/ask",
    "abilities_dir": "",
    "scratch_dir": "~/_agent_scratch",
    "app_live": True,
    "edit_model": "",
    "edit_model_prompt": "",
    "edit_model_runner": "llama-completion",
    "edit_model_url": "",
    "edit_model_shadow": False,
    "daw_chat": False,
    "daw_chat_key": "~/openrouter.txt",
    "daw_chat_dollars": 2.0,
    "daw_chat_program": "",
    "daw_chat_offline": "",
    "daw_chat_tells": "",
    "daw_chat_rust": False,
    "daw_chat_claude": "",
    "daw_chat_passes_on": True,
}
# Folders an older checkout of the app used when no setting names one; kept only so an existing rig carries on.
LEGACY_DIRS = {
    "arranger_dir": "~/_agent_scratch/arranger",
    "ask_dir": "~/_agent_scratch/zpkt-app/ask",
}
SCRATCH_PREFIX = "~/_agent_scratch"
RETIRED = {"plans_dir": "the plan render cache; zpkt.ableton_live plan was archived on 24 Nov 2026 (zpkt-archive)"}


@dataclass(frozen=True)
class Rig:
    live_app: str
    live_port: int
    sets_dir: Path
    data_dir: Path
    renders_dir: Path
    set_prefixes: tuple[str, ...]
    live_prefs_dir: Path | None
    library_dir: Path
    records_file: Path
    arranger_dir: Path
    ask_dir: Path
    abilities_dir: Path
    mixdesk_dir: Path | None = None  # None: contrib/mixdesk of a source checkout
    scratch_dir: Path = field(default_factory=lambda: Path(SCRATCH_PREFIX).expanduser())
    projects_dir: Path | None = None  # None: "projects" beside sets_dir
    app_live: bool = True  # false: the app never reaches Live
    edit_model: str = ""  # of `zpkt daw say` (zpkt.daw.say)
    edit_model_prompt: str = ""
    edit_model_runner: str = "llama-completion"
    edit_model_url: str = ""
    edit_model_shadow: bool = False  # an agent's edit needs a prompt for the model too (zpkt.daw.shadow)
    daw_chat: bool = False  # `zpkt daw chat` may go over the network (zpkt.daw.chat)
    daw_chat_key: Path = Path("~/openrouter.txt")
    daw_chat_dollars: float = 2.0  # a day
    daw_chat_program: str = ""
    daw_chat_offline: Path | None = None  # zpkt.daw.offline
    daw_chat_tells: frozenset[str] = frozenset()  # the kinds of zpkt.daw.chat_kinds whose facts may leave
    daw_chat_rust: bool = False  # the program in Rust reads this one: `zpkt daw chat` with no Python
    daw_chat_claude: str = ""  # and this one: what Claude Code answers its page with
    daw_chat_passes_on: bool = True  # and this one: an unsure model passes the message on

    @property
    def projects(self) -> Path:
        """The folder of the projects: one Live project folder per record."""
        return self.projects_dir or self.sets_dir.parent / "projects"

    def set_home(self, name: str) -> Path:
        """The folder a set named `name` is in: a project's folder when one holds `<name>.als`, else sets_dir. Set
        names are told apart across projects by the name itself, so the first one found is the one."""
        try:
            folders = sorted(f for f in self.projects.iterdir() if f.is_dir())
        except OSError:
            folders = []
        for folder in folders:
            if (folder / f"{name}.als").is_file():
                return folder
        return self.sets_dir

    def scratch_path(self, text: str) -> Path:
        """A path as sources.json and older files write it: "~/_agent_scratch/..." is read under scratch_dir (which
        may be on another disk); anything else as written, with ~ expanded."""
        if text == SCRATCH_PREFIX or text.startswith(SCRATCH_PREFIX + "/"):
            return self.scratch_dir / text[len(SCRATCH_PREFIX) :].lstrip("/")
        return Path(text).expanduser()

    def set_path(self, name: str) -> Path:
        """The .als of a set named `name`: in the project that holds it, else in sets_dir."""
        return self.set_home(name) / f"{name}.als"

    def is_ours(self, set_name: str) -> bool:
        return set_name.startswith(self.set_prefixes)

    @property
    def new_set_prefix(self) -> str:
        return self.set_prefixes[0]

    @property
    def live_log(self) -> Path | None:
        return self.live_prefs_dir / "Log.txt" if self.live_prefs_dir else None


def load(env: Mapping[str, str] = os.environ, path: str | Path | None = None) -> Rig:
    """Read the settings: environment over the TOML file over the defaults."""
    file = Path(path or env.get("ZPKT_RIG_CONFIG") or CONFIG_FILE).expanduser()
    values: dict[str, Any] = dict(DEFAULTS)
    if file.exists():
        loaded = tomllib.loads(file.read_text())
        unknown = loaded.keys() - DEFAULTS.keys() - RETIRED.keys()
        meant = {key: near[0] for key in unknown if (near := get_close_matches(key, DEFAULTS, 1, cutoff=0.85))}
        if meant:  # a slip of the pen in a setting that guards something must not go by
            raise ValueError(f"{file}: unknown keys {sorted(meant)}; known: {sorted(DEFAULTS)}")
        if unknown:  # another checkout may be newer, and read the same file
            print(f"{file}: this zpkt does not know {', '.join(sorted(unknown))}, and goes on without", file=sys.stderr)
        values.update({k: v for k, v in loaded.items() if k in DEFAULTS})
    if env.get("ARRANGER_DATA"):  # the arranger's own name for its folder
        values["arranger_dir"] = env["ARRANGER_DATA"]
    for key in DEFAULTS:
        if env.get(f"ZPKT_{key.upper()}"):
            values[key] = env[f"ZPKT_{key.upper()}"]
    for key, old in LEGACY_DIRS.items():
        unset = values[key] == DEFAULTS[key]  # not set anywhere: an old folder that exists still wins
        if unset and Path(old).expanduser().is_dir() and not Path(values[key]).expanduser().is_dir():
            values[key] = old
    prefixes = values["set_prefixes"]
    if isinstance(prefixes, str):
        prefixes = [p.strip() for p in prefixes.split(",")]
    prefixes = tuple(p for p in prefixes if p)
    if not prefixes:
        raise ValueError("set_prefixes is empty: the guards would accept any set")
    return Rig(
        live_app=values["live_app"],
        live_port=_port(values["live_port"]),
        sets_dir=Path(values["sets_dir"]).expanduser(),
        data_dir=Path(values["data_dir"]).expanduser(),
        renders_dir=Path(values["renders_dir"]).expanduser(),
        set_prefixes=prefixes,
        live_prefs_dir=(
            Path(values["live_prefs_dir"]).expanduser() if values["live_prefs_dir"] else _newest_live_prefs()
        ),
        library_dir=Path(values["library_dir"]).expanduser(),
        records_file=Path(values["records_file"] or Path(values["library_dir"]) / "records.toml").expanduser(),
        mixdesk_dir=Path(values["mixdesk_dir"]).expanduser() if values["mixdesk_dir"] else None,
        arranger_dir=Path(values["arranger_dir"]).expanduser(),
        ask_dir=Path(values["ask_dir"]).expanduser(),
        abilities_dir=Path(values["abilities_dir"] or Path(values["sets_dir"]) / "abilities").expanduser(),
        scratch_dir=Path(values["scratch_dir"]).expanduser(),
        projects_dir=Path(values["projects_dir"]).expanduser() if values["projects_dir"] else None,
        app_live=_switch("app_live", values["app_live"]),
        edit_model=str(values["edit_model"]),
        edit_model_prompt=str(values["edit_model_prompt"]),
        edit_model_runner=str(values["edit_model_runner"]),
        edit_model_url=str(values["edit_model_url"]),
        edit_model_shadow=_switch("edit_model_shadow", values["edit_model_shadow"]),
        daw_chat=_switch("daw_chat", values["daw_chat"]),
        daw_chat_key=Path(values["daw_chat_key"]).expanduser(),
        daw_chat_dollars=float(values["daw_chat_dollars"]),
        daw_chat_program=str(values["daw_chat_program"]),
        daw_chat_offline=Path(values["daw_chat_offline"]).expanduser() if values["daw_chat_offline"] else None,
        daw_chat_tells=_names(values["daw_chat_tells"]),
        daw_chat_rust=_switch("daw_chat_rust", values["daw_chat_rust"]),
        daw_chat_claude=str(values["daw_chat_claude"]),
        daw_chat_passes_on=_switch("daw_chat_passes_on", values["daw_chat_passes_on"]),
    )


def _switch(key: str, value: Any) -> bool:
    """True or false from the file, or the same as text from the environment."""
    said = {"true": True, "1": True, "on": True, "false": False, "0": False, "off": False}
    if isinstance(value, bool):
        return value
    if str(value).strip().lower() in said:
        return said[str(value).strip().lower()]
    raise ValueError(f"{key} is true or false, not {value!r}")


def _names(value: Any) -> frozenset[str]:
    """Names from a list in the file, or from a text with commas or spaces."""
    return frozenset(
        str(name).lower() for name in (value if isinstance(value, list) else str(value).replace(",", " ").split())
    )


def _port(value: Any) -> int:
    """A TCP port from the file (a number) or the environment (text)."""
    try:
        port = int(value)
    except (TypeError, ValueError):
        port = 0
    if isinstance(value, bool) or not 0 < port < 65536 or str(port) != str(value).strip():
        raise ValueError(f"live_port must be a TCP port number (1-65535), not {value!r}")
    return port


@functools.cache
def rig() -> Rig:
    """This process's settings, read once. Tests call rig.cache_clear() after changing them."""
    return load()


ABLETON_PREFS = Path("~/Library/Preferences/Ableton").expanduser()


def _newest_live_prefs(root: Path = ABLETON_PREFS) -> Path | None:
    """The preferences folder of the newest Live installed ("Live 12.4.6" beats "Live 12.4.5")."""

    def version(p: Path) -> tuple[int, ...]:
        return tuple(int(n) for n in re.findall(r"\d+", p.name))

    folders = [p for p in root.glob("Live *") if p.is_dir()] if root.is_dir() else []
    return max(folders, key=version, default=None)
