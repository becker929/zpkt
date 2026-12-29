"""Shadow mode: beside each edit an agent makes, the small edit model says what it would have done.

    zpkt daw set SONG "Hats.volume=-9dB" --prompt "drop the hats 3 dB"

The agent's edit is made as always. The model (zpkt.daw.say) reads each prompt at the same time, on the project as it
was before the edit. Its edits are printed after the daw's own output, as options. **They are never applied by
themselves.**

- **What needs a prompt:** `zpkt daw set` with an edit, `zpkt daw render` with a variant, and an agent's `daw_edit` and
  `daw_render` in the app. A command that only looks, or renders the song as it is, needs none.
- **Nothing waits for the model** but the options themselves: they get `WAIT_S` once the daw is done. A model that is
  not there, or is late, gives no options. The edit is made all the same, and the prompt is written down.
- **What is written down:** `<data_dir>/daw/shadow.jsonl`, a line for each call, on this machine only. It has the
  prompts, the project as it was (its set's hash, its edits and its mix), which model answered, in which form
  (`say.form`; without one the answer is nobody's) and what it said, the
  options, and what the agent really did. So the model can later be judged on what was really asked. In what the model
  `read`, the tempo, levels and pans are stand-ins (`say.spec`): the real ones are in `mix`.
- **What it was for:** the person's message that led to the call is found in the agent's own transcript (zpkt.daw.asked).
  All that came from one message goes into the log of plans together (zpkt.daw.planlog), with what became of it.

It is off unless `edit_model_shadow = true` is in `rig.toml`, because no model comes with zpkt.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shlex
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from zpkt.ableton_live import config
from zpkt.daw import asked, edits, planlog, runs, workers
from zpkt.daw.model import Project, ProjectError

WAIT_S = 4.0  # how long the options may still take once the daw is done
FIND_S = 1.0  # and finding the message in the agent's transcript
GIVE_UP_S = 20.0  # a model that is slower than this is not waited for by anybody
HOW = 'what the edit should do, in plain words, one for each thing ("lower the hats by 3 dB in bars 17 to 24")'
Row = dict[str, Any]


def on() -> bool:
    return config.rig().edit_model_shadow


class Beside:
    """The model at work on the prompts of one call, in a thread of its own, while the daw does what it was told."""

    def __init__(
        self,
        by: str,
        command: str,
        prompts: Sequence[str],
        did: Sequence[Sequence[str]],
        project: Callable[[], Project],
        session: str = "",
    ) -> None:
        """`session`: the app's own, where an agent of the app made the call."""
        self.row: Row = {
            "t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "by": by, "command": command, "prompts": list(prompts),
            "did": [list(lines) for lines in did],
        }  # fmt: skip
        self._options: list[Row] = [{"prompt": p, "failed": "the model was not done in time"} for p in prompts]
        self._before: Project | None = None
        self._env = workers.asker  # of who sent the command, where it runs in the process that keeps the plug-ins
        self._said: Row | None = None
        self._finds = threading.Thread(target=self._find, args=(session,), name="daw-asked", daemon=True)
        self._finds.start()
        self._thread = threading.Thread(target=self._work, args=(project,), name="daw-shadow", daemon=True)
        self._thread.start()

    def _find(self, session: str) -> None:
        """The message that this call came from, and what was typed since about the calls before it."""
        with contextlib.suppress(Exception):  # then nobody knows, and the log says so
            where = asked.place(self.row["prompts"], session, env=self._env)
            self._said = asked.now(where) if where else None
            if self._said:
                planlog.look_up(self._said["session"])

    def _work(self, find: Callable[[], Project]) -> None:
        from zpkt.daw import say

        try:
            project = self._before = find()
            source = project.data.get("source", {})
            self.row |= {
                "project": project.data["name"], "folder": str(project.dir), "set": source.get("sha"),
                "edits_before": list(project.data.get("edits", [])), "mix": say.mix_of(project),
            }  # fmt: skip
            theirs = [t for lines in self.row["did"] if (t := _tracks(project, lines)) is not None]
        except Exception as exc:  # the daw says it too, and better
            self._options = [{"prompt": row["prompt"], "failed": f"{exc}"} for row in self._options]
            return
        rig = config.rig()
        self.row["model"] = name = say.whose(rig)
        try:
            first = say.form(rig, say.the_rigs(rig, timeout=GIVE_UP_S), name)
        except Exception as exc:
            self._options = [{"prompt": row["prompt"], "failed": f"{exc}"} for row in self._options]
            return
        self.row["form"] = "song spec" if first else "zpkt daw"
        for k, row in enumerate(self._options):
            self._options[k] = _option(project, row["prompt"], theirs, first)

    def done(self, worked: bool, kept: bool) -> list[Row]:
        """The daw is done. Answers the options, a row for each prompt, and writes the call down."""
        self._thread.join(WAIT_S)
        options = list(self._options)
        self.row |= {"worked": worked, "kept": kept and worked, "options": options}
        self._finds.join(FIND_S)
        if self._said:
            self.row["message"] = self._said["id"]
        with contextlib.suppress(OSError):  # an edit is not lost because its note is
            _write({**self.row})
        _log(self.row, self._said, self._before)
        return [{k: v for k, v in row.items() if k not in ("read", "answer")} for row in options]


