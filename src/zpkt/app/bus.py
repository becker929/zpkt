"""The command bus: every change to Live, whoever asks, goes through here.

Adapters (the web page, the MiniLab, an agent, the API) turn what they hear into a Command: a kind, who is asking
(you, minilab, agent, booth, demo, cli, sys) and arguments. The bus finds the handler in its dispatch table and runs
these checks first:

- who: it must be one of zpkt.ableton_live.changes.WHO.
- the agent rule: an agent may make pages and may read; a change to Live from an agent needs your word
  (`approval`), except by a command the table lets an agent ask for on its own (`Spec.agent_may`: `live.change`
  alone, zpkt.app.effects says why). Your word reaches the bus one way from an agent: its `propose_live` tool
  shows you the batch in the chat, and after your tap the Ask gate sends `live.propose` with it
  (zpkt.app.propose). An agent's changes always belong to a group, and the first change of a group makes an
  automatic version first, so one undo takes the whole group back.
- the wrong-set guard: every move is held to a set, and nothing is sent when Live has another open. The desk's moves
  are for the page's set. A job (zpkt.app.jobs) is for the set its caller names (`expect_set`), or else for the set
  the app last saw open. Only opening a set is let through.
- the lock: Live takes one job at a time. A command that cannot get it in time is refused with a reason.
- the gate, inside the lock, before every move that touches Live (`Gate`): no dialog open in Live, Live has a set
  with a name (an untitled set is never the page's), and, for anyone but you, Anthony is not working on music
  (the flag file `MUSIC_FLAG`). The wrong-set guard for the desk's moves runs here too, inside the lock, so nothing
  can open another set between the check and the move.

The bus holds no state about Live or the mix; the handlers and their services (zpkt.app.desk) do. It keeps a short log
of what was asked and what came of it. Handlers return a reply: (HTTP-style status, JSON object).
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, Literal

from zpkt.ableton_live.changes import WHO, Who
from zpkt.ableton_live.transport import LiveError
from zpkt.app.connections import LiveBusy

Reply = tuple[int, dict[str, Any]]
Effect = Literal[
    "read", "make", "move"
]  # what a command does: nothing to Live's mix, makes pages and files, moves Live
OK: Reply = (200, {"ok": True})

APPROVED_BY_USER = "user"
MUSIC_FLAG = "~/.config/zpkt/working-on-music"  # while this file exists, only you move Live
PEOPLE: frozenset[str] = frozenset({"you", "minilab"})  # who the music flag lets through: hands on the controls
KEEP_LOG = 200
LOG_ARGS = 20_000  # characters of a command's arguments kept in the lasting log
VERSIONED_KEEP = 500  # groups remembered as already checkpointed


log = logging.getLogger(__name__)


class BadRequest(ValueError):
    """A request the handler cannot use: the caller gets 400 and this message."""


class Refused(Exception):
    """A check said no. `code` is the HTTP-style status; the message says why and what to do."""

    def __init__(self, message: str, code: int = 403) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Command:
    """One thing asked of the app."""

    kind: str  # "mix.set", "history.undo", ...
    who: Who = "you"
    args: Mapping[str, Any] = field(default_factory=dict)
    approval: str | None = None  # "user": you said so
    group: str | None = None  # changes made together; an agent's changes always have one
    tell: Callable[[dict[str, Any]], object] | None = None  # an event for who asked, while the command still runs


@dataclass(frozen=True)
class Spec:
    """A command kind: its handler and what it does (which decides the checks)."""

    handler: Callable[[Command], Reply]
    effect: Effect = "read"
    touches_live: bool = False  # it calls Live, so it takes the lock
    guarded: bool = True  # a move is held by the wrong-set guard; only opening a set turns this off
    own_set: bool = False  # a job: held to the set its caller names (`expect_set`), or the one the app last saw open
    callers: tuple[str, ...] | None = None  # who may ask for it; None is anyone (the web is "you", the API is not)
    for_set: str | None = None  # a move for another set than the page's (the Song builds the mix set): that one
    agent_may: bool = False  # an agent may ask for this move on its own (zpkt.app.effects.AGENT_MAY: the decision)
    own_song_may: bool = False  # ... on a song of its own only (zpkt.app.effects.OWN_SONG_MAY; Bus.owns says which)
    checks_first: bool = False  # the handler checks the whole ask, then saves the version itself (Bus.version)


def approved(cmd: Command) -> bool:
    """True when the command carries your word. Nothing else approves: the API never takes that word from an agent
    (zpkt.app.adapters.api), so an agent that reaches the app from outside cannot move Live."""
    return cmd.approval == APPROVED_BY_USER


def check_who(cmd: Command) -> None:
    if cmd.who not in WHO:
        raise BadRequest(f"who is one of {', '.join(WHO)}, not {cmd.who!r}")


def check_caller(cmd: Command, spec: Spec) -> None:
    """Some commands are for the API's callers only: the web page may not run code in Live."""
    if spec.callers is not None and cmd.who not in spec.callers:
        raise Refused(f"{cmd.kind!r} is not open to {cmd.who!r}; it is for {', '.join(spec.callers)}")


