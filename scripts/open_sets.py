"""Does Live stay open with these sets? Each is opened in a Live of its own, watched, and closed again unsaved.

    .venv/bin/python scripts/open_sets.py lab_export_bisect_a lab_export_bisect_b
    .venv/bin/python scripts/open_sets.py --song song_HW003_drums      # also a set written now, with new parts in it
    .venv/bin/python scripts/open_sets.py --song song_HW003_drums --with empty --leftovers lab_export_bisect_b

It starts only while Live is closed, opens only copies made for it (`lab_export_...`), and leaves Live closed. A line a
set: how long Live stayed, when it quit and where (`als crash`), or which message held it. `--song` writes
`lab_export_parts_<time>` beside the song's set: two new audio tracks, a new MIDI track with a copy of a plug-in
instrument, and a cut. `--with empty` makes only the new tracks, and opens that set three times. `--with substitutes`
is `parts` with the stand-in plug-ins in place. `--leftovers` opens a set that makes Live quit, and copies of it that
each have one kind of leftover cleaned from the new tracks. The copy Live stays open with names the cause.

After a crash Live asks at its next start whether to recover the work, and waits. Nobody is there to answer, so what
Live keeps for that is set aside before each start (nothing is deleted), and what was there before is put back.
"""

from __future__ import annotations

import argparse
import subprocess
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from zpkt.ableton_live import als, config, hold, rig, sysprompts
from zpkt.ableton_live.als import crash

PREFIX = "lab_export_"
LOAD_S = 120.0  # HW003 takes about 25 s
STUCK_S = 45.0  # a message that is still up this long after its answer holds Live
RECOVERY = ("CrashDetection.cfg", "CrashRecoveryInfo.cfg", "BaseFiles", "Undo")  # in Live's preferences folder
CRASHED = ("unexpectedly quit", "quit unexpectedly", "serious program error")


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


WITH = ("parts", "empty", "substitutes")


def write_now(song: str, what: str = "parts") -> Path:
    from zpkt.daw import edits, liveset, runs

    project = runs.find(song)
    lines = [line for line in edits_for(project) if what != "empty" or line.startswith("+track")]
    out = Path(project.data["source"]["als"]).parent / f"{PREFIX}{what}_{time.strftime('%H%M%S')}.als"
    made = liveset.export(edits.apply(project, lines), out, what == "substitutes")
    print(f"{out.stem}: written with {'; '.join(lines)}", *(f"  left out: {x}" for x in made["left"]), sep="\n")
    return out


def _values(*tags: str, value: str):
    """Sets every element of a track with one of these tags to `value`; answers what they held."""

    def clean(track: ET.Element) -> list[str]:
        held = [e for e in track.iter() if e.tag in tags and e.get("Value") != value]
        said = [f"{e.tag}={e.get('Value')}" for e in held]
        for e in held:
            e.set("Value", value)
        return said

    return clean


def _numbers(track: ET.Element) -> list[str]:
    held = [(e, at) for e, at in als.lom_ids(track) if e.get(at) != "0"]
    said = [f"{e.tag}={e.get(at)}" for e, at in held]
    for e, at in held:
        e.set(at, "0")
    return said


LEFTOVERS = {  # what a new track took along from the one it was a copy of, until #492
    "lanes": _values("SelectedDevice", "SelectedEnvelope", value="0"),
    "last": _values("LastSelectedTimeableIndex", "LastSelectedClipEnvelopeIndex", value="0"),
    "selected": _values("IsContentSelectedInDocument", value="false"),
    "linked": _values("LinkedTrackGroupId", value="-1"),
    "numbers": _numbers,
}


def write_cleaned(bad: Path, song: str) -> list[Path]:
    """Copies of `bad`, each with one kind of leftover cleaned from its new tracks."""
    from zpkt.daw import runs

    source = als.load(runs.find(song).data["source"]["als"]).getroot()
    known = {t.get("Id") for t in source.iter() if t.tag in als.TRACK_TAGS}
    made = []
    for name, clean in LEFTOVERS.items():
        tree = als.load(bad)
        new = [t for t in als.all_tracks(tree) if t.get("Id") not in known]
        said = [f"{als.track_name(t)}: {x}" for t in new for x in clean(t)]
        if not said:
            print(f"{bad.stem}, {name}: nothing of this kind is left over")
            continue
        print(f"{bad.stem}, {name}: {len(said)} left over: {', '.join(said[:12])}")
        out = bad.with_name(f"{PREFIX}clean_{name}_{time.strftime('%H%M%S')}.als")
        als.save(tree, out)
        made.append(out)
    return made


class Aside:
    """What Live keeps for its offer to recover, moved out of its way. Nothing is deleted."""

    def __init__(self, prefs: Path | None) -> None:
        self.prefs = prefs
        # beside Live's own folder, so a move is a rename
        self.folder = (prefs or Path()).parent / "zpkt-set-aside" / time.strftime("%Y%m%d-%H%M%S")

    def move(self, label: str) -> list[str]:
        there = [n for n in RECOVERY if (self.prefs / n).exists()] if self.prefs and not rig.live_running() else []
        for name in there:
            (self.folder / label).mkdir(parents=True, exist_ok=True)
            assert self.prefs
            (self.prefs / name).rename(self.folder / label / name)
        return there

    def back(self, names: list[str]) -> None:
        if not names:
            return
        assert self.prefs
        self.move("after")
        if any((self.prefs / n).exists() for n in names):
            print(f"Live is still open, so its recovery files stay in {self.folder / 'before'}")
            return
        for name in names:
            (self.folder / "before" / name).rename(self.prefs / name)


