"""How soon is one changed note in Serum 2 heard, and how soon is the whole song there? Used by night/40-*.sh.

    python serum_note.py CHECKOUT      # CHECKOUT is a checkout of zpkt whose .venv is made

It takes the lightest song that has Serum 2, with everything that only Live plays switched off. It copies that project
to a folder of its own (HOME) and edits the copy, so the song itself is only read. The copy has its own data folder,
so the renders, the cache and the list of projects are its own too. No song's or track's name is printed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("SERUM_HOME", "/tmp/zpkt-night-serum"))
WANTED = os.environ.get("SERUM_IS", "serum2")  # in the plug-in's path
LEAST_S = 45.0  # a shorter song would say little
ZPKT = [".venv/bin/zpkt", "daw"]


def there(devices: list) -> bool:
    """Are the files of these devices on this computer?"""
    for d in devices:
        inner = [x for chain in d.get("parallel") or [] for x in chain]
        if (d.get("path") and d["on"] and not Path(d["path"]).exists()) or not there(inner):
            return False
    return True


def first(track: dict) -> str:
    device = next((d for d in track["devices"] if d["on"] and d["kind"] != "pass"), {})
    return str(device.get("path") or "").lower().replace(" ", "")


def pick() -> tuple[int, object, str, list[str]]:
    import song_loads

    from zpkt.daw import plan, runs, substitute

    plan.use_trust(None)
    found, held = [], 0
    for name in sorted(runs.projects()):
        try:
            project = runs.find(name)
            if WANTED not in str(project.data).lower().replace(" ", ""):
                continue
            held += 1
            names = [name, project.dir.name, *(t["name"] for t in project.data["tracks"])]
            bare = substitute.edited(project, song_loads.without_live(project), lambda _line: None)
            _jobs, chains = song_loads.graph(bare)
            heard = {j["track_name"] for j in chains}
            tracks = [
                t["name"] for t in bare.tracks
                if t["on"] and t["name"] in heard and WANTED in first(t) and plan.source(t) == "midi"
                and names.count(t["name"]) == 1 and not set(t["name"]) & set(":;/=@.")
            ]  # fmt: skip
            files = all(Path(c["file"]).exists() for t in bare.tracks for c in t["clips"] if c["kind"] == "audio")
            weight = sum(1 for j in chains for _ in song_loads.plugins(j["devices"]))
            long = bare.end_beat() * 60 / bare.tempo
            if tracks and files and long >= LEAST_S and there([d for j in chains for d in j["devices"]]):
                found.append((weight, bare, tracks[0], names))
        except Exception as exc:  # one that cannot be read must not hide the others
            print(f"a song that could not be read: {type(exc).__name__}")
    print(f"{held} songs have the plug-in, {len(found)} of them can be timed")
    if not found:
        sys.exit("no song to time a note in")
    return min(found, key=lambda row: row[0])


def written(track: str, start: float, end: float, notes: list, changed: int = -1) -> str:
    """The clip in these beats as an edit, with one of its notes a semitone higher."""
    words = [
        f"{int(pitch) + (k == changed)}@{at:.9f}+{long:.9f}v{vel:.6f}" for k, (pitch, at, long, vel) in enumerate(notes)
    ]
    return f"{track}: notes {start:.9f} {end:.9f} {' '.join(words)}"


def prepare() -> tuple[str, str, list[str]]:
    from zpkt.daw import edits, render, runs
    from zpkt.daw.model import Project

    _weight, bare, track, names = pick()
    home, folder = runs.home(), HOME / "daw" / "song"
    folder.mkdir(parents=True)
    shutil.copytree(bare.dir / "blobs", folder / "blobs")
    for name in ("yardstick.json", "yardstick-curve.json"):
        if (home / name).exists():
            shutil.copy(home / name, HOME / "daw" / name)
    song = Project(folder, {**bare.data, "name": "song", "source": {}})
    middle = song.end_beat() / 2

    def notes(clip: dict) -> list:
        return render.expand_notes([clip], clip["start"], clip["end"])

    clips = [c for c in song.track(track)["clips"] if c["kind"] == "midi" and not c.get("off") and notes(c)]
    clip, which = min(
        ((c, k) for c in clips for k in range(len(notes(c)))),
        key=lambda one: abs(one[0]["start"] + notes(one[0])[one[1]][1] - middle),
    )
    start, end, played = clip["start"], clip["end"], notes(clip)
    song = edits.apply(song, [written(track, start, end, played)])  # as it is, but written as the edit writes it
    song.save()
    (HOME / "daw" / "projects.json").write_text(f'{{"song": "{folder}"}}')
    seconds = 60 / song.tempo
    print(
        f"a song of {song.end_beat() * seconds:.0f} s; the note is at {(start + played[which][1]) * seconds:.0f} s, one "
        f"of {len(played)} in its clip; {len(song.track(track)['devices'])} devices on its track"
    )
    return track, written(track, start, end, played, which), names


def timed(line: str) -> None:
    """In a process of its own, with HOME as its data folder."""
    import soundfile as sf
    from time_edits import Keeper, Lowest, apart
    from yardstick import Yard

    from zpkt.daw import runs

    began = time.perf_counter()
    yard, keeper = Yard(runs.home() / "yardstick.json"), Keeper()
    flags = ["render", "song", "--all-ours", "--no-substitutes"]
    try:
        subprocess.run([*ZPKT, *flags], check=True, stdout=subprocess.DEVNULL)
        keeper.wait("warm:", "the quick render could not")
        print(f"{keeper.uses()}\nthe song as it is took {time.perf_counter() - began:.0f} s, with all it got ready")
        taken = [yard.take()]
        print(taken[0].told(), flush=True)
        low, sooner, said, begun = Lowest(), 0.0, "", time.perf_counter()
        ran = subprocess.Popen(
            [*ZPKT, *flags, "--variant", line], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )
        for row in ran.stdout or []:
            now = time.perf_counter() - begun
            sooner = sooner or (now if "first, beats" in row else 0.0)
            said += row
            print(f"{now:6.2f} s  {row}", end="", flush=True)
        if ran.wait():
            sys.exit("it failed, so there is nothing to time")
        song = time.perf_counter() - begun
        file = re.findall(r": (/.*\.wav)", said)[-1]
        quick, rate = sf.read(file)
        keeper.wait("warm:", "the quick render could not")
        right, far = sf.read(file)[0], "no place"
        if place := re.search(r"first, beats ([\d.]+) to .*?: (/.*?\.wav)", said):
            heard, at = sf.read(place[2])[0], round(float(place[1]) * 60 / runs.find("song").tempo * rate)
            much = len(heard) - rate // 50
            far = f"the place {apart(right[at : at + much], heard[:much])}"
        taken.append(yard.take())
        print(f"{taken[1].told()}\n{keeper.uses()}")
        print(f"-> one note in Serum 2: the place after {sooner:.2f} s, the song after {song:.2f} s; how far from the")
        print(f"   song once it was proved: {far}, the song {apart(right, quick)}; {low.told()}")
    finally:
        yard.close()
        keeper.close()


def main() -> None:
    checkout = Path(sys.argv[1])
    os.chdir(checkout)
    sys.path.insert(0, str(checkout / "scripts"))
    if len(sys.argv) > 2:
        return timed((HOME / "edit.txt").read_text())
    HOME.mkdir(mode=0o700)
    _track, line, names = prepare()
    (HOME / "edit.txt").write_text(line)
    asked = {**os.environ, "ZPKT_DATA_DIR": str(HOME), "ZPKT_EDIT_MODEL_SHADOW": "false", "PYTHONUNBUFFERED": "1"}
    ran = subprocess.Popen(
        [sys.executable, __file__, str(checkout), "time"], env=asked, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace",
    )  # fmt: skip
    # Names of devices stay: they are plug-ins. A name as short as "A" is masked only where it stands alone.
    hidden = {name: f"track {k}" for k, name in enumerate(names) if name.strip()}
    for row in ran.stdout or []:
        shown = row.replace(line, "ONE NOTE")
        for name in sorted(hidden, key=len, reverse=True):
            shown = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", hidden[name], shown)
        print(re.sub(r"/(?:Volumes|Users)/\S.*", "<a path>", shown).rstrip()[:420], flush=True)
    sys.exit(ran.wait())


if __name__ == "__main__":
    main()
