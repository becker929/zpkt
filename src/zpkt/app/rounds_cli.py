"""`zpkt daw round`: a listening round whose versions are files the DAW of our own rendered. It writes the same files
the app's round commands write (zpkt.app.rounds), so the app's page shows it, plays it and keeps the pick.

zpkt.daw.cli reads the arguments. The rounds are the app's, so this half is here, and zpkt.cli hands it over."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from zpkt.app import rounds
from zpkt.app.bus import BadRequest


def run(args: argparse.Namespace) -> int:
    try:
        if args.verb == "new":
            made = rounds.create(args.set, json.loads(Path(args.rest[0]).expanduser().read_text()))
        elif args.verb == "take":
            note = json.loads(Path(args.note).expanduser().read_text()) if args.note else None
            files = {"mix": Path(args.rest[2]).expanduser()}
            made = rounds.take_file(args.set, int(args.rest[0]), args.rest[1], files, note)
        elif args.verb == "ready":
            rounds.make_ready(args.set, int(args.rest[0]), args.url).join(timeout=10)
            made = {"n": int(args.rest[0]), "state": "ready"}
        else:
            file = rounds.folder(args.set, int(args.rest[0])) / "verdict.json"
            while args.wait and not file.is_file():
                time.sleep(2)
            made = rounds.load(args.set, int(args.rest[0]))
    except (BadRequest, IndexError, ValueError, OSError) as exc:
        print(f"zpkt daw round: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(made, indent=1))
    return 0
