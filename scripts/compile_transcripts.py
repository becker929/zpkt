"""What people asked agents to change in their songs, and which edits followed: compiled from the transcripts on this Mac.

    .venv/bin/python scripts/compile_transcripts.py            # writes <data_dir>/daw/transcripts.jsonl, prints counts
    .venv/bin/python scripts/compile_transcripts.py --dry-run  # only the counts
    .venv/bin/python scripts/compile_transcripts.py --missed   # also which programs ran after an ask with no edit found

It reads the transcripts of Claude Code, of Gemini CLI, of zpkt's own app and its forerunner, and of Antigravity. It
changes none of them. What it writes stays on this machine and is readable by its owner alone. **It prints counts and
never a line of what somebody wrote.**

A row of the file is one thing a person typed:

    asked       their words; keys, tokens and addresses are taken out
    sound       true: the words ask for a change of the sound. false: they do not, but edits of a song followed
    song        the project or set that the agent worked on: named by a command of this session, or the only one that the
                files of this machine show around that time (zpkt.daw.songs_at). null: nobody knows
    song_from   which of these it was
    edits       what the agent then did, up to the person's next words: {"way", "did", "failed"}. `way` is "zpkt daw"
                (its edit lines) or "live" (the call or the Python that changed Live). `tried` instead of `did`: rendered, not kept.
                `tracks`: the names behind the numbers of tracks, as Live listed them to the agent before
    kept        "kept", "tried" or null (no edit); "taken back" when the next words, or `--clear`, say so
    then        their next words, which often say whether it was right

Left out: what a program sent in a person's place, a subagent's orders (its edits count for the person's words before
them), and what neither asks for a sound nor was followed by an edit. Which words ask for a sound is a rule of thumb
(`asks_for_sound`), so read some rows before you build on them.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import time
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import locked, songs_at
from zpkt.daw.asked import MOST, asks_for_sound, clean, of_app, of_claude, of_gemini, typed, when

Record = dict[str, Any]


@dataclass
class Ask:
    """One thing a person typed, or (`text` empty) the edits of a subagent, which belong to the words before them."""

    source: str
    session: str
    t: float
    text: str
    ident: str = ""
    song: str | None = None
    song_from: str = ""
    edits: list[Record] = field(default_factory=list)
    cleared: bool = False
    then: str = ""
    ran: Counter[str] = field(default_factory=Counter)  # the tools and programs that were used, by name


# ---- the edits in a call ---------------------------------------------------------------------------------------------

LIVE_MOST = 40_000  # letters of a call to Live: a list of notes is long, and what follows it counts too
LIVE_TOOLS = ("change_live", "propose_live")
LIVE_VERBS = {  # commands of `zpkt ableton_live` (once `zpkt live`, `zpkt hands`) that change a song
    ("exec",), ("checkpoint", "put"), ("state", "put"), ("device", "load"), ("device", "set"), ("clip", "create"),
    ("surface", "apply"), ("als", "automate"), ("set",), ("mix",), ("sweep",),
}  # fmt: skip
WRITES = re.compile(r"\.\w+\s*=(?!=)|\b(?:delete|duplicate|create|insert|move|load|set|add|remove|replace)_?\w*\s*\(")
IN_PYTHON = re.compile(  # a script in the command itself that talks to Live
    r"\bpython[\d.]*\b.*(?:zpkt\.ableton_live|zpkt\.live|LiveConnection|transport|\b16619\b|\blive\.exec|song\.tracks)",
    re.S,
)
FLAGS_ALONE = {"--clear", "--json", "--pre", "--cold", "--fresh", "--exact", "--play", "--stay", "--ableton-live",
               "--no-live", "--substitutes", "--no-substitutes", "--on-its-own", "--all-ours", "--whole-chains"}  # fmt: skip


def commands(text: str) -> Iterator[list[str]]:
    """The commands of a shell line, each as its words."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    out: list[str] = []
    try:
        for word in lexer:
            if word and set(word) <= set(";&|()\n"):
                yield out
                out = []
            else:
                out.append(word)
    except ValueError:  # a quote that is never closed, as in a script inside the command
        pass
    yield out


