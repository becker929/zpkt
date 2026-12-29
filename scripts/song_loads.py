"""How heavy each project's song is for our renderer: which one to time.

    .venv/bin/python scripts/song_loads.py
    .venv/bin/python scripts/song_loads.py --time      # then time edits of the heaviest one (scripts/time_edits.py)
    .venv/bin/python scripts/song_loads.py SONG --time # only this one

A line for each project as it is, and one with its stand-ins (zpkt.daw.substitute) where it has some: the plug-in chains
and plug-ins that a render of the Main runs, how many chains can run side by side, and what is still Live's. The last
line says the same of the song with everything of Live's switched off (`without_live`): that one we can render and time
without Live, and it is about as heavy. Every plug-in counts as ours, checked
against Live or not, since only the time is asked. Nothing is kept in a project.

`--one-track` edits only the first of them. `--steps=3` and `--times-only` go to that script.

`--time` takes the song with the most plug-ins that way, and edits two of its tracks: one with Serum 2 if there is one,
else with another plug-in instrument, and an audio track with the most plug-ins behind it.
"""

from __future__ import annotations

import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from typing import Any

from zpkt.daw import drumrack, plan, render, runs, substitute
from zpkt.daw.model import PLUGIN_KINDS, Device, Project, ProjectError


def plugins(devices: list[Device]) -> Iterator[str]:
    for d in devices:
        if d["kind"] in PLUGIN_KINDS:
            yield d["name"]
        yield from plugins([inner for chain in d.get("parallel") or [] for inner in chain])
        yield from plugins(list(drumrack.devices(d["rack"])) if d.get("rack") else [])


def without_live(project: Project) -> list[str]:
    """The edits that switch off all that only Live can play: its devices, and tracks whose own sound is Live's."""
    lines, names = [], [track["name"] for track in project.data["tracks"]]
    for track in project.tracks:
        name = track["name"]  # an edit goes to the first track of that name
        if track["on"] and (plan.source(track) == "live" or plan.whole(track)):
            lines.append(f"{name}.on=false")
        for stage in plan.stages(track):
            if stage["by"] == "live" and stage["devices"] and f"{name}.on=false" not in lines:
                lines += [f"{name}/{k}.on=false" for k in stage["devices"]]
        if any(line.startswith((f"{name}.", f"{name}/")) for line in lines) and (names.count(name) > 1 or ";" in name):
            raise ProjectError(f"no edit can name the track {name!r} alone")
    return lines


def graph(project: Project) -> tuple[list[Any], list[Any]]:
    """The jobs of a render of the Main, and those of them that are plug-in chains."""
    one = render.Render(project, whole=True, merge=False)
    goal = one.post(project.track("Main"))
    jobs: list[Any] = [one.jobs[fp] for fp in one.needed([goal] if goal else [])]
    return jobs, [j for j in jobs if j["kind"] == "ours" and not render.arithmetic(j)]


def tracks_to_edit(project: Project) -> list[str]:
    _jobs, chains = graph(project)
    behind = {name: sum(1 for j in chains if j["track_name"] == name for _ in plugins(j["devices"])) for name in
              {j["track_name"] for j in chains}}  # fmt: skip
    found = [t for t in project.tracks if t["clips"] and t["name"] in behind]
    notes = [t for t in found if plan.source(t) == "midi"]
    notes.sort(key=lambda t: ("Serum" in t["devices"][0]["name"], behind[t["name"]]), reverse=True)
    audio = sorted((t for t in found if plan.source(t) == "clips"), key=lambda t: -behind[t["name"]])
    return [t["name"] for t in (*notes[:1], *audio[:1])]


def load(project: Project) -> str:
    jobs, chains = graph(project)
    deep: dict[str, int] = {}  # how many chains lie before each job, one after the other
    for j in jobs:
        deep[j["fp"]] = max((deep[d] for d in j["deps"]), default=0) + (j in chains)
    names = Counter(name for j in chains for name in plugins(j["devices"]))
    abreast = max(Counter(deep[j["fp"]] for j in chains).values(), default=0)
    tracks = {j["track_name"] for j in jobs if j["kind"] == "live"}
    seconds = project.end_beat() * 60 / project.tempo
    return (
        f"{seconds:.0f} s, {len(chains)} chains ({abreast} side by side, {max(deep.values(), default=0)} in a row), "
        f"{sum(names.values())} plug-ins, {sum(j['kind'] == 'live' for j in jobs)} stages of Live's in {len(tracks)} tracks"
        f"\n      {', '.join(f'{n} x{k}' for n, k in names.most_common())}\n      Live's: {', '.join(sorted(tracks))}"
    )


def main() -> None:
    plan.use_trust(None)
    heaviest = (0, "", list[str](), list[str]())
    asked = [word for word in sys.argv[1:] if not word.startswith("--")]
    for name in asked or sorted(runs.projects()):
        try:
            project = runs.find(name)
            print(f"{name}: {load(project)}", flush=True)
            if (project.dir / substitute.FILE).exists():
                project = substitute.applied(project)
                print(f"  with its stand-ins: {load(project)}", flush=True)
            lines = without_live(project)
            bare = substitute.edited(runs.find(name), lines)  # as a render makes it
            print(f"  without Live's: {load(bare)}", flush=True)
            weight = sum(1 for j in graph(bare)[1] for _ in plugins(j["devices"]))
            if tracks := tracks_to_edit(bare):
                heaviest = max(heaviest, (weight, name, tracks, lines))
        except Exception as exc:  # one that cannot be read must not hide the others
            print(f"{name}: {type(exc).__name__}: {exc}", flush=True)
    weight, name, tracks, lines = heaviest
    if "--time" not in sys.argv or not weight:
        return
    print(f"\nThe heaviest is {name}, with {weight} plug-ins. Its tracks {' and '.join(tracks)} are edited", flush=True)
    failed, passed_on = (
        0,
        [word for word in sys.argv[1:] if word in ("--times-only", "--check") or word.startswith("--steps=")],
    )
    for track in tracks[:1] if "--one-track" in sys.argv else tracks:
        ran = subprocess.run(
            [
                sys.executable, "scripts/time_edits.py", name, track, "--late", "Main", "--kept", "--with",
                "; ".join(lines), *passed_on, "--", "--all-ours",
            ]
        )  # fmt: skip
        failed |= ran.returncode
    sys.exit(failed)


if __name__ == "__main__":
    main()