def _log(row: Row, said: Row | None, before: Project | None) -> None:
    """The call in the log of plans. An edit is not lost because this one fails either, but it says so."""
    try:
        after = Project.load(before.dir).data.get("edits", []) if before and row["kept"] else []
        planlog.called(row, said, before, after)
    except Exception as exc:
        print(f"the log of plans could not take this call: {exc}", file=sys.stderr)


def _option(project: Project, prompt: str, theirs: list[Any], first: str) -> Row:
    """What the model makes of one prompt: `lines` (an edit), `said` (why there is none) or `failed` (no model)."""
    from zpkt.daw import say

    rig, began, heard = config.rig(), time.perf_counter(), Row()

    def model(text: str, form: dict[str, Any]) -> str:
        heard["read"] = text
        heard["answer"] = say.the_rigs(rig, timeout=GIVE_UP_S)(text, form)
        return str(heard["answer"])

    try:
        lines = say.understood(project, prompt, model, first)
        mine = say.heard_as(project, lines)
        out: Row = {"lines": lines, "same_as_yours": any(say.alike(mine, other) for other in theirs)}
    except (say.Unclear, say.CannotYet) as no:
        out = {"said": str(no)}
    except Exception as exc:
        out = {"failed": str(exc)}
    return {"prompt": prompt, **out, "seconds": round(time.perf_counter() - began, 2), **heard}


def _tracks(project: Project, lines: Sequence[str]) -> list[Any] | None:
    from zpkt.daw import say

    try:
        return list(say.heard_as(project, list(lines)))
    except (ProjectError, KeyError, ValueError):
        return None  # a line that is wrong, or names a stand-in: nothing to hold the options against


def _write(row: Row) -> None:
    file = runs.home() / "shadow.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:  # the user's alone
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def cleaned(prompts: Sequence[str]) -> list[str]:
    return [" ".join(p.split()) for p in prompts if p.strip()]


# ---- the command line ------------------------------------------------------------------------------------------------


def said(options: Sequence[Row], project: str) -> str:
    """The options as an agent reads them under the daw's own output."""
    failed = {row.get("failed") for row in options}
    if None not in failed:
        return f"the edit model gave no options: {'; '.join(sorted(map(str, failed)))}. The prompt is written down."
    out = ["the edit model's options (not applied):"]
    for n, row in enumerate(options, 1):
        out.append(f'  {n}. "{row["prompt"]}"')
        if "lines" not in row:
            out.append(f"     none: {row.get('said') or row.get('failed')}")
            continue
        out += [f"     {line}" for line in row["lines"]]
        if row["same_as_yours"]:
            out.append("     the same as yours")
        else:
            hear = ["zpkt", "daw", "render", project, "--variant", "; ".join(row["lines"]), "--prompt", row["prompt"]]
            out.append(f"     to hear it: {shlex.join(hear)}")
    return "\n".join(out)