def _program(words: list[str]) -> list[str]:
    """A command from its program on: without the settings before it, `uv run` and the folder."""
    words = [w for w in words if w]
    while words and re.match(r"\w+=", words[0]):
        words = words[1:]
    if words[:2] == ["uv", "run"]:
        words = words[2:]
        while words and words[0].startswith("-"):
            words = words[1:]
    return [words[0].rsplit("/", 1)[-1], *words[1:]] if words else []


def _with_zpkt(words: list[str]) -> list[str]:
    """`hands exec ...`, a program of its own until November 2026, as the `zpkt hands exec ...` that it became."""
    own = _program(words)
    return ["zpkt", *own] if own and own[0] == "hands" else words


def of_shell(text: str) -> tuple[list[Record], str | None, bool]:
    """The edits in a shell command, the song it names, and whether it drops the edits made before."""
    edits, song, cleared = list[Record](), None, False
    if IN_PYTHON.search(text) and WRITES.search(text):
        edits.append({"way": "live", "did": [clean(text)[:LIVE_MOST]]})
    if "zpkt" not in text and "hands" not in text:
        return edits, song, cleared
    for words in commands(text):
        words = _with_zpkt(words)
        at = next(
            (
                i
                for i, w in enumerate(words)
                if w.rsplit("/", 1)[-1] in ("zpkt", "zpkt.cli", "zpkt-rust", "zpkt-python")
            ),
            None,
        )
        if at is None or len(words) < at + 3:
            continue
        part, rest = words[at + 1], words[at + 2 :]
        if part == "daw" and rest[0] in ("set", "render", "say") and len(rest) > 1:
            plain, named, k = list[str](), dict[str, list[str]](), 1
            while k < len(rest):
                if rest[k].startswith("--") and rest[k] not in FLAGS_ALONE and k + 1 < len(rest):
                    named.setdefault(rest[k], []).append(rest[k + 1])
                    k += 1
                elif not rest[k].startswith("--"):
                    plain.append(rest[k])
                k += 1
            song = plain[0] if plain else song
            cleared |= "--clear" in rest
            did = [e for e in plain[1:] if not re.search(r":\s*clips\s*$", e)] if rest[0] == "set" else []
            tried = [v for flag in ("--variant", "--vary") for v in named.get(flag, []) if v.strip().lower() != "as is"]
            if did:
                edits.append({"way": "zpkt daw", "did": did})
            if tried:
                edits.append({"way": "zpkt daw", "tried": tried})
        elif part in ("ableton_live", "live", "hands"):
            if rest[0] == "open" and len(rest) > 1 and not rest[1].startswith("-"):
                song = rest[1]
            verb = (rest[0],) if (rest[0],) in LIVE_VERBS else tuple(rest[:2])
            if verb in LIVE_VERBS and (verb != ("exec",) or WRITES.search(" ".join(rest[1:]))):
                edits.append({"way": "live", "did": [clean(shlex.join(rest))[:LIVE_MOST]]})
    return edits, song, cleared


SET = re.compile(r"([^/\"'\n=:]+)\.als\b")


def names_a_song(args: Any) -> str | None:
    """The one song that a call is about, by the set or the project that it names. None: it names none, or several."""
    if not isinstance(args, dict):
        return None
    said = " ".join(str(v) for v in args.values() if isinstance(v, str))
    sets = [
        name.strip().rsplit(" ", 1)[-1] if name.strip().startswith("-") else name.strip() for name in SET.findall(said)
    ]
    named = [*sets, *(str(args[k]) for k in ("project", "set", "set_name", "song") if isinstance(args.get(k), str))]
    songs = {locked.key(name): name for name in named if locked.key(name)}
    return next(iter(songs.values())) if len(songs) == 1 else None