@contextmanager
def nothing_to_recover() -> Iterator[Aside]:
    """Live starts with no work to offer back while this runs. What was there before is put back at the end."""
    aside = Aside(config.rig().live_prefs_dir)
    before = aside.move("before")
    try:
        yield aside
    finally:
        aside.back(before)


def has_loaded(path: Path, lines: list[str]) -> bool:
    """By Live's log (it names the set, then says when it has it), or by the title of its window."""
    named = [i for i, line in enumerate(lines) if "Loading document" in line and path.name in line]
    told = bool(named) and any("End ExchangeDocument" in line for line in lines[named[-1] :])
    return told or rig.set_window() == path.stem


def _crashed(text: str) -> bool:
    return any(words in text for words in CRASHED)


def look(path: Path, watch_s: float) -> str:
    """Open one set, and say what became of Live."""
    known, since = set(crash.reports()), rig.log_size()
    subprocess.run(["open", "-a", config.rig().live_app, str(path)], check=True, timeout=60)
    began = time.monotonic()
    seen, loaded, answered, free = False, 0.0, 0, began

    def since_when(now: float) -> str:
        return f"{now - loaded:.0f} s after it had loaded" if loaded else f"{now - began:.0f} s in, while loading"

    while True:
        time.sleep(1)
        now = time.monotonic()
        running = rig.live_running()
        seen = seen or running
        when = since_when(now)
        fresh = [f for f in crash.reports() if f not in known]
        if fresh:  # whether Live is gone, or was started again from the message macOS shows
            return f"QUIT {when}\n  {crash.line(fresh[0], 6)}"
        if seen and not running:
            for _ in range(30):  # macOS writes the report a few seconds later
                time.sleep(1)
                fresh = [f for f in crash.reports() if f not in known]
                if fresh:
                    return f"QUIT {when}\n  {crash.line(fresh[0], 6)}"
            return f"QUIT {when}, and there is no crash report"
        lines = rig.log_since(since)
        boxes = rig.message_boxes(lines)
        if not loaded and has_loaded(path, lines):
            loaded = now
            when = since_when(now)
        for box in filter(_crashed, boxes):  # after the set loaded it is this crash, before that an earlier one
            return f"{'QUIT' if loaded else 'HELD'} {when}, by Live's own message: {box[:160]}"
        dialogs = rig.open_dialogs()
        if len(boxes) > answered and dialogs:
            key = rig.answer_for(boxes[answered])
            rig.press(key)
            print(f"  answered with {key}: {boxes[answered][:90]}", flush=True)
            answered += 1
        if not (boxes and dialogs):
            free = now
        if now - free > STUCK_S:
            return f"HELD {when}, by a message that stays up: {boxes[-1][:160]}"
        if loaded and now - loaded > watch_s and free == now:
            return f"stayed open for {watch_s:g} s after it had loaded"
        if not loaded and now - began > LOAD_S:
            up = [*map(str, sysprompts.open_prompts()), *boxes[-1:]]  # one of macOS's own can be in the way
            return f"did not load in {LOAD_S:g} s" + (f", with this on screen: {up[0][:160]}" if up else "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("sets", nargs="*")
    parser.add_argument("--song", help="also write a set from this project now, and open it")
    parser.add_argument("--with", dest="what", nargs="*", choices=WITH, default=["parts"], help="what goes into it")
    parser.add_argument("--leftovers", help="also copies of this set, each cleaned of one leftover (needs --song)")
    parser.add_argument("--watch", type=float, default=45.0, help="seconds to watch a loaded set")
    args = parser.parse_args(argv)
    if rig.live_running():
        print("Live is open. Close it first: this opens and closes Live itself.")
        return 2
    paths = [config.rig().set_path(name) for name in args.sets]
    bad = config.rig().set_path(args.leftovers) if args.leftovers else None
    for path in [*paths, *([bad] if bad else [])]:
        if not path.stem.startswith(PREFIX) or not path.is_file():
            print(f"{path} is no test copy ({PREFIX}...) that is there: nothing was opened")
            return 2
    wanted = [lambda w=w: [write_now(args.song, w)] * (3 if w == "empty" else 1) for w in args.what if args.song]
    if args.song and bad:
        wanted.append(lambda: [bad, *write_cleaned(bad, args.song)])
    for write in wanted:
        try:
            paths += write()
        except Exception as exc:  # the others are still worth a look
            print(f"a set could not be written ({type(exc).__name__}: {exc})")
    found = []
    # The hold keeps other zpkt commands and the watchdog off.
    with hold.using_live("scripts/open_sets.py", wait_s=30), nothing_to_recover() as aside:
        for k, path in enumerate(paths, 1):
            aside.move(f"{k}-{path.stem}")
            try:
                found.append(f"{path.stem}: {look(path, args.watch)}")
            finally:
                rig.quit_live(rig.Report(), keep=False)
            print(found[-1], flush=True)
    print("\nRESULT", *found, sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
