"""One Serum 2 patch of the songs against a remake in Surge XT, as a listening round. Used by ab/surge-round.sh.

    python surge_ab.py SURGE-SERVER WORK        # the whole run
    python surge_ab.py one                      # one job in a process of its own, asked for on the standard input

It reads the projects and changes none. Each different Serum patch plays four bars of its own notes, not aloud. Surge XT
gets one cycle of the patch's oscillators, then its knobs are searched until the two sound alike. The patch that Surge
comes nearest to becomes the round: both go through the same devices of the track, equally loud, in an order that is
drawn. It prints numbers only: no name of a song, a track or a preset. The names are in the round, which stays here.
"""

from __future__ import annotations

import base64
import faulthandler
import json
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import surge_fit as sf
from serum_parts import bare, shape
from song_serum import inside

RATE, BAR, BARS, LEAD = sf.RATE, 4, 4, 4.0  # beats of a bar, bars of the round, beats played before it
FAMILIES, QUICK, MIDDLE, LONG, SERVANTS = 8, 160, 240, 960, 3
LATE = 360.0  # seconds after which no other patch is tried
FILTERS = ["LP 24", "LP 12", "LP ladder", "none"]


# ---- in a process of its own: a plug-in that ends takes only its own job along ------------------------------------------


def one() -> None:
    faulthandler.enable()
    task = json.loads(sys.stdin.read())
    out = Path(task["out"])
    if task["do"] == "ids":
        from serum_time import SERUM, Knobs

        from zpkt.daw.vst3 import Vst3

        out.write_text(json.dumps(Knobs(Vst3(SERUM, rate=RATE, block=512)).ids))
        return
    from zpkt.daw import host

    frames, tempo = int(task["frames"]), float(task["tempo"])
    if task["do"] == "serum":
        fx = host.HostedVst3(task["device"], base64.b64decode(task["state"]), RATE)
        host.settle([fx])
        if task["moves"]:
            fx.fx.process(frames=RATE // 2, changes=[(0, i, v) for i, v in task["moves"]])
        before = time.process_time()
        x = fx.run(None, frames=frames, tempo=tempo, start_beat=task["beat"], notes=task["notes"])
        out.with_suffix(".s").write_text(str(time.process_time() - before))
    else:  # the devices after the synth
        x = np.load(task["sound"]).astype(np.float32)
        for device in task["devices"]:
            fx = host.open_device(device, Path(task["blobs"]), RATE)
            x = np.asarray(host.play(fx, device, x, frames=frames, rate=RATE, tempo=tempo, start_beat=task["beat"]))
    np.save(out, x)


def ask(task: dict[str, Any], work: Path) -> np.ndarray | None:
    out = work / "answer.npy"
    out.unlink(missing_ok=True)
    try:
        ran = subprocess.run(
            [sys.executable, __file__, "one"], input=json.dumps({**task, "out": str(out)}), capture_output=True, text=True, timeout=120,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        print("    a job gave no answer in 120 s")
        return None
    if ran.returncode or not out.exists():
        at = re.findall(r"line (\d+) in (\w+)", ran.stderr)[:4]
        last = (ran.stderr.strip().splitlines() or ["?"])[-1].split(":")[0][:60]
        print(f"    a job ended with {ran.returncode} in {', '.join(f'{f} {n}' for n, f in at) or last}")
        return None
    if task["do"] == "ids":
        return None
    return np.asarray(np.load(out), dtype=np.float64)


# ---- the songs --------------------------------------------------------------------------------------------------------


class Part:
    """A track that a Serum patch plays, and the four bars of it with the most notes."""

    def __init__(self, project: Any, track: Any, device: Any, state: bytes, after: list[Any]) -> None:
        from zpkt.daw import render

        self.project, self.track, self.device, self.state = project, track, device, state
        self.after = [d for d in after if d.get("on", True) and d["kind"] != "pass"]
        self.tempo = float(project.tempo)
        clips = [c for c in track["clips"] if c["kind"] == "midi" and not c.get("off")]
        every = render.expand_notes(clips, 0.0, max((c["end"] for c in clips), default=0.0))
        best: tuple[int, int, int] = (0, 0, 0)
        for bar in range(int(max((n[1] for n in every), default=0) // BAR) + 1):
            here = [n for n in every if bar * BAR <= n[1] < (bar + BARS) * BAR]
            filled = len({int(n[1] // BAR) for n in here})
            best = max(best, (filled, min(len(here), 64), -bar))
        self.filled, self.count, self.bar = best[0], best[1], -best[2]
        self.start = self.bar * BAR - LEAD
        self.notes = [
            [p, at - self.start, long, vel] for p, at, long, vel in every if self.start <= at < (self.bar + BARS) * BAR
        ]

    @property
    def frames(self) -> int:
        return round((LEAD + BARS * BAR) * 60 / self.tempo * RATE)

    def seconds(self) -> list[sf.Note]:
        beat = 60 / self.tempo
        end = self.frames / RATE
        rows = [(at * beat, long * beat, int(p), vel) for p, at, long, vel in self.notes]
        return [(at, min(long, end - at - 0.002), p, v) for at, long, p, v in rows if at < end - 0.01]


def chain(devices: list[Any]) -> tuple[Any, list[Any]] | None:
    """The Serum of a track and the devices after it, where it is the first that sounds."""
    for k, d in enumerate(devices):
        if not d.get("on", True) or d["kind"] == "pass":
            continue
        return (d, devices[k + 1 :]) if "serum" in str(d.get("path") or "").lower() and d.get("state") else None
    return None


def parts() -> list[Part]:
    """One track for each kind of patch: of those alike, one of the song that the app is on, else the fullest."""
    from zpkt.ableton_live.serum2 import state as st
    from zpkt.daw import logbook, runs

    on, found, elsewhere = the_set(), {}, 0
    for name in runs.projects():
        try:
            project = runs.find(name)
            for track in project.tracks:
                got = chain(track["devices"])
                if got is None:
                    elsewhere += any("serum" in str(d.get("path") or "").lower() for d in inside(track["devices"]))
                    continue
                state = project.blob(got[0]["state"])
                part = Part(project, track, got[0], state, got[1])
                if not part.count:
                    continue
                alike = shape(st.decode(state).data)[0]
                part_rank = (logbook.set_name(project) == on, part.filled, part.count)
                if alike not in found or part_rank > found[alike][0]:
                    found[alike] = (part_rank, part)
        except Exception as exc:  # one that cannot be read must not hide the others
            print(f"a song that could not be read: {type(exc).__name__}")
    print(f"{len(found)} kinds of patches play notes; {elsewhere} tracks hold Serum inside a rack and are left out")
    return [part for _rank, part in sorted(found.values(), key=lambda f: f[0], reverse=True)][:FAMILIES]


def the_set() -> str:
    from zpkt.app import songs
    from zpkt.app.desk import read_sources

    return str(songs.read_index().get("current") or read_sources()["set"])


# ---- the remake -------------------------------------------------------------------------------------------------------


def told(state: bytes) -> tuple[dict[str, float], dict[str, float]]:
    """What the patch says that Surge takes as it is, and where its envelope may start the search."""
    from zpkt.ableton_live.serum2 import state as st

    data = st.decode(state).data

    def knobs(key: str) -> dict[str, float]:
        plain = (data.get(key) or {}).get("plainParams")
        return {k: float(v) for k, v in plain.items() if isinstance(v, (int, float))} if isinstance(plain, dict) else {}

    world, env = knobs("Global0"), knobs("Env0")
    voices = [int(knobs(f"Oscillator{k}").get("kParamUnison", 1)) for k in range(3)]
    fixed = {"polylimit": world.get("kParamPolyCount", 8), "a_osc1_param6": min(16, max(1, *voices)), "a_drift": 0.0}
    if world.get("kParamMonoToggle"):
        fixed["a_polymode"] = 1
        if world.get("kParamPortamentoTime", 0) > 0.004:
            fixed["a_portamento"] = float(np.log2(world["kParamPortamentoTime"]))
    known = {}
    for theirs, ours in (("Attack", "attack"), ("Decay", "decay"), ("Release", "release")):
        if env.get(f"kParam{theirs}"):
            known[f"a_env1_{ours}"] = float(np.log2(max(env[f"kParam{theirs}"], 0.004)))
    if "kParamSustain" in env:
        known["a_env1_sustain"] = env["kParamSustain"]
    return fixed, known


class Remake:
    def __init__(self, part: Part, number: int, ids: dict[str, int], work: Path, program: Path) -> None:
        self.part, self.number, self.work, self.program = part, number, work, program
        self.dry = bare(part.state)
        self.ids = ids
        self.far, self.settings, self.modern = 99.0, {}, False
        self.cycle: np.ndarray | None = None

    def serum(
        self, state: bytes, moves: list[tuple[int, float]] | None = None, notes: Any = None, seconds: float = 0
    ) -> Any:
        p = self.part
        task = {
            "do": "serum", "device": p.device, "state": base64.b64encode(state).decode(), "moves": moves or [], "tempo": p.tempo,
            "beat": p.start + LEAD * 4, "notes": notes or p.notes, "frames": int(seconds * RATE) or p.frames,
        }  # fmt: skip
        return ask(task, self.work)

    def look(self) -> bool:
        """Serum's own sound, how far it is from itself, and one cycle of its oscillators."""
        self.sound = self.serum(self.dry)
        if self.sound is None or np.abs(self.sound).max() < 1e-4:
            print("    no sound without its effects")
            return False
        self.serum_s = float((self.work / "answer.s").read_text())
        again = self.serum(self.dry)
        self.goal = sf.heard(self.sound)
        full = self.serum(self.part.state) if effects_of(self.part.state) else self.sound
        self.effects = sf.apart(sf.heard(full), self.goal) if full is not None else 9.0
        self.itself = sf.apart(self.goal, sf.heard(again)) if again is not None else 0.0
        still = [(self.ids[n], 0.0) for n in ("A Unison", "B Unison", "C Unison", "Filter 1 On", "Filter 2 On", "Noise Enable") if n in self.ids]  # fmt: skip
        pitch = float(sorted(n[0] for n in self.part.notes)[len(self.part.notes) // 2])
        long = [[pitch, 0.0, 2.9 * self.part.tempo / 60, 100.0]]
        share = 0.0
        for state in (bare(self.part.state, still=True), self.dry):  # without its modulations; some are silent so
            held = self.serum(state, still, long, 2.8)
            if held is not None and np.abs(held).max() > 1e-4:
                self.cycle, off, share = sf.cycle_of(held, pitch)
                if share > 0.5:
                    break
        self.fixed, self.known = told(self.part.state)
        if self.cycle is not None and share > 0.3:
            whole = round(off / 12)
            self.fixed["a_osc1_octave"] = float(np.clip(whole, -3, 3))
            self.fixed["a_osc1_pitch"] = float(np.clip(off - 12 * whole, -7, 7))
        else:
            self.cycle = None
        print(
            f"    {len(self.part.notes)} notes, {self.part.frames / RATE:.0f} s, unison {self.fixed['a_osc1_param6']:.0f}; "
            f"Serum from itself {self.itself:.1f} dB a band, without its effects {self.effects:.1f}; one cycle explains {100 * share:.0f}% of a held note"
        )
        return True

    def search(self, tries: int, filters: list[str], modern: list[bool], go_on: bool = False) -> None:
        servants = sf.Servants(self.program, self.part.seconds(), self.part.frames / RATE, self.cycle, SERVANTS)
        try:
            for own in modern:
                if not own and self.cycle is None:
                    continue
                shape_ = {"a_osc1_type": 8.0} if own else {"a_osc1_type": 2.0, "table1": 1.0}
                for name in filters:
                    fixed = {**shape_, **self.fixed, "a_filter1_type": sf.FILTERS[name]}
                    far, found = sf.fit(self.goal, servants, fixed, self.known, tries, modern=own, begin=self.settings if go_on else None)  # fmt: skip
                    if far < self.far:
                        self.far, self.settings, self.modern, self.filter = far, found, own, name
            (self.surge, self.surge_s), (other, _s) = servants.play([self.settings, {**self.settings, "seed": 5}])
            self.surge_itself = sf.apart(sf.heard(self.surge), sf.heard(other))
        finally:
            servants.close()

    def say(self) -> str:
        whose = "Surge's own saw and pulse" if self.modern else "the copied cycle"
        long = self.part.frames / RATE
        return (
            f"{self.far:.1f} dB a band from Serum (Serum is {self.itself:.1f} from itself, Surge {self.surge_itself:.1f}), {whose}, filter {self.filter}; "
            f"Serum {long / self.serum_s:.0f} and Surge {long / self.surge_s:.0f} times real time"
        )


# ---- the round --------------------------------------------------------------------------------------------------------


def through(remake: Remake, sound: np.ndarray, devices: list[Any]) -> np.ndarray | None:
    p = remake.part
    if not devices:
        return sound
    np.save(remake.work / "sound.npy", sound)
    return ask(
        {"do": "after", "sound": str(remake.work / "sound.npy"), "devices": devices, "blobs": str(p.project.dir / "blobs"),
         "frames": p.frames, "tempo": p.tempo, "beat": p.start + LEAD * 4}, remake.work,
    )  # fmt: skip


def as_loud(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Both equally loud, the higher peak at -3 dB."""
    b = b * 10 ** ((sf.loudness(a) - sf.loudness(b)) / 20)
    top = 10 ** (-3 / 20) / max(np.abs(a).max(), np.abs(b).max(), 1e-9)
    return a * top, b * top


def make(remake: Remake) -> None:
    import soundfile as sound_file

    from zpkt.app import rounds

    p, first = remake.part, round(LEAD * 60 / remake.part.tempo * RATE)
    can = [d for d in p.after if d["kind"] in ("vst2", "vst3", "au") or d.get("native") is not None]
    can = [{k: v for k, v in d.items() if k not in ("moves", "switch", "key")} for d in can if not d.get("key")]
    pair = [through(remake, x, can) for x in (remake.sound, remake.surge)]
    if pair[0] is None or pair[1] is None:
        print("the track's devices did not play, so both are heard without them")
        can, pair = [], [remake.sound, remake.surge]
    serum, surge = as_loud(*(x[:, first:] for x in pair))  # type: ignore[index]
    print(
        f"through {len(can)} of the track's {len(p.after)} devices; equally loud: "
        f"{sf.loudness(serum):.1f} and {sf.loudness(surge):.1f} dB; {sf.apart(sf.heard(serum), sf.heard(surge)):.1f} dB a band apart"
    )
    on = the_set()
    which = ["Serum 2", "Surge XT"]
    random.shuffle(which)
    dry = effects_of(p.state)
    line = f"{p.track['name']}, bars {p.bar + 1} to {p.bar + BARS} of {p.project.data['name']}"
    says = {
        "Serum 2": f"Serum 2, your patch on {line}",
        "Surge XT": f"Surge XT, made to sound like your Serum 2 patch on {line}",
    }
    # The question goes to the phone as a notification, so it names no track and no song.
    asked = "One is a Serum 2 patch of yours, the other a Surge XT remake of it. Which do you like better?"
    made = rounds.create(on, {
        "question": asked + (" Both play without the patch's own effects." if dry else ""),
        "bars": [p.bar + 1, p.bar + BARS],
        "versions": {key: {"reveal": says[what]} for key, what in zip("AB", which, strict=True)},
    })  # fmt: skip
    how = {
        "Serum 2": {"synth": "Serum 2"},
        "Surge XT": {"synth": "Surge XT", "settings": remake.settings, "far_db": round(remake.far, 2),
                     "cycle": [] if remake.cycle is None or remake.modern else [round(float(v), 5) for v in remake.cycle]},
    }  # fmt: skip
    for key, what in zip("AB", which, strict=True):
        file = remake.work / f"{key}.wav"
        sound_file.write(str(file), (serum if what == "Serum 2" else surge).T, RATE, subtype="PCM_24")
        rounds.take_file(on, made["n"], key, {"mix": file}, how[what])
    rounds.make_ready(on, made["n"]).join(timeout=10)
    print(f"round {made['n']} is ready on the /rounds/ page, in the set that the app is on")
    (remake.work / "round.txt").write_text(made["folder"])


def effects_of(state: bytes) -> bool:
    from song_serum import effects

    from zpkt.ableton_live.serum2 import state as st

    return bool(effects(st.decode(state).data))


def main() -> None:
    if sys.argv[1:2] == ["one"]:
        one()
        return
    program, work = Path(sys.argv[1]), Path(sys.argv[2])
    began = time.perf_counter()
    ask({"do": "ids"}, work)
    ids = json.loads((work / "answer.npy").read_text())
    looked = []
    for k, part in enumerate(parts()):
        if time.perf_counter() - began > LATE:
            print("no time to try the other patches")
            break
        print(f"patch {k + 1}, after {time.perf_counter() - began:.0f} s", flush=True)
        try:
            remake = Remake(part, k + 1, ids, work, program)
            if remake.look():
                remake.search(QUICK, ["LP 24"], [False, True])
                print(f"    first try: {remake.say()}", flush=True)
                looked.append(remake)
        except Exception as exc:
            print(f"    could not be tried: {type(exc).__name__}")
    if not looked:
        sys.exit("no patch could be tried, so there is no round")
    # Nearest, beyond what Serum is from itself; and rather a patch that is still itself without its effects.
    best = min(looked, key=lambda r: r.far - r.itself + 0.5 * max(0.0, r.effects - r.itself))
    print(f"patch {best.number} is the nearest; the long search, after {time.perf_counter() - began:.0f} s", flush=True)
    best.search(MIDDLE, FILTERS, [best.modern])
    best.search(LONG, [best.filter], [best.modern], go_on=True)
    print(f"    {best.say()}")
    make(best)
    print(f"all done after {time.perf_counter() - began:.0f} s")


if __name__ == "__main__":
    main()