def of_call(name: str, args: Any) -> tuple[list[Record], str | None, bool]:
    """The same of any tool's call: a shell, or one of the app's own tools."""
    args = args if isinstance(args, dict) else {}
    tool = re.split(r"__|\.|/", name)[-1]
    if tool == "daw_edit" and args.get("lines"):
        lines = args["lines"] if isinstance(args["lines"], list) else [args["lines"]]
        return [{"way": "zpkt daw", "did": [str(x) for x in lines]}], args.get("project"), False
    if tool == "daw_render" and args.get("edits"):
        lines = args["edits"] if isinstance(args["edits"], list) else [args["edits"]]
        return [{"way": "zpkt daw", "tried": ["; ".join(map(str, lines))]}], args.get("project"), False
    if tool in LIVE_TOOLS:
        return [{"way": "live", "did": [clean(json.dumps(args, ensure_ascii=False))[:LIVE_MOST]]}], None, False
    command = args.get("command") or args.get("CommandLine") or args.get("cmd")
    return of_shell(command) if isinstance(command, str) else ([], None, False)


def used(name: str, args: Any) -> list[str]:
    """What a call ran: the tool's name, or the programs of a shell command. Nothing else, because the rest of a command
    can hold somebody's words, and so can a line that was read wrong. So only the programs in KNOWN go by name."""
    args = args if isinstance(args, dict) else {}
    command = args.get("command") or args.get("CommandLine") or args.get("cmd")
    if not isinstance(command, str):
        return [name if re.fullmatch(r"[A-Za-z][A-Za-z_]{1,40}", name) else "a tool"]
    out = []
    for words in commands(command.split("<<", 1)[0]):
        own = _program(words)[:1]
        if own and own[0] not in LOOKS and re.fullmatch(r"[a-z][\w.-]*", own[0]):
            out.append(own[0] if own[0] in KNOWN else "something else")
    return out


KNOWN = {"zpkt", "hands", "ears", "python", "python3", "uv", "node", "npx", "make", "bash", "zsh", "sh", "curl",
         "ffmpeg", "sox", "open", "osascript", "tailscale", "pytest", "ruff", "pip", "npm", "gh", "launchctl"}  # fmt: skip
LOOKS = {"cd", "ls", "cat", "echo", "head", "tail", "grep", "rg", "sed", "wc", "sleep", "find", "git", "export", "done",
         "for", "do", "if", "then", "fi", "true", "jq", "sort", "mkdir", "pwd", "which", "test"}  # fmt: skip


# ---- the places ------------------------------------------------------------------------------------------------------


LISTS = re.compile(r"enumerate\(\s*(?:list\()?[\w.]*\btracks\b")  # code for Live that lists the tracks by number
BY_NUMBER = re.compile(r"\btracks\[|\bdevice (?:load|set) '?\d|\bclip create '?\d")
CHANGES_TRACKS = re.compile(r"(?:create|duplicate|delete|move|group)\w*_tracks?\b|\bopen\b")
LISTED = (  # how such a list looks when it is printed: (0, 'Kick'), {"index": 0, "name": "Kick"}, 0: Kick
    re.compile(r"""[(\[{]\s*(\d{1,3}),\s*(['"])(.{1,80}?)\2"""),
    re.compile(r"""(?:i|n|idx|index|track)['"]:\s*(\d{1,3}),\s*['"]\w+['"]:\s*(['"])(.{1,80}?)\2"""),
    re.compile(r"""['"]?\b(\d{1,3})['"]?:\s*(['"])(.{1,80}?)\2"""),
    re.compile(r"""(?:^|\n|\\n)\s*(\d{1,3})[:.)]?(\s)\s*(\S[^\n\\|]{0,79})"""),
)


def numbered(text: str) -> dict[str, str]:
    """The names of the tracks by their numbers, from what Live answered. {}: it is no such list, or not a whole one."""
    text = text.replace('\\"', '"').replace("\\'", "'")
    for rule in LISTED:
        found = {int(m[1]): m[3].strip() for m in reversed([*rule.finditer(text)])}  # the first of each number
        if len(found) > 1 and [*sorted(found)] == [*range(len(found))]:
            return {str(n): name for n, name in sorted(found.items())}
    return {}