def lab_set_named(cmd: Command) -> str | None:
    """The lab set a command is held to, when it names one (zpkt.app.effects.LAB_MAY): `name` for opening a set,
    `expect_set` for the other jobs. None when the kind is not a lab kind or the set named is not a lab set."""
    from zpkt.app.effects import LAB_MAY, LAB_PREFIX

    if cmd.kind not in LAB_MAY:
        return None
    named = cmd.args.get("name" if cmd.kind == "live.open_set" else EXPECT_SET)
    if not isinstance(named, str):
        return None
    named = named.removesuffix(".als")
    if not named.startswith(LAB_PREFIX) or "/" in named or len(named) <= len(LAB_PREFIX):
        return None
    return named


def check_agent(cmd: Command, spec: Spec, owns: Callable[[Command], bool] | None = None) -> None:
    """The agent rule: an agent's move needs your word, unless the command is one an agent may ask for itself, a
    lab job held to a lab set (`lab_set_named`; the wrong-set guard then checks Live has that set open), or one it
    may ask for on a song of its own and the command is on such a song (`owns`)."""
    if cmd.who == "agent" and spec.effect == "move" and spec.own_song_may and owns is not None and owns(cmd):
        return
    if cmd.who == "agent" and spec.effect == "move" and lab_set_named(cmd) is not None:
        return
    if cmd.who == "agent" and spec.effect == "move" and not spec.agent_may and not approved(cmd):
        raise Refused(
            f"An agent cannot change Live with {cmd.kind!r} on its own. To set values, or add, bypass or reorder "
            f"devices, use the app's change_live tool (the command live.change). To remove a device, make a track, "
            f"or change routing or clips with code, use the app's propose_live tool: the user sees the steps in "
            f"the chat and taps Do it, and only then does the app run them (live.propose). To let the user hear "
            f"an alternative, make a page with the change as a compare option (page.draft) and give them its link. "
            f"On a lab set (a name starting with 'lab_') the lab's jobs may run with 'expect_set' naming that set."
        )


EXPECT_SET = "expect_set"  # the argument in which a job's caller names the set the call is for