def edits_of(args: argparse.Namespace) -> list[list[str]]:
    """The edits a command line makes or tries, a list for each variant. None: there is nothing to ask the model."""
    if args.command == "set":
        asks = [line for line in args.edit if (hit := edits.ARRANGE.match(line)) and hit["verb"] == "clips"]
        lines = [line for line in args.edit if line not in asks]  # "Hats: clips" only lists them
        return [lines] if lines else []
    if args.command == "render":
        try:
            return [lines for _label, lines in edits.variants(args.vary, args.variant) if lines]
        except ProjectError:
            return [[*args.variant, *args.vary]]  # a line that is wrong: the render says so
    return []


@contextlib.contextmanager
def _dropped(args: argparse.Namespace) -> Iterator[None]:
    """Around `set --clear`: it needs no prompt, but it says what became of the edits before it."""
    before = None
    with contextlib.suppress(Exception):
        before = runs.find(args.project)
    code: Any = 0
    try:
        yield
    except SystemExit as end:
        code = end.code
        raise
    except BaseException:
        code = 1
        raise
    finally:
        if not code and before is not None and before.data.get("edits"):
            _log_dropped(before)


def _log_dropped(before: Project) -> None:
    row = {"by": "cli", "command": "set --clear", "prompts": [], "did": [], "worked": True, "kept": True,
           "project": before.data["name"], "folder": str(before.dir), "edits_before": list(before.data["edits"])}  # fmt: skip
    said = None
    with contextlib.suppress(Exception):
        where = asked.place()
        said = asked.now(where) if where else None
    _log(row, said, before)


@contextlib.contextmanager
def beside(args: argparse.Namespace, argv: Sequence[str]) -> Iterator[None]:
    """Around a `zpkt daw` command: refuse an edit that has no prompt, and print the model's options after it."""
    prompts, did = cleaned(getattr(args, "prompt", None) or []), edits_of(args)
    kept = workers.hired is not None and workers.asker is None  # `keep`, for a Python that asks the model itself
    if kept or not on():
        yield
        return
    if not (prompts or did):
        with _dropped(args) if getattr(args, "clear", False) else contextlib.nullcontext():
            yield
        return
    if not prompts:
        example = shlex.join(["zpkt", "daw", *argv, "--prompt", "lower the hats by 3 dB"])
        sys.exit(f"shadow mode: this edit needs --prompt, {HOW}. As in: {example}")
    key, before = args.project, None
    if args.command == "set":  # read before it is edited
        with contextlib.suppress(Exception):
            before = runs.find(key)
    asked = Beside("cli", args.command, prompts, did, lambda: before or runs.find(key))
    as_json, held, code = bool(getattr(args, "as_json", False)), io.StringIO(), None
    try:
        with contextlib.redirect_stdout(held) if as_json else contextlib.nullcontext():
            yield
    except SystemExit as exc:
        code = exc.code
        raise
    except BaseException:
        code = 1
        raise
    finally:

        def last() -> str:
            options = asked.done(worked=not code, kept=args.command == "set")
            answer = None
            if as_json:
                with contextlib.suppress(ValueError):
                    answer = json.loads(held.getvalue())
            if isinstance(answer, dict):
                return json.dumps({**answer, "edit_model": options}, indent=1) + "\n"
            return held.getvalue() + said(options, key) + "\n"

        if workers.asker is not None:
            workers.last_word = last  # the model is waited for apart: the plug-ins go on at once
        else:
            print(last(), end="", flush=True)