OWN, EARLIER, SESSION = "a command after it", "an earlier command", "the only song of its session"


class Reader:
    """One transcript, read from its start to its end a line at a time."""

    def __init__(self, source: str, session: str) -> None:
        self.source, self.session = source, session
        self.asks: list[Ask] = []
        self.counts: Counter[str] = Counter()
        self.calls: dict[str, list[Record]] = {}
        self.tracks: dict[str, str] = {}  # Live's tracks by their numbers, as it listed them last
        self.lists: set[str] = set()  # the calls that asked for such a list
        self.song: str | None = None
        self.zpkt = False

    def ask(self, text: str, t: float, ident: str = "") -> None:
        if text:
            self.counts["typed"] += 1
            self.asks.append(Ask(self.source, self.session, t, text, ident, self.song, EARLIER if self.song else ""))

    def call(self, name: str, args: Any, ident: str, t: float, failed: bool = False) -> None:
        edits, song, cleared = of_call(name, args)
        named = song or names_a_song(args)
        if named and locked.key(named) != locked.key(self.song):
            self.tracks = {}
        self.song = named or self.song
        self._numbers(args, ident, edits)
        if named and self.asks and self.asks[-1].song_from != OWN:
            self.asks[-1].song, self.asks[-1].song_from = named, OWN
        if self.asks:
            self.asks[-1].ran.update(used(name, args))
        if not edits and not cleared:
            return
        if not self.asks:  # a subagent, or a transcript that begins in the middle
            self.asks.append(Ask(self.source, self.session, t, ""))
        last = self.asks[-1]
        if not last.text:
            last = Ask(self.source, self.session, t, "")
            self.asks.append(last)
        last.song, last.cleared = last.song or self.song, last.cleared or cleared
        for edit in edits:
            edit |= {"failed": True} if failed else {}
        last.edits += edits
        self.calls[ident] = edits

    def _numbers(self, args: Any, ident: str, edits: list[Record]) -> None:
        said = json.dumps(args, ensure_ascii=False) if args else ""
        for edit in edits:
            if edit["way"] == "live" and self.tracks and BY_NUMBER.search(edit["did"][0]):
                edit["tracks"] = self.tracks
        if edits and CHANGES_TRACKS.search(said):
            self.tracks = {}  # the numbers are others now
        if len(re.findall(r"\benumerate\b", said)) == 1 and LISTS.search(said):
            self.lists.add(ident)

    def answered(self, ident: str, answer: Any) -> None:
        """What a call answered: read only when it was asked for the list of tracks."""
        if ident in self.lists:
            text = answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)
            self.tracks = numbered(text) or self.tracks

    def failed(self, ident: str) -> None:
        for edit in self.calls.get(ident, []):
            edit["failed"] = True


def claude_code(r: Reader, lines: Iterable[bytes]) -> None:
    for line in lines:
        r.zpkt = r.zpkt or b"zpkt" in line
        user = b'"type":"user"' in line or b"queued_command" in line
        answer = user and b'"tool_result"' in line and b'"is_error":true' not in line
        if answer and not any(ident.encode() in line for ident in r.lists):
            continue
        if not user and not (
            b'"tool_use"' in line and any(word in line for word in (b"zpkt", b"_live", b"daw_", b".als"))
        ):
            continue  # most of a transcript is what tools answered: not worth reading as JSON
        try:
            row = json.loads(line)
        except ValueError:
            continue
        kind, t, message = row.get("type"), when(row.get("timestamp")), row.get("message") or {}
        if row.get("isSidechain"):
            r.session = str(row.get("sessionId") or r.session)
        content = message.get("content")
        for b in content if isinstance(content, list) and kind in ("assistant", "user") else []:
            if isinstance(b, dict) and kind == "assistant" and b.get("type") == "tool_use":
                r.call(str(b.get("name")), b.get("input"), str(b.get("id")), t)
            if isinstance(b, dict) and kind == "user" and b.get("type") == "tool_result" and b.get("is_error"):
                r.failed(str(b.get("tool_use_id")))
            elif isinstance(b, dict) and kind == "user" and b.get("type") == "tool_result":
                r.answered(str(b.get("tool_use_id")), b.get("content"))
        said = of_claude(row)
        if said and said.by == "program":
            r.counts["sent by a program"] += 1  # the app's chats are read from the app itself
        elif said:
            r.counts[f"door: {row.get('entrypoint') or 'not said'}"] += 1
            r.ask(said.text, said.t, said.ident)