class SetGuard:
    """The wrong-set guard: Live must have open the set a move is for. A set that Live does not name (an unsaved
    one) passes.

    The desk's moves are for the page's set (`check`); that answer is kept for `ttl_s` seconds, since asking Live
    costs a call and a knob sends many. A job is for the set its caller names, or for `believed`, the set the app
    last saw open (`check_job`): the page's set at the start, then whatever set the app opened or a caller named
    and Live had."""

    def __init__(
        self,
        page_set: str,
        open_set: Callable[[], str],
        ttl_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        refuse_untitled: bool = False,
    ) -> None:
        """`refuse_untitled`: a set with no name (an untitled set, or Live did not say) is never the page's. On for
        the app's own Live; a fake Live in the tests has no file path."""
        self.page_set, self.open_set, self.ttl_s, self.clock = page_set, open_set, ttl_s, clock
        self.refuse_untitled = refuse_untitled
        self.believed = page_set
        self._seen: tuple[float, str] | None = None
        self._forgot = 0  # counts forget() calls, so an answer asked for before one is not kept after it
        self._lock = threading.Lock()

    def forget(self) -> None:
        with self._lock:
            self._seen = None
            self._forgot += 1

    def check(self, for_set: str | None = None) -> None:
        """Refuse when Live has another set open than the page's, or than `for_set` for a move that names its own."""
        want = for_set or self.page_set
        name = self._name()
        if not name and self.refuse_untitled:
            raise Refused(
                f"Live's open set has no name (an untitled set, or Live did not say); this page is for {want}. "
                "Open that set first.",
                409,
            )
        if name and name != want:
            raise Refused(f"Live has {name} open; this page is for {want}. Open that set first.", 409)

    def believe(self, name: str) -> None:
        """The app saw `name` open (it opened it, or a caller named it and Live had it)."""
        if name:
            with self._lock:
                self.believed = name

    def check_job(self, named: str | None) -> None:
        """Refuse a job when Live has another set open than the one its caller names, or, for a caller that names
        none, than the one the app last saw open. Live is asked afresh: a job may follow a change of set at once."""
        have = self.open_set()
        if not have:
            return
        if named is not None:
            if have != named.removesuffix(".als"):
                raise Refused(f"Live has {have} open; this call is for {named}. Open that set first.", 409)
            self.believe(have)
        elif have != self.believed:
            raise Refused(
                f"Live has {have} open, but the app last saw {self.believed} open, and this call names no set. "
                f"If {have} is the set you mean, say so (`zpkt ableton_live open {have}`, or 'expect_set' in the call's "
                f"args); otherwise open {self.believed} first.",
                409,
            )

    def _name(self) -> str:
        """The open set's name, from the kept answer or from Live. Live is asked with no lock of ours held: a job
        that holds Live (opening a set) calls `forget`, and would wait for that lock for ever."""
        with self._lock:
            seen, forgot = self._seen, self._forgot
        if seen is not None and self.clock() - seen[0] < self.ttl_s:
            return seen[1]
        name = self.open_set()
        with self._lock:
            if self._forgot == forgot:
                self._seen = (self.clock(), name)
        return name


BUSY_WITH = {
    "song.open": "opening a song",
    "project.open": "opening a project",
    "project.advance": "starting a project's next step",
    "song.new": "making a new song",
    "song.save": "saving the song",
    "song.save_as": "saving the song",
    "song.reload": "opening the song again",
    "render.bounce": "with a render",
    "live.render_loop": "with a render",
    "lane.words": "splitting a lane into words",
}


def busy_with(kind: str) -> str:
    """What a command holding Live is doing, for "Live is busy ...": a render was the only guess before."""
    return BUSY_WITH.get(kind, f"with {kind}")


def answers_prompt(cmd: Command) -> bool:
    """An open "without saving": it exists to answer Live's "Save changes?" prompt (Don't Save), so a dialog open is
    what it expects, not a reason to refuse it (zpkt.ableton_live.session.open_set). A person's song.open or project.open, or
    an agent's project.open (Anthony, 8 December 2026: the agent opens projects past the prompt)."""
    if not (isinstance(cmd.args, dict) and cmd.args.get("unsaved") == "discard"):
        return False
    return cmd.kind == "project.open" or (cmd.kind == "song.open" and cmd.who in PEOPLE)


