"""The `zpkt` command: `zpkt ableton_live ...` drives Ableton Live, `zpkt audio ...` measures renders, `zpkt app`
starts the app.

`zpkt ableton_live ping` is short for `zpkt ableton_live ableton_live ping`: the commands that talk to the open set
are a group of their own, named `ableton_live` too, and nobody should have to say it twice.

Each half is imported only when asked for, so `zpkt ableton_live` runs where only zpkt[ableton_live] is installed.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Collection, Mapping

USAGE = """usage: zpkt COMMAND [ARGS]...

  ableton_live  drive Ableton Live
  audio   measure renders: profiles, the corpus and the calibrated meters
  app     the one interface: the mix desk and the /app/ shell, the only door to Live
  page    make or check a page of controls (an agent hands the running app a spec)
  build   build a song from a spec, as an agent, through the running app, and bounce it
  daw     a DAW of our own, without a window: projects, plug-ins, parallel renders, Live only where needed

`zpkt ableton_live --help` and `zpkt audio --help` list each one's commands."""


def live_args(args: list[str], commands: Collection[str], live_commands: Collection[str]) -> list[str]:
    """The arguments the Live commands get for `zpkt ableton_live ARGS`. A first word that is a command of the
    `ableton_live` group, and not a top command itself, gets `ableton_live` put before it."""
    if args and args[0] in live_commands and args[0] not in commands:
        return ["ableton_live", *args]
    return args


def plain_help(stdout_is_tty: bool, env: Mapping[str, str]) -> bool:
    """True when --help should be plain text: Rich's boxed panels are token padding for a pipe or NO_COLOR."""
    return not stdout_is_tty or bool(env.get("NO_COLOR"))


def use_plain_help() -> None:
    """Turn Rich help off for this process when output is piped or NO_COLOR is set. Call before the CLI runs."""
    if not plain_help(sys.stdout.isatty(), os.environ):
        return
    os.environ.setdefault("TYPER_USE_RICH", "0")
    import typer.core

    typer.core.HAS_RICH = False


def live_invocation(
    args: list[str], commands: Collection[str], live_commands: Collection[str]
) -> tuple[list[str], str]:
    """The arguments the Live commands get for `zpkt ableton_live ARGS`, and the program name to show in usage. A
    command of the `ableton_live` group gets `ableton_live` put before it and the name `zpkt`, so its usage reads
    `zpkt ableton_live state`, not `zpkt ableton_live ableton_live state`; any other command is shown as
    `zpkt ableton_live ...`."""
    full = live_args(args, commands, live_commands)
    return (full, "zpkt") if full != args else (full, "zpkt ableton_live")


def main() -> None:
    args = sys.argv[1:]
    part = args[0] if args else ""
    if part not in ("ableton_live", "audio", "app", "page", "build", "daw"):
        print(USAGE)
        sys.exit(0 if part in ("", "-h", "--help") else 2)
    sys.argv = [f"zpkt {part}", *args[1:]]
    use_plain_help()
    if part == "app":
        from zpkt.app import main as app_main

        app_main()
        return
    if part == "build":
        from zpkt.app.songbuild_cli import main as build_main

        build_main()
        return
    if part == "daw":
        from zpkt.daw.cli import main as daw_main

        daw_main()
        return
    if part == "page":
        from zpkt.app.page_cli import main as page_main

        page_main()
        return
    if part == "ableton_live":
        import typer

        from zpkt.ableton_live.cli import app as live_app
        from zpkt.ableton_live.cli import main as live_main

        group = typer.main.get_group(live_app)
        live_group = group.commands["ableton_live"]
        rest, prog = live_invocation(args[1:], list(group.commands), list(getattr(live_group, "commands", {})))
        live_main(rest, prog)
        return
    try:
        from zpkt.audio.cli import main as audio_main
    except ImportError as exc:
        sys.exit(f"zpkt audio needs the audio extra ({exc.name} is missing): install zpkt[audio].")
    audio_main()


if __name__ == "__main__":
    main()