def gemini_cli(r: Reader, lines: Iterable[bytes]) -> None:
    for line in lines:
        r.zpkt = r.zpkt or b"zpkt" in line
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        t = when(row.get("timestamp"))
        if said := of_gemini(row):
            r.ask(said.text, said.t, said.ident)
        for call in row.get("toolCalls") or []:
            if isinstance(call, dict) and str(call.get("id")) not in r.calls:  # a turn is written again as it grows
                r.call(str(call.get("name")), call.get("args"), str(call.get("id")), t, call.get("status") == "error")
                r.answered(str(call.get("id")), call.get("result"))


def app_chat(r: Reader, lines: Iterable[bytes]) -> None:
    r.zpkt = True
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        kind, t = row.get("type"), when(row.get("t"))
        if (said := of_app(row)) and said.by == "person":
            r.ask(said.text, said.t)
        elif kind == "tool_use":
            r.call(str(row.get("tool_name")), row.get("parameters"), str(row.get("tool_id")), t)
        elif kind == "tool_result" and row.get("status") == "error":
            r.failed(str(row.get("tool_id")))
        elif kind == "tool_result":
            r.answered(str(row.get("tool_id")), row.get("output"))


def antigravity(r: Reader, lines: Iterable[bytes]) -> None:
    for line in lines:
        r.zpkt = r.zpkt or b"zpkt" in line
        try:
            row = json.loads(line)
        except ValueError:
            continue
        t = when(row.get("created_at"))
        if "USER" in str(row.get("type")).upper() and "USER" in str(row.get("source")).upper():
            r.ask(typed(row.get("content")), t)
        for call in row.get("tool_calls") or []:
            if isinstance(call, dict):
                r.call(str(call.get("name")), call.get("args"), f"{row.get('step_index')}", t)


READERS = {"claude code": claude_code, "gemini cli": gemini_cli, "app": app_chat, "gemini web": app_chat,
           "antigravity": antigravity}  # fmt: skip


def places(home: Path) -> list[tuple[str, Path]]:
    """Every transcript there is, the app's own first: what it sent on to Claude Code is there a second time."""
    found = [
        ("app", config.rig().ask_dir / "sessions", "*.jsonl"),
        ("gemini web", home / "gemini-web/data", "**/*.jsonl"),
        ("gemini cli", home / ".gemini/tmp", "*/chats/*.jsonl"),
        ("antigravity", home / ".gemini/antigravity/brain", "**/*.jsonl"),
        ("claude code", home / ".claude/projects", "**/*.jsonl"),
    ]
    return [(source, file) for source, folder, what in found for file in sorted(folder.glob(what)) if file.is_file()]


def read(place: tuple[str, Path]) -> tuple[str, list[Ask], Counter[str]]:
    source, file = place
    r = Reader(source, file.stem)
    r.counts["files"] = 1
    try:
        with file.open("rb") as lines:
            READERS[source](r, lines)
    except OSError:
        r.counts["files that could not be read"] = 1
    if not r.zpkt:  # nothing to do with zpkt
        return source, [], r.counts
    r.counts["files about zpkt"] = 1
    return source, r.asks, r.counts


# ---- all of it -------------------------------------------------------------------------------------------------------

