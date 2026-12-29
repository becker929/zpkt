"""zpkt.app: the one interface, and the only door to Live.

Adapters (the web page, later the MiniLab, the API and agents) turn what they hear into Commands. The command bus
stamps who and runs the checks. The desk and the monitor are the services behind it. They reach Live through
zpkt.ableton_live and zpkt.audio, which are given the app's connections (zpkt.app.connections) and never open their own.
README.md has the picture and how to add an adapter.

`zpkt app` runs it (`main`); `run` is the same for code and tests.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import replace

LIVES = ("listen", "midi")  # the adapters that are about Live: its sound, and the MiniLab that turns its controls


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="zpkt app", description="Start the one interface: the mix desk and the /app/ shell."
    )
    p.add_argument("--port", type=int, help="the HTTP port (default: MIXDESK_PORT or 8985)")
    p.add_argument(
        "--adapters",
        default="web,api,agents,listen,studio,daw",
        help="adapters to start, comma separated (default: web,api,agents,listen,studio,daw; midi is off unless named)",
    )
    p.add_argument(
        "--without-live",
        action="store_true",
        help="run with Ableton Live closed: nothing asks for it, and the assistant works with `zpkt daw` "
        "(app_live = false in rig.toml does the same)",
    )
    p.add_argument("--no-supervise", action="store_true", help="do not start or watch the MiniLab link in Live")
    p.add_argument("--with-parent", action="store_true", help="end when the program that started this one has ended")
    return p.parse_args(list(argv))


def main(argv: Sequence[str] | None = None) -> None:
    """`zpkt app`: start the app and serve until interrupted."""
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["midi"]:  # `zpkt app midi ...`: the MiniLab's tools (profile, learn, latency)
        from zpkt.app.minilab.cli import main as midi_main

        sys.exit(midi_main(argv[1:]))
    if argv[:1] == ["check-audio"]:  # `zpkt app check-audio`: the sound's way from Live to the page, stage by stage
        from zpkt.app.audiocheck import main as check_main

        sys.exit(check_main(argv[1:]))
    if argv[:1] == [
        "check-moves"
    ]:  # `zpkt app check-moves`: Moves in a real browser, each move checked in Live and by ear
        from zpkt.app.movescheck import main as moves_main

        sys.exit(moves_main(argv[1:]))
    if argv[:1] == ["check-line"]:  # `zpkt app check-line`: the timeline in a real browser, Live and sound in the loop
        from zpkt.app.linecheck import main as line_main

        sys.exit(line_main(argv[1:]))
    args = parse_args(argv)
    from zpkt.app.adapters import AdapterError, AppContext, create
    from zpkt.app.desk import Desk, Settings

    settings = Settings.from_env()
    if args.port is not None:
        settings = replace(settings, http_port=args.port, udp_port=args.port + 1)
    if args.without_live:
        settings = replace(settings, live=False)
    names = [n for n in args.adapters.split(",") if n]
    if not settings.live:
        print("zpkt app: running without Live", flush=True)
        names = [n for n in names if n not in LIVES]
    desk = Desk(settings)
    try:
        adapters = create(names, AppContext(desk.bus, desk, settings))
    except AdapterError as exc:
        sys.exit(f"zpkt app: {exc}")
    for adapter in adapters:
        if args.no_supervise and hasattr(adapter, "supervise"):
            adapter.supervise = False
        try:
            adapter.start()
        except AdapterError as exc:
            sys.exit(f"zpkt app: {adapter.name}: {exc}")
        port = getattr(adapter, "port", None)
        where = {"web": "/app/", "api": "/api/v1/"}.get(adapter.name, "/")
        print(
            f"zpkt app: {adapter.name} on http://127.0.0.1:{port}{where}" if port else f"zpkt app: {adapter.name}",
            flush=True,
        )
        if adapter.name == "agents":
            print(f"zpkt app: Ask at /app/ask/ (data in {getattr(adapter, 'data_dir', '?')})", flush=True)
    parent = os.getppid()
    try:
        while not args.with_parent or os.getppid() == parent:
            time.sleep(2 if args.with_parent else 3600)
        raise KeyboardInterrupt
    except KeyboardInterrupt:
        for adapter in adapters:
            adapter.stop()
        sys.exit(0)
