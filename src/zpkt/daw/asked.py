"""What the person typed before an agent ran a `zpkt daw` command, read from the agent's own transcript on this machine.

Nobody has to pass the message along. An agent's program writes down what is said to it, before it runs a command:

    zpkt's own app     <ask_dir>/sessions/<id>.jsonl          the session is in ZPKT_APP_SESSION, or the app names it
    zpkt daw chat      <data_dir>/daw/chat/<id>.jsonl         the session is in ZPKT_CHAT_SESSION
    Claude Code        ~/.claude/projects/*/<id>.jsonl        the session is in CLAUDE_CODE_SESSION_ID
    Gemini CLI         ~/.gemini/tmp/*/chats/session-*.jsonl  it names none: found by a prompt of the command, in it

`now` answers the newest message that was typed by the time of the command, and its id. Every command that came from
one message gets the same id, so they belong together. **It never guesses:** without a transcript, or with one that does
not say who typed, it answers None. A message that a program sent is marked as one, and its words are left out.

Keys, tokens, addresses and what programs put around a message are taken out (`clean`, `typed`).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any

from zpkt.ableton_live import config

MOST = 2000  # letters of a message that are kept
FAR = 64 << 20  # bytes that are read from a transcript's end, at most
RECENT_S = 2 * 86400.0  # a Gemini chat that is older was not the one
Row = dict[str, Any]


# ---- a person's words ------------------------------------------------------------------------------------------------

BLOCK = re.compile(r"<([a-zA-Z][\w-]*)(?:\s[^<>]*)?>.*?</\1>", re.S)  # what a program wrapped into a message
NOT_TYPED = re.compile(
    r"\s*(?:Caveat:|\[Request interrupted|This session is being continued|Base directory for this skill|API Error"
    r"|\[SYSTEM NOTIFICATION|\[Image|/[a-z][\w:-]*\s*$|<)"
)
SECRETS = re.compile(
    r"""-----BEGIN[ ][^-]+-----.*?(?:-----END[ ][^-]+-----|\Z)        # a private key
    | \b(?:sk|pk|rk|xox[a-z]|gh[pousr]|github_pat|glpat|hf|npm|AIza|AKIA|ya29)[-_.]?[A-Za-z0-9_\-.]{12,}
    | \beyJ[\w-]+\.[\w-]+(?:\.[\w-]+)?                              # a signed token
    | \b[\w.+-]+@[\w-]+\.[\w.]+                                     # a mail address
    | https?://\S+[?\#]\S+                                          # a link with something in it
    | \b(?=\w*\d)(?=\w*[A-Za-z])[A-Za-z0-9_]{28,}\b                 # long letters and digits: some key
    | \+?\d[\d\s().-]{8,}\d                                         # a phone or card number
    """,
    re.S | re.X,
)
NAMED = re.compile(r"\b(pass(?:word|code|phrase)|secret|token|api[ _-]?key|bearer)\b(\s*(?:is|=|:)?\s*)\S+", re.I)


def clean(text: str) -> str:
    return NAMED.sub(r"\1\2[removed]", SECRETS.sub("[removed]", text))


def typed(content: Any) -> str:
    """What a person typed of a message, without what programs put around it."""
    if isinstance(content, list):
        if any(isinstance(b, dict) and ("functionResponse" in b or b.get("type") == "tool_result") for b in content):
            return ""
        content = "\n".join(str(b.get("text") or "") if isinstance(b, dict) else str(b) for b in content)
    text = str(content or "")
    if "<USER_REQUEST>" in text:  # Antigravity's wrapping
        text = text.split("<USER_REQUEST>", 1)[1].split("</USER_REQUEST>", 1)[0]
    text = BLOCK.sub(" ", text[:100_000]).strip()
    return "" if NOT_TYPED.match(text) else text


THING = re.compile(
    r"\b(?:kicks?|(?:hi-?)?hats?|claps?|snares?|rides?|crash(?:es)?|cymbals?|perc\w*|toms?|rumble|bass(?:line)?|sub|leads?"
    r"|pads?|synths?|arps?|acid|vocals?|vox|voice|chops?|risers?|stabs?|drums?|melody|chords?|mix|master|reverb|delay"
    r"|echo|eq|compress\w*|saturat\w*|distort\w*|sidechain\w*|volume|faders?|db|hz|khz|groove|swing|filter|cutoff"
    r"|transients?|low end|high end|highs|mids|lows|breakdown|intro|outro|stereo|bars?|drop)\b", re.I,
)  # fmt: skip
CHANGE = re.compile(
    r"\b(?:lower|raise|drop|cut|boost|loud(?:er)?|quiet(?:er)?|soft(?:er)?|mute|unmute|solo|add|remove|take|bring|push"
    r"|pull|pan|send|high-?pass|low-?pass|fade|automate|copy|move|repeat|duplicate|shorten|tighten|warmer|bright(?:er)?"
    r"|dark(?:er)?|punch(?:y|ier)|clean(?:er)?|wet(?:ter)?|dr(?:y|ier)|harsh|muddy|thin|more|less|too|turn|swap|replace"
    r"|change|make|give|put|start|stop|extend|widen|wider|narrow(?:er)?|louder|heavier|tame|duck)\b", re.I,
)  # fmt: skip
CODE = re.compile(
    r"\b(?:prs?|pull requests?|commits?|branch(?:es)?|merge\w*|refactor\w*|tests?|ci|lint\w*|repo\w*|functions?|modules?"
    r"|readme|docs?|apis?|bugs?|endpoints?|css|html|buttons?|pages?|servers?|scripts?|install\w*|codebase|deploy\w*"
    r"|python|json|ui|ux|screens?|agents?|claude|gemini|sessions?|plugins? host\w*|training|datasets?|models?)\b"
    r"|\.(?:py|js|ts|md|toml|json)\b|```", re.I,
)  # fmt: skip


def asks_for_sound(text: str) -> bool:
    """A rule of thumb: a part of a song and a change are named, and nothing of the work on code is."""
    if not (THING.search(text) and CHANGE.search(text)) or len(text) > 1200:
        return False
    return not CODE.search(text) or bool(re.search(r"\d\s*(?:db|hz|khz|bpm)\b", text, re.I) and len(text) < 300)


def about_music(text: str) -> bool:
    """A looser rule: a part of a song is named, and nothing of the work on code is. "Does the kick need a layer?" """
    return bool(len(text) <= 1200 and not CODE.search(text) and (THING.search(text) or MUSIC.search(text)))


MUSIC = re.compile(
    r"\b(?:songs?|tracks?|tunes?|versions?|bounces?|renders?|sounds?|beats?|build(?:up)?|play it|hear)\b", re.I
)


def when(value: Any) -> float:
    if isinstance(value, int | float):
        return float(value) / 1000 if value > 1e11 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


# ---- the messages of a transcript ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Message:
    """One message to an agent. `by`: "person", or "program" (its words are not kept)."""

    text: str
    t: float
    ident: str
    by: str = "person"


def of_claude(row: Row) -> Message | None:
    """The message in a line of a Claude Code transcript. None: it has none, or a subagent got it."""
    message = row.get("message") or {}
    if row.get("type") == "attachment" and (more := row.get("attachment") or {}).get("type") == "queued_command":
        message = {"content": more.get("prompt")}  # typed while the agent was at work
    elif row.get("type") != "user":
        return None
    text = typed(message.get("content"))
    if not text or row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
        return None
    door, origin = str(row.get("entrypoint") or ""), row.get("origin")
    origin = str(origin.get("kind")) if isinstance(origin, dict) else str(origin or "")
    program = door.startswith("sdk") or (origin and origin not in ("human", "user"))
    return Message(text, when(row.get("timestamp")), str(row.get("uuid") or ""), "program" if program else "person")


def of_gemini(row: Row) -> Message | None:
    text = typed(row.get("content")) if row.get("type") == "user" else ""
    return Message(text, when(row.get("timestamp")), str(row.get("id") or "")) if text else None


def of_app(row: Row) -> Message | None:
    text = typed(row.get("text")) if row.get("type") == "prompt" else ""
    by = "program" if row.get("auto") else "person"
    return Message(text, when(row.get("t")), str(row.get("seq") or ""), by) if text else None


READS: dict[str, Callable[[Row], Message | None]] = {
    "claude code": of_claude, "gemini cli": of_gemini, "app": of_app, "zpkt daw chat": of_app,
}  # fmt: skip


def _backwards(file: Path) -> Iterator[bytes]:
    """The lines of a file, the last one first, with no more of it read than is asked for."""
    with file.open("rb") as f:
        at = f.seek(0, os.SEEK_END)
        end, rest = max(0, at - FAR), b""
        while at > end:
            size = min(1 << 20, at - end)
            at -= size
            f.seek(at)
            first, *lines = (f.read(size) + rest).split(b"\n")
            yield from reversed(lines)
            rest = first
        if not at:
            yield rest


def _messages(source: str, file: Path) -> Iterator[Message]:
    """The messages of a transcript, the newest first."""
    seen = set[str]()
    for line in _backwards(file):
        if source == "claude code":  # most of it is what tools answered: not worth reading as JSON
            if b'"user"' not in line and b"queued_command" not in line:
                continue
        elif b'"user"' not in line and b'"prompt"' not in line:
            continue
        with contextlib.suppress(ValueError, AttributeError):
            message = READS[source](json.loads(line))
            if message and (message.ident not in seen or not message.ident):
                seen.add(message.ident)  # Gemini writes a turn again as it grows
                yield message


# ---- which transcript ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Place:
    source: str
    session: str
    file: Path
    how: str  # how we know that it is this one


def place(
    prompts: Sequence[str] = (), app_session: str = "", home: Path | None = None, env: Mapping[str, str] | None = None
) -> Place | None:
    """The transcript of the agent that runs this command, in the environment `env` (None: this process's own)."""
    home, plain = home or Path.home(), re.compile(r"[\w-]{8,80}")
    env = os.environ if env is None else env
    if session := app_session or env.get("ZPKT_APP_SESSION", ""):
        file = config.rig().ask_dir / "sessions" / f"{session}.jsonl"
        good = plain.fullmatch(session) and file.is_file()
        return Place("app", session, file, "the app's own session") if good else None
    if session := env.get("ZPKT_CHAT_SESSION", ""):  # zpkt.daw.chat
        file = config.rig().data_dir / "daw/chat" / f"{session}.jsonl"
        good = plain.fullmatch(session) and file.is_file()
        return Place("zpkt daw chat", session, file, "the conversation that made the edit") if good else None
    if session := env.get("CLAUDE_CODE_SESSION_ID", ""):
        found = sorted((home / ".claude/projects").glob(f"*/{session}.jsonl")) if plain.fullmatch(session) else []
        return Place("claude code", session, found[0], "the session that ran the command") if len(found) == 1 else None
    if env.get("GEMINI_CLI"):
        return gemini(prompts, home)
    return None


def gemini(prompts: Sequence[str], home: Path, around: float | None = None) -> Place | None:
    """The one Gemini chat that has a command with these prompts in it. Two of them, or none: nobody knows."""
    around, marks = around or time.time(), [json.dumps(p, ensure_ascii=False)[1:-1].encode() for p in prompts if p]
    found = []
    for file in (home / ".gemini/tmp").glob("*/chats/*.jsonl"):
        with contextlib.suppress(OSError):
            if marks and file.stat().st_mtime > around - RECENT_S:
                hit = any(b"zpkt" in line and all(mark in line for mark in marks) for line in _backwards(file))
                found += [file] if hit else []
    return (
        Place("gemini cli", found[0].stem, found[0], "a command with these prompts is in it")
        if len(found) == 1
        else None
    )


def now(where: Place, before: float = 0.0, earlier: int = 3) -> Row | None:
    """The newest message in that transcript, or the newest that was there at a time, as the log keeps it. `earlier`: so
    many of the messages before it go with it, because "yes, do that" says nothing alone."""
    with contextlib.suppress(OSError):
        those = (m for m in _messages(where.source, where.file) if not before or m.t <= before)
        some = list(islice(those, earlier + 1))
        if some:
            return kept(where, some[0], some[:0:-1])
    return None


def _ident(where: Place, message: Message) -> str:
    """The id that everything which came from a message shares."""
    return f"{where.source}/{where.session}/{message.ident or round(message.t * 1000)}"


def short(message: Message) -> str:
    return clean(message.text[:600])[:300]


def kept(where: Place, message: Message, earlier: Sequence[Message] = ()) -> Row:
    """A message as the log keeps it. `earlier`: the ones before it, the oldest first."""
    return {
        "id": _ident(where, message), "by": message.by, "said_at": message.t,
        "words": clean(message.text[: 2 * MOST])[:MOST] if message.by == "person" else "",
        "earlier": [short(m) for m in earlier if m.by == "person"],
        "source": where.source, "session": where.session, "how": where.how,
    }  # fmt: skip


def since(where: Place, ident: str) -> list[Message]:
    """What the person typed after the message with this id, the oldest first. []: that message is not found either."""
    out = list[Message]()
    with contextlib.suppress(OSError):
        for message in _messages(where.source, where.file):
            if _ident(where, message) == ident:
                return [m for m in reversed(out) if m.by == "person"]
            out.append(message)
    return []


def again(source: str, session: str, home: Path | None = None) -> Place | None:
    """The transcript of a message that was written down earlier."""
    home = home or Path.home()
    where = {"app": (config.rig().ask_dir / "sessions", f"{session}.jsonl"),
             "zpkt daw chat": (config.rig().data_dir / "daw/chat", f"{session}.jsonl"),
             "claude code": (home / ".claude/projects", f"*/{session}.jsonl"),
             "gemini cli": (home / ".gemini/tmp", f"*/chats/{session}.jsonl")}  # fmt: skip
    if source not in where or not re.fullmatch(r"[\w.-]{4,120}", session):
        return None
    found = list(where[source][0].glob(where[source][1]))
    return Place(source, session, found[0], "the message's own session") if len(found) == 1 else None