BACK = re.compile(r"\b(?:undo|revert|go back|put (?:it|that) back|as it was|worse|don'?t like|not that)\b", re.I)


def joined(asks: Iterable[Ask]) -> list[Ask]:
    """Each thing a person typed once, with the edits of the subagents that it set to work, and what they said next."""
    asks = list(asks)
    sessions: dict[str, list[Ask]] = {}
    for ask in asks:
        if ask.text:
            sessions.setdefault(f"{ask.source}/{ask.session}", []).append(ask)
    for own in sessions.values():
        own.sort(key=lambda a: a.t)
        for one, after in pairwise(own):
            one.then = after.text
    for ask in asks:
        if not ask.text:
            before = [a for a in sessions.get(f"{ask.source}/{ask.session}", []) if a.t <= ask.t]
            if before:
                before[-1].edits += ask.edits
                if ask.song and before[-1].song_from != OWN:
                    before[-1].song, before[-1].song_from = ask.song, OWN
                before[-1].cleared |= ask.cleared
    # A session that was taken up again is written once more, and an app's chat is in Claude Code's too: one is enough,
    # the one that has the edits.
    by_words: dict[str, list[Ask]] = {}
    for ask in (ask for own in sessions.values() for ask in own):
        alike = by_words.setdefault(" ".join(ask.text.lower().split())[:300], [])
        for k, other in enumerate(alike):
            if (ask.ident and ask.ident == other.ident) or abs(ask.t - other.t) < 600:
                if (len(ask.edits), bool(ask.then)) > (len(other.edits), bool(other.then)):
                    alike[k] = ask
                break
        else:
            alike.append(ask)
    return [ask for alike in by_words.values() for ask in alike]


def find_songs(asks: Iterable[Ask], known: Sequence[songs_at.At]) -> None:
    """The song of each ask, where it can be known. A command after it says it for certain. A command before it may be
    about the song before: where the machine's files show another one at that time, nobody knows."""
    asks = list(asks)
    of: dict[str, dict[str, str]] = {}
    for ask in asks:
        if ask.song:
            of.setdefault(f"{ask.source}/{ask.session}", {}).setdefault(locked.key(ask.song), ask.song)
    for ask in asks:
        if ask.song_from == OWN:
            continue
        there, how = songs_at.near(known, ask.t)
        if ask.song and there and there != locked.key(ask.song):
            ask.song, ask.song_from = None, ""
        elif not ask.song:
            own = of.get(f"{ask.source}/{ask.session}", {})
            only = next(iter(own.items())) if len(own) == 1 else ("", "")
            if only[0] and there in ("", only[0]):
                ask.song, ask.song_from = only[1], SESSION
            elif there and not own.keys() - {there}:
                ask.song, ask.song_from = there, how


def row_of(ask: Ask, sound: bool) -> Record:
    good = [e for e in ask.edits if not e.get("failed")]
    kept = "kept" if any("did" in e for e in good) else "tried" if good else None
    if kept and (ask.cleared or (len(ask.then) < 300 and BACK.search(ask.then))):
        kept = "taken back"
    edits = [{k: [clean(x) for x in v] if isinstance(v, list) else v for k, v in e.items()} for e in ask.edits]
    day = datetime.fromtimestamp(ask.t).astimezone().isoformat(timespec="seconds") if ask.t else None
    return {
        "t": day, "from": ask.source, "session": ask.session, "asked": clean(ask.text[: 2 * MOST])[:MOST], "sound": sound,
        "song": ask.song, "song_from": ask.song_from or None, "edits": edits, "kept": kept, "then": clean(ask.then[:600])[:300],
    }  # fmt: skip


TIMED = re.compile(r"\bmove [\d.]+ [\d.]+ to \d+\.\d{4,}")  # scripts/time_edits.py moves a clip by a hair first