class Gate:
    """The checks a supervisor would make before a move, made by the bus itself (the determinism ladder: what an
    agent or a person used to check by looking, the app checks every time).

    `dialogs()` counts the dialogs open in Live (raises when Live's windows cannot be read). A clear answer is kept
    for `ttl_s`, so a knob's stream of moves costs one look; a dialog, or a failure to look, is never kept.
    `music_flag` is the file that says Anthony is working on music."""

    def __init__(
        self,
        dialogs: Callable[[], int] | None = None,
        music_flag: str = MUSIC_FLAG,
        ttl_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        import os

        self.dialogs, self.ttl_s, self.clock = dialogs, ttl_s, clock
        self.music_flag = os.path.expanduser(music_flag)
        self._clear_at: float | None = None
        self._lock = threading.Lock()

    def check(self, cmd: Command) -> None:
        import os

        if cmd.who not in PEOPLE and os.path.exists(self.music_flag):
            raise Refused(
                "Anthony is working on music, so only he moves Live now (the flag "
                f"{self.music_flag} is set). Try again later.",
                423,
            )
        if self.dialogs is None or answers_prompt(cmd):
            return
        with self._lock:
            if self._clear_at is not None and self.clock() - self._clear_at < self.ttl_s:
                return
        try:
            n = self.dialogs()
        except Exception as exc:  # cannot look: a supervisor would not act blind either
            raise Refused(f"cannot see whether Live has a dialog open ({exc}); nothing was sent", 503) from exc
        if n:
            raise Refused(
                f"Live has {n} dialog(s) open, so nothing was sent. Answer it (`zpkt ableton_live dialogs`, "
                "`zpkt ableton_live rig reset`) or ask a person at the rig.",
                423,
            )
        with self._lock:
            self._clear_at = self.clock()

    def forget(self) -> None:
        with self._lock:
            self._clear_at = None


# A command's name before 28 December 2026 -> its name now (docs/words.md). A script, or a page that was open when the
# app was updated, may still ask by the old one: it is the same command, with the same checks.
RENAMED = {
    "surface.mixer": "page.mixer",
    "pager.restart": "minilab_link.restart",
    "panel.apply": "sound_test.apply",
    "page.apply": "sound_test.apply",
    "state.take": "checkpoint.take",
    "state.put": "checkpoint.put",
}


class Bus:
    """The dispatch table and the checks. One per app."""

    def __init__(
        self,
        guard: SetGuard | None = None,
        lock: Callable[[], AbstractContextManager[Any]] | None = None,
        version_before: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.time,
        gate: Gate | None = None,
        log_file: Any = None,
        owns: Callable[[Command], bool] | None = None,
        without_live: str | None = None,
    ) -> None:
        """`guard` is the wrong-set guard (None: no check); `lock()` gives the context that holds Live for a command;
        `version_before(group)` saves an automatic version before an agent's first change of a group; `gate` makes
        the checks before every move that touches Live (None: none); `without_live` is said to every command that
        touches Live, in an app that runs without it (None: it runs with Live)."""
        self.without_live = without_live
        self.table: dict[str, Spec] = {}
        self.guard, self._lock, self.version_before, self.clock = guard, lock, version_before, clock
        self._holder: str | None = None  # the command that holds Live now (busy_with)
        self.gate = gate
        self.owns = owns  # is this command on a song of the agent's own (zpkt.app.effects.OWN_SONG_MAY)
        self.log_file = log_file  # a Path: every answered command appended as one JSON line (who, kind, args, status)
        self.log: deque[dict[str, Any]] = deque(maxlen=KEEP_LOG)
        self._versioned: dict[str, None] = {}  # recent groups, oldest first
        self._mutex = threading.Lock()

    def register(self, kind: str, spec: Spec) -> None:
        if kind in self.table:
            raise ValueError(f"the command {kind!r} is already registered")
        self.table[kind] = spec

    def kinds(self, who: str | None = None) -> list[str]:
        """The command kinds, or those `who` may ask for."""
        return sorted(k for k, s in self.table.items() if who is None or s.callers is None or who in s.callers)

    def submit(self, cmd: Command) -> Reply:
        """Check the command, run its handler, log it. Never raises for a refused or failed command: it answers."""
        if cmd.kind in RENAMED:
            cmd = dataclasses.replace(cmd, kind=RENAMED[cmd.kind])
        reply = self._run(cmd)
        entry = {"at": self.clock(), "kind": cmd.kind, "who": cmd.who, "status": reply[0], "group": cmd.group}
        with self._mutex:
            self.log.append(entry)
        if self.log_file is not None:
            self._keep(entry, cmd, reply)
        return reply

    def _keep(self, entry: dict[str, Any], cmd: Command, reply: Reply) -> None:
        """Append the command to the lasting log: what was asked (arguments in full up to LOG_ARGS characters, so
        the code a `live.run` ran is kept), by whom, and what came of it. A failure to write never stops a command."""
        import hashlib
        import json
        from pathlib import Path

        try:
            args = json.dumps(cmd.args, sort_keys=True, default=str)
            line = dict(
                entry,
                args=args[:LOG_ARGS],
                args_sha256=hashlib.sha256(args.encode()).hexdigest(),
                error=str(reply[1].get("error", ""))[:300] or None,
            )
            path = Path(self.log_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._mutex, path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
        except Exception as exc:  # the log is for people afterwards; the command already happened
            log.warning("app: could not keep the command log (%s)", type(exc).__name__)

    def _run(self, cmd: Command) -> Reply:
        spec = self.table.get(cmd.kind)
        if spec is None:
            return 404, {"error": f"no command {cmd.kind!r}; the commands are {', '.join(self.kinds(cmd.who))}"}
        try:
            check_who(cmd)
            check_caller(cmd, spec)
            check_agent(cmd, spec, self.owns)
            if self.without_live and spec.touches_live:
                return 409, {"error": f"{cmd.kind} works in Live, and {self.without_live}", "without_live": True}
            with self._held(cmd, spec):
                if spec.effect == "move" and spec.touches_live and self.gate is not None:
                    self.gate.check(cmd)
                if spec.effect == "move" and spec.guarded and not spec.own_set and self.guard is not None:
                    self.guard.check(spec.for_set)
                self._check_job_set(cmd, spec)
                self._check_lab_set(cmd, spec)
                cmd = self._grouped(cmd, spec)
                return spec.handler(cmd)
        except BadRequest as exc:
            return 400, {"error": str(exc)}
        except Refused as exc:
            return exc.code, {"error": str(exc)}
        except LiveBusy as exc:
            holder = self._holder
            if holder is not None and holder != cmd.kind and "busy with another job" in str(exc):
                return 503, {"error": f"Live is busy {busy_with(holder)}. Try again in a moment.", "busy": holder}
            return 503, {"error": str(exc)}
        except (LiveError, OSError) as exc:
            return 503, {"error": str(exc)}
        except Exception as exc:  # a handler's own bug: the caller still gets an answer, and the log has the type
            where = traceback.extract_tb(exc.__traceback__)[-1]  # the place, never the message: it may hold arguments
            log.error(
                "app: command %r failed with %s at %s:%s", cmd.kind, type(exc).__name__, where.filename, where.lineno
            )
            return 500, {"error": f"{cmd.kind} failed inside the app ({type(exc).__name__}); see the app's log"}

    def _check_job_set(self, cmd: Command, spec: Spec) -> None:
        """The wrong-set guard for a job, asked while Live is held. A read that names no set looks at whatever is
        open; a move never does."""
        if self.guard is None or not (spec.own_set and spec.guarded):
            return
        named = cmd.args.get(EXPECT_SET)
        if named is not None and not isinstance(named, str):
            raise BadRequest(f"{EXPECT_SET!r} must be text: the name of the set this call is for")
        if named is not None or spec.effect == "move":
            self.guard.check_job(named)

    def _check_lab_set(self, cmd: Command, spec: Spec) -> None:
        """An agent's lab job runs only while Live has exactly that lab set open, asked inside the lock. Stricter than
        the job guard: a set Live does not name (an untitled one) is refused, and with no guard there is no lab."""
        if cmd.who != "agent" or spec.effect != "move" or cmd.kind == "live.open_set":
            return
        named = lab_set_named(cmd)
        if named is None or approved(cmd) or spec.agent_may:
            return
        if self.guard is None:
            raise Refused("a lab job needs the wrong-set guard, and this app has none", 403)
        have = self.guard.open_set()
        if have != named:
            raise Refused(f"Live has {have or 'a set with no name'} open; this lab call is for {named}.", 409)

    def _held(self, cmd: Command, spec: Spec) -> AbstractContextManager[Any]:
        if spec.touches_live and self._lock is not None:
            return self._holding(cmd.kind, self._lock())
        return contextlib.nullcontext()

    @contextlib.contextmanager
    def _holding(self, kind: str, lock: AbstractContextManager[Any]) -> Iterator[None]:
        """Hold Live for a command, and remember which, so a command that finds Live held is told what holds it."""
        with lock:
            self._holder = kind
            try:
                yield
            finally:
                self._holder = None

    def _grouped(self, cmd: Command, spec: Spec) -> Command:
        """An agent's change always has a group, and the group's first change saves a version first. A command that
        checks first gets a group whoever asks, and saves the version itself once its checks pass (`version`), so
        an ask that is refused leaves nothing behind."""
        if spec.checks_first and spec.effect == "move":
            return dataclasses.replace(cmd, group=cmd.group or f"{cmd.who}-{cmd.kind}-{int(self.clock() * 1000)}")
        if cmd.who != "agent" or spec.effect != "move":
            return cmd
        group = cmd.group or f"agent-{cmd.kind}-{int(self.clock())}"
        self.version(group)
        return dataclasses.replace(cmd, group=group)

    def version(self, group: str) -> None:
        """Save the automatic version before a group's first change; a group that has one is left alone."""
        with self._mutex:
            first = group not in self._versioned
        if first and self.version_before is not None:
            self.version_before(group)  # marked only after it worked: a failed checkpoint is tried again
        with self._mutex:
            self._versioned[group] = None
            while len(self._versioned) > VERSIONED_KEEP:
                del self._versioned[next(iter(self._versioned))]
