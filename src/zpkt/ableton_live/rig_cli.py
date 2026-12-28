"""`zpkt ableton_live rig check` and `zpkt ableton_live rig reset`: is Live ready to render, and put it back when it is not."""

from __future__ import annotations

import json
import sys
import time

import typer

from zpkt.ableton_live import rig
from zpkt.ableton_live.cli_options import agent_stop

app = typer.Typer(
    help="Check the Live rig (Live, its audio, macOS audio) and reset it when its state gets weird.",
    no_args_is_help=True,
)


@app.command()
def check(
    as_json: bool = typer.Option(False, "--json", help="Print the findings as JSON."),
    play: bool = typer.Option(True, help="Play for a second to see that Live's playhead moves."),
) -> None:
    """Report what is wrong with the rig, changing nothing. Exit 0 when it is ready to render."""
    h = rig.check(play=play)
    if as_json:
        print(json.dumps(h.as_dict()))
    elif h.problems:
        print("\n".join(f"- {p}" for p in h.problems))
        if h.needs == "you":
            print("a prompt on screen needs a person (or computer use) first; a reset would press keys into it")
        elif h.needs != "wait":
            print(f"`zpkt ableton_live rig reset` would do a {h.needs} reset.")
    else:
        print("ready: Live answers, plays and has an audio device")
    raise typer.Exit(0 if h.needs == "nothing" else 1)


@app.command()
def reset(
    set_path: str = typer.Option(
        None, "--set", help="The .als to open again (default: the set in front, else the last one)."
    ),
    level: str = typer.Option("auto", help="auto (the mildest step that works), soft, or restart."),
    discard: bool = typer.Option(False, help="Throw away unsaved changes instead of saving them (after a backup)."),
    as_json: bool = typer.Option(False, "--json", help="Print the report as JSON at the end."),
) -> None:
    """Put Live and macOS audio back into a working state. Exit 0 when the rig is ready again."""
    agent_stop()  # a reset stops, saves and may restart Live: the user's, not an agent's
    if level not in ("auto", "soft", "restart"):
        print("--level is auto, soft or restart", file=sys.stderr)
        raise typer.Exit(2)
    from pathlib import Path

    report = rig.reset(set_path=Path(set_path).expanduser() if set_path else None, level=level, keep=not discard)
    if as_json:
        print(json.dumps(report.__dict__))
    else:
        if report.needs_you:
            print("needs you:\n" + "\n".join(f"- {n}" for n in report.needs_you))
        problems = (report.health or {}).get("problems") or []
        print("ready" if report.ok else "still not ready:\n" + "\n".join(f"- {p}" for p in problems))
    raise typer.Exit(0 if report.ok else 1)


@app.command()
def output(
    name: str = typer.Argument(None, help="Start of the device's name as Live lists it (e.g. 'Yeti'); none: show it."),
) -> None:
    """Show Live's audio output device, or choose one (Live's Settings window, through Accessibility)."""
    from zpkt.ableton_live import ui

    if not name:
        print(ui.osa_file(rig.DEVICE_SCRIPT, "read", timeout=40))
        return
    agent_stop()  # choosing the output changes Live's settings
    since = rig.log_size()
    chosen = ui.osa_file(rig.DEVICE_SCRIPT, "set", name, timeout=40)
    if chosen in ("NONE", "NO_LIVE", "NO_SETTINGS", "NO_POPUP"):
        print(f"could not choose {name!r} ({chosen})", file=sys.stderr)
        raise typer.Exit(1)
    for _ in range(20):
        opened = rig.output_device(rig.log_since(since))
        if opened and opened != rig.NO_DEVICE:
            print(f"Live's output: {opened}")
            return
        time.sleep(0.5)
    print(f"chose {chosen}, but Live's log does not show it open", file=sys.stderr)
    raise typer.Exit(1)


@app.command()
def watch(
    answer_safe_dialogs: bool = typer.Option(
        False,
        "--answer-safe-dialogs",
        help="Answer a Live message box rig.answer_for calls plain (Return/Escape; never 'recover'). Default: off.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Print the status as JSON."),
    repair: bool = typer.Option(
        True, "--repair/--no-repair", help="Choose Live's audio output again when it has none (the default)."
    ),
) -> None:
    """One watchdog look (a LaunchAgent runs it every 120 s): rig check without playing, foreign prompts, Hammerspoon
    and osascript liveness, audio lines in Live's log. Writes ~/Library/Logs/zpkt/watch.json and pages new problems.
    Never restarts or kills anything. It repairs one fault by itself: Live with no audio output device (it chooses
    the last device that worked, as a soft `rig reset` does); it presses nothing else unless asked above. Exits 0: the status file is the answer."""
    import os

    os.environ.setdefault("ZPKT_UI_TIMEOUT", "15")  # the watchdog's GUI reads give up sooner than a step's
    from zpkt.ableton_live import rigwatch

    status = rigwatch.run_once(answer_safe=answer_safe_dialogs, repair=repair)
    if as_json:
        print(json.dumps(status))
    elif status.get("skipped"):
        print(f"skipped: {status['skipped']}")
    else:
        problems = status.get("problems") or []
        print("\n".join(f"- [{p['kind']}] {p['text']}" for p in problems) or "ok: nothing wrong")
        print(status.get("page_note", ""))
