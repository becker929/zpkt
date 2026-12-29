"""When there is no internet: `zpkt daw chat` with a small model on this machine (zpkt.daw.chat).

**It is off until `daw_chat_offline` in `rig.toml` names a model's file.** Then it is asked only when openrouter.ai can't be
reached. A host that is busy, a key that isn't taken or an account without money is no such case, and is said as it is.

**It takes only simple messages.** The model can't tell which those are, so `why_not` looks at the words. It says no to
whatever compares tracks, takes something back, moves a knob, or leaves an amount or a place open. The answer is held against the message by
the checks of zpkt.daw.say_several. If they refuse any edit, none is made: half a message is worse than none here.

What is known of it (December 29, 2026, made-up messages): of 253 the word check let 66 through, and of those 54 were right, 9 to 11
not complete and 1 to 3 wrong. It was written on 38 of the 66, so only the other 28 test it: 20 right, 7 not complete, 1 wrong.

**The model is open only while it is needed** (`Server`): it starts with the first message that it may take, on a port of its
own, and ends after `IDLE_S`, or when OpenRouter answers again.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from zpkt.daw import chat_checks, memory, say, say_several
from zpkt.daw.model import ProjectError
from zpkt.daw.say_several import Message, Song

MOST = 4  # tracks that a message may name
IDLE_S = 600.0
READY_S = 60.0  # it reads its file from the disk
ANSWER_S = 5.0  # 9 of 10 answers took 1 to 1.5 s
UNUSED = 3 * 1024**3  # bytes that have to be free before it starts: open plug-ins hold several GB

COMPARE = re.compile(
    r"\b(?:every(?:thing|where)?|all|any|each|whatever|wherever|what|which|only|except|but not|other|others|swap|same|as|than|"
    r"half ?way|between|loud(?:er|est)|quiet(?:est)|panned|rest|both|time|further|opposite|instead|right after|leave|alone)\b", re.I,
)  # fmt: skip
ALL_OF_IT = re.compile(r"\b(?:all|every) (?:the )?(?:way|song)\b", re.I)
TURN = re.compile(r"\b(?:no|wait|hold on|actually|i mean|sorry|scrap that)\b[ ,.]", re.I)
MORE = re.compile(r"\b(?:more|less|a bit|a little|a touch|some|too much|louder|quieter|softer)\b", re.I)
KNOB_OR_FADE = re.compile(
    r"\b(?:fade[sd]?|fading|swell|sweep|cutoff|resonance|drive|feedback|depth|rate|width|filter|chorus amount|dips?)\b",
    re.I,
)
MOVE = re.compile(r"\b(?:copy|repeat|move|shift|shove|paste)\b", re.I)
OFF = re.compile(r"\b(?:mute[sd]?|unmute|out|off|lose|kill|drop|gone|solo|silent|no)\b", re.I)
SPLIT = re.compile(r"[.;!?]\s+|,\s+(?:and\s+|then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+")
NUMBER = re.compile(
    r"\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|half)\b", re.I
)


def why_not(song: Song, text: str) -> str:
    """Why the small model may not take this message, or "". It goes by words and names alone."""
    message = Message(song, text)
    if "?" in text:
        return "this is a question"
    bare = message.text  # words inside a track's name don't count
    for a, b, _found in message.hits:
        bare = bare[:a] + "#" * (b - a) + bare[b:]
    if not song.sections and chat_checks.SECTION.search(bare):
        return "this names a part of the song, and not its bars"
    for why, words in (
        ("this compares or gathers tracks", COMPARE), ("this takes something back", TURN),
        ("this is about a knob or a fade", KNOB_OR_FADE), ("this copies or moves something", MOVE),
    ):  # fmt: skip
        if words.search(ALL_OF_IT.sub("", bare) if words is COMPARE else bare):
            return why
    if not message.hits:
        return "this names no track"
    if any(len(found) != 1 for _a, _b, found in message.hits):
        return "this has a name that fits several tracks"
    if len(message.hits) > MOST:
        return "this names many tracks"
    parts = [part for part in SPLIT.split(message.text) if part.strip()]
    open_ = any(MORE.search(part) and not NUMBER.search(part) for part in parts)
    if open_ or not (NUMBER.search(text) or OFF.search(text)):
        return "this doesn't say by how much"
    return ""


class Server:
    """`llama-server` with the model, started when it is needed."""

    def __init__(self, model: Path, runner: str = "") -> None:
        """`runner`: the rig's program of llama.cpp. Its server stands beside it."""
        self.model, self._runner = model, runner
        self._ran: subprocess.Popen[bytes] | None = None
        self._url, self._lock = "", threading.Lock()
        self._end: threading.Timer | None = None

    @property
    def open(self) -> bool:
        return self._ran is not None and self._ran.poll() is None

    def url(self) -> str:
        """Where it answers. It is started first if it has to be."""
        with self._lock:
            if not self.open:
                self._start()
            if self._end is not None:
                self._end.cancel()
            self._end = threading.Timer(IDLE_S, self.close)
            self._end.daemon = True
            self._end.start()
            return self._url

    def _start(self) -> None:
        beside = shutil.which(self._runner) if self._runner else None
        program = shutil.which("llama-server") or (beside and shutil.which(str(Path(beside).with_name("llama-server"))))
        if not program:
            raise ProjectError("llama-server is not there: it comes with llama.cpp")
        if not self.model.is_file():
            raise ProjectError(f"no model at {self.model}: daw_chat_offline in rig.toml names it")
        if (free := memory.unused()) < UNUSED:
            raise ProjectError(f"only {free / 1024**3:.1f} GB of memory are free, and the small model waits for 3")
        with socket.socket() as one:
            one.bind(("127.0.0.1", 0))
            port = one.getsockname()[1]
        self._url = f"http://127.0.0.1:{port}"
        self._ran = subprocess.Popen(
            [program, "-m", str(self.model), "--host", "127.0.0.1", "--port", str(port), "-c", "8192", "-np", "1", "--jinja"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        atexit.register(self._stop)
        door, until = urllib.request.build_opener(urllib.request.ProxyHandler({})), time.monotonic() + READY_S
        while time.monotonic() < until:
            if not self.open:
                raise ProjectError(f"llama-server can't open {self.model.name}")
            with contextlib.suppress(OSError, ValueError), door.open(f"{self._url}/health", timeout=2) as answer:
                if json.loads(answer.read()).get("status") == "ok":
                    return
            time.sleep(0.05)
        self._stop()
        raise ProjectError(f"the small model was not ready after {READY_S:g} s")

    def close(self) -> None:
        with self._lock:
            if self._end is not None:
                self._end.cancel()
            self._stop()

    def _stop(self) -> None:
        atexit.unregister(self._stop)
        if self._ran is not None:
            self._ran.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._ran.wait(5)
            if self._ran.poll() is None:
                self._ran.kill()
                self._ran.wait()
        self._ran = None


def edits(project: Any, song: Song, text: str, server: Server) -> tuple[list[dict[str, Any]], list[str]]:
    """The edits of a simple message, and the parts that the model left open. Raises `ProjectError` when it isn't sure."""
    got = say_several.understood(project, text, say.served(server.url(), ANSWER_S), song)
    made = [one.edit for one in got.made]
    if got.refused or not made or chat_checks.doubts(song, text, [(edit, edit) for edit in made]):
        raise ProjectError("I'm not sure that I read this right")
    return made, got.open
