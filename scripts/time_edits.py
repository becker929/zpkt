"""How long an edit takes to hear: the same edits of a song, one after the other, each rendered and timed.

    .venv/bin/python scripts/time_edits.py song_HW003_drums kick --late "Kick bus" -- --substitutes
    .venv/bin/python scripts/time_edits.py song_HW003_drums kick --late "Kick bus" --kept -- --substitutes

TRACK is a track with clips early in the song's routing, `--late` one near its end. What follows `--` goes to `zpkt daw
render` as it is. `--kept` runs `zpkt daw keep` meanwhile. The edits are variants, so the project stays as it is; its
`renders` folder gets seven files. Run it from the checkout to be timed (the script itself can lie in another one).

The first edit moves the track's clip by a hair and copies it to the middle of the song. So no edit after it can be
in the cache. The cuts are made where notes play. At the end the song is rendered once from nothing and compared.
"""

from __future__ import annotations

import argparse
import random
import re
import signal
import subprocess
import sys
import time

import numpy as np
import soundfile as sf

from zpkt.daw import edits, render, runs

ZPKT = [".venv/bin/zpkt", "daw"]


def hits(song: str, track: str, made: list[str]) -> list[float]:
    """The beats at which the track plays something once these edits are made: its notes, or each beat of its audio."""
    project = edits.apply(runs.find(song), made)
    clips = project.track(track)["clips"]
    beats = {n[1] for n in render.expand_notes(clips, 0.0, project.end_beat())}
    for c in clips:
        beats |= set(np.arange(c["start"], c["end"]).tolist()) if c["kind"] == "audio" else set()
    return sorted(beats)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("song")
    p.add_argument("track")
    p.add_argument("--late", required=True)
    p.add_argument("--kept", action="store_true")
    p.add_argument("flags", nargs="*")
    args = p.parse_args()
    track, made, took = args.track, list[str](), list[tuple[str, float]]()

    def hear(what: str, *lines: str, fresh: bool = False) -> str:
        made.extend(lines)
        more = ["--fresh"] if fresh else []
        began = time.perf_counter()
        ran = subprocess.run(
            [*ZPKT, "render", args.song, *args.flags, *more, "--variant", "; ".join(made)],
            capture_output=True,
            text=True,
        )
        seconds, said = time.perf_counter() - began, ran.stdout + ran.stderr
        print(f"== {what}: {seconds:.2f} s\n" + "\n".join(line[:900] for line in said.splitlines()), flush=True)
        if ran.returncode or " 0 plug-in chains ours" in said:
            sys.exit(f"{what}: it failed or no plug-in ran, so there is nothing to time")
        took.append((what, seconds))
        return re.findall(r": (/.*\.wav)", said)[-1]

    project = runs.find(args.song)
    clip = min(project.track(track)["clips"], key=lambda c: c["start"])
    start, end, middle = clip["start"], clip["end"], round(project.end_beat() / 8) * 4
    keeper = subprocess.Popen([*ZPKT, "keep"]) if args.kept else None
    try:
        time.sleep(5 if keeper else 0)
        hair = random.randint(1, 4000) / 65536
        hear(
            "first edit", f"{track}: move {start:g} {end:g} to {start + hair:.6f}",
            f"{track}: copy {start + hair:.6f} {end:g} to {middle + hair:.6f}",
        )  # fmt: skip
        for what, begin, beats in (
            ("cut a beat, early", start, 1), ("cut a bar, middle", middle, 4), ("cut a beat, middle", middle, 1),
        ):  # fmt: skip
            at = next(h for h in hits(args.song, track, made)[2:] if h >= begin) - 0.05
            hear(what, f"{track}: cut {at:.3f} {at + beats:.3f}")
        hear("fader, early in the routing", f"{track}.volume=-{random.uniform(1, 3):.3f}dB")
        last = hear("fader, late in the routing", f"{args.late}.volume=-{random.uniform(1, 3):.3f}dB")
        whole = hear("the last one from nothing", fresh=True)
    finally:
        if keeper:
            keeper.send_signal(signal.SIGTERM)
            keeper.wait()
    one, other = sf.read(whole)[0], sf.read(last)[0]
    apart = 10 * np.log10(np.mean((one - other) ** 2) / np.mean(one**2) + 1e-30)
    print("\n".join(["", *(f"{seconds:6.2f} s  {what}" for what, seconds in took), f"apart {apart:.1f} dB"]))


if __name__ == "__main__":
    main()
