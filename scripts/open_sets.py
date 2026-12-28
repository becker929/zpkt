"""Does Live stay open with these sets? Each is opened in a Live of its own, watched, and closed again unsaved.

    .venv/bin/python scripts/open_sets.py lab_export_bisect_a lab_export_bisect_b
    .venv/bin/python scripts/open_sets.py --song song_HW003_drums      # also a set written now, with new parts in it

It starts only while Live is closed, opens only copies made for it (`lab_export_...`), and leaves Live closed. A line a
set: how long Live stayed, or when it quit and where (`als crash`). `--song` writes `lab_export_now_<time>` beside the
song's set: two new audio tracks, a new MIDI track with a copy of a plug-in instrument, and a cut.
"""

from __future__ import annotations

import argparse
import subprocess
import time
from pathlib import Path

from zpkt.ableton_live import config, hold, rig
from zpkt.ableton_live.als import crash

PREFIX = "lab_export_"
LOAD_S = 240.0  # HW003 takes about 25 s


def edits_for(project) -> list[str]:
    """New parts of every kind the renderer can add, for a song it has imported."""
    tracks = project.data["tracks"]
    grouped = next((t["name"] for t in tracks if t["kind"] == "audio" and t["group"] != -1), None)
    lines = ["+track Zz audio", "Zz/+device utility gain=-6dB", "Zz/+device eq bell=1000,-3,2"]
    lines.append(f"+track In3 audio after={grouped}" if grouped else "+track In3 audio")
    synth = next(
        ((t, d) for t in tracks for d in t["devices"] if d["kind"] == "vst3" and d.get("role") == "instrument"), None
    )
    if synth:
        lines += ["+track Lead2 midi", f"Lead2/+device from={synth[0]['name']}/{synth[1]['index']}"]
        lines.append("Lead2: notes 0 4 48@0+1 55@2+1")
    played = next((t for t in tracks if t["kind"] == "midi" and t["clips"]), None)
    if played:
        at = played["clips"][0]["start"]
        lines.append(f"{played['name']}: cut {at + 1:g} {at + 2:g}")
    return lines


def write_now(song: str) -> Path:
    from zpkt.daw import edits, liveset, runs

    project = runs.find(song)
    lines = edits_for(project)
    out = Path(project.data["source"]["als"]).parent / f"{PREFIX}now_{time.strftime('%H%M%S')}.als"
    made = liveset.export(edits.apply(project, lines), out)
    print(f"{out.stem}: written with {'; '.join(lines)}", *(f"  left out: {x}" for x in made["left"]), sep="\n")
    return out


def has_loaded(path: Path, lines: list[str]) -> bool:
    """By Live's log (it names the set, then says when it has it), or by the title of its window."""
    named = [i for i, line in enumerate(lines) if "Loading document" in line and path.name in line]
    told = bool(named) and any("End ExchangeDocument" in line for line in lines[named[-1] :])
    return told or rig.set_window() == path.stem


def look(path: Path, watch_s: float) -> str:
    """Open one set, and say what became of Live."""
    known, since, report = set(crash.reports()), rig.log_size(), rig.Report()
    subprocess.run(["open", "-a", config.rig().live_app, str(path)], check=True, timeout=60)
    began, seen, loaded, answered = time.monotonic(), False, 0.0, 0
    while True:
        time.sleep(1)
        now = time.monotonic()
        running = rig.live_running()
        seen = seen or running
        if seen and not running:
            when = f"{now - loaded:.0f} s after it had loaded" if loaded else f"{now - began:.0f} s in, while loading"
            for _ in range(30):  # macOS writes the report a few seconds later
                new = [f for f in crash.reports() if f not in known]
                if new:
                    return f"QUIT {when}\n  {crash.line(new[0], 6)}"
                time.sleep(1)
            return f"QUIT {when}, and there is no crash report"
        lines = rig.log_since(since)
        boxes = rig.message_boxes(lines)
        if len(boxes) > answered and rig.open_dialogs():
            key = rig.answer_for(boxes[answered])
            rig.press("escape" if key == "recover" else key)  # the set before is not wanted back
            report.step(f"answered with {key}: {boxes[answered][:90]}")
            answered += 1
        if not loaded and has_loaded(path, lines):
            loaded = now
        if loaded and now - loaded > watch_s:
            return f"stayed open for {watch_s:g} s after it had loaded"
        if not loaded and now - began > LOAD_S:
            return f"did not load in {LOAD_S:g} s"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("sets", nargs="*")
    parser.add_argument("--song", help="also write a set from this project now, and open it")
    parser.add_argument("--watch", type=float, default=45.0, help="seconds to watch a loaded set")
    args = parser.parse_args(argv)
    if rig.live_running():
        print("Live is open. Close it first: this opens and closes Live itself.")
        return 2
    paths = [config.rig().set_path(name) for name in args.sets]
    for path in paths:
        if not path.stem.startswith(PREFIX) or not path.is_file():
            print(f"{path} is no test copy ({PREFIX}...) that is there: nothing was opened")
            return 2
    if args.song:
        try:
            paths.append(write_now(args.song))
        except Exception as exc:  # the others are still worth a look
            print(f"no set could be written from {args.song} ({type(exc).__name__}: {exc})")
    found = []
    with hold.using_live("scripts/open_sets.py", wait_s=30):  # other zpkt commands and the watchdog keep off
        for path in paths:
            try:
                found.append(f"{path.stem}: {look(path, args.watch)}")
            finally:
                rig.quit_live(rig.Report(), keep=False)
            print(found[-1], flush=True)
    print("\nRESULT", *found, sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