def renders() -> Counter[str]:
    """The renders with edits that `zpkt daw` wrote down itself. They have nobody's words, so they are only counted."""
    from zpkt.daw import runs

    out: Counter[str] = Counter()
    for folder in runs.projects().values():
        for file in (folder / "runs").glob("*.json"):
            try:
                asked = json.loads(file.read_text()).get("asked") or {}
            except (OSError, ValueError, AttributeError):
                continue
            edits = [*(asked.get("variants") or []), *(asked.get("edits") or [])]
            if edits:
                out["by the timing script" if TIMED.search(" ".join(map(str, edits))) else "others"] += 1
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=Path.home())
    p.add_argument("--out", type=Path, help="default: <data_dir>/daw/transcripts.jsonl")
    p.add_argument("--dry-run", action="store_true", help="write nothing")
    p.add_argument("--missed", action="store_true", help="count what ran after the asks that have no edit")
    p.add_argument("--workers", type=int, default=4)
    args = p.parse_args()
    began, todo = time.perf_counter(), places(args.home)
    asks, counts = list[Ask](), dict[str, Counter[str]]()
    with ProcessPoolExecutor(max(1, args.workers)) as pool:
        for source, some, n in pool.map(read, todo, chunksize=4):
            asks += some
            counts.setdefault(source, Counter()).update(n)
    rows, missed = list[Record](), Counter[str]()
    asks = joined(asks)
    known = songs_at.all_of_them()
    find_songs(asks, known)
    for ask in asks:
        sound = asks_for_sound(ask.text)
        if sound and not ask.edits:
            missed.update(set(ask.ran) or {"nothing"})
        if sound or ask.edits:
            rows.append(row_of(ask, sound))
    rows.sort(key=lambda row: row["t"] or "")

    for source, n in counts.items():
        print(f"{source}: " + ", ".join(f"{v} {k}" for k, v in sorted(n.items())))
    ways = [{e["way"] for e in row["edits"]} for row in rows]
    print(f"\n{len(rows)} rows")
    for what, those in {
        "ask for a sound, and edits followed": [r for r in rows if r["sound"] and r["edits"]],
        "ask for a sound, no edit found": [r for r in rows if r["sound"] and not r["edits"]],
        "edits followed, the words are no order for a sound": [r for r in rows if not r["sound"]],
    }.items():
        by = Counter(r["from"] for r in those)
        print(f"  {len(those):5}  {what}   ({', '.join(f'{k} {v}' for k, v in by.most_common())})")
    print(f"  {sum('zpkt daw' in w for w in ways):5}  with edits by zpkt daw")
    print(f"  {sum('live' in w for w in ways):5}  with edits in Live")
    own = [r for r in rows if r["sound"]]
    print(
        f"  {len({locked.key(r['song']) for r in own if r['song']}):5}  songs, for {sum(bool(r['song']) for r in own)} of the {len(own)} asks for a sound. By:"
    )
    print("\n".join(f"  {v:8}  {k or 'nobody knows'}" for k, v in Counter(r["song_from"] for r in own).most_common()))
    print(
        f"         ({len(known)} times in the machine's files say which song it was: "
        + ", ".join(f"{k} {v}" for k, v in Counter(how for _t, _song, how in known).most_common())
        + ")"
    )
    print("  " + ", ".join(f"{v} {k or 'no edit'}" for k, v in Counter(r["kept"] for r in rows).most_common()))
    print("  " + ", ".join(f"{k}: {v}" for k, v in sorted(Counter((r["t"] or "?")[:7] for r in rows).items())))
    if args.missed:
        print("asks with no edit found, by what ran after them:")
        print("\n".join(f"  {v:4}  {k}" for k, v in missed.most_common(40)))
    ours = ", ".join(f"{v} {k}" for k, v in renders().items())
    print(f"renders with edits that zpkt daw wrote down: {ours or 0}")
    if not args.dry_run:
        out = args.out or config.rig().data_dir / "daw/transcripts.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        os.replace(tmp, out)
        print(f"written: {out} ({out.stat().st_size / 1e6:.1f} MB, readable by you alone)")
    print(f"{time.perf_counter() - began:.0f} s")


if __name__ == "__main__":
    main()
