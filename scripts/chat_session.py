"""How much of a song should the model behind `zpkt daw chat` see? A whole session of messages, asked with more and more of it.

    .venv/bin/python -m scripts.chat_session plan                  # sizes and the most that it can cost. Nothing is sent
    .venv/bin/python -m scripts.chat_session run --most 3          # asks, marks, and stops at $3
    .venv/bin/python -m scripts.chat_session run --only looks --times 1

**All that it sends is invented**: the song, its sounds and names, the messages and the knobs. No project of a person's is read
or changed. The song is hard on purpose: three tracks with other names play one kick together, and the track called Kick plays
another one somewhere else. At the end the bus of that kick is
muted, and then the person asks for it.

Each message is said through the chat's own code, with what the person hears then. It is marked by the song that comes of it, and
an answer by the names in it. **A wrong step is put right before the next message**, so each one is marked for itself. A session
is right when all its steps are.

**A session is a file**, `scripts/data/chat_session.json`: the song, and steps with what is said, what the person hears, what must hold
after it (`wrong`), and a right answer, which `plan` gives in place of a model. So the plan tries the judge too. `edits` are made by hand before a step.

The arms: "now" is what the chat tells today. "here" adds what the person hears. "sounds" adds what every track plays and the
clips' names. "all" adds the knobs of two plug-ins a track, and "most" of eight. "looks" has "here" and lets the model look up the rest, by lines, and "tools" the same
by tool calls. "strong" is "looks" with the stronger model.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import statistics
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from scripts.agent_doors import Enough, Price, Purse

from zpkt import program
from zpkt.daw import chat, chat_ears, chat_sees, chat_words, edits, openrouter
from zpkt.daw.model import MAIN_ID, VERSION, Project

Row = dict[str, Any]
RATE, TEMPO = 44100, 124.0
ROOM = 2_000_000_000  # bytes of sounds that a session keeps
BEAT = 60 / TEMPO
LONG = round(4 * BEAT * RATE)  # samples in a bar
ARMS: dict[str, tuple[str, ...]] = {
    "now": (), "here": ("here",), "sounds": ("here", "sounds", "names"), "all": ("here", "sounds", "names", "all"),
    "most": ("here", "sounds", "names", "all"),
    "looks": ("here", "looks"), "tools": ("here", "looks"), "strong": ("here", "looks"),
}  # fmt: skip
ONCE = ("strong",)  # its session is run once, whatever `--times` says: it costs five times as much
PRICES = {openrouter.QUICK.model: Price(0.90, 3.65, 0.085), openrouter.CAREFUL.model: Price(2.0, 10.0, 0.10, 2.50)}


# ---- the song --------------------------------------------------------------------------------------------------------------


def _at(beats: Sequence[float], one: np.ndarray) -> np.ndarray:
    out = np.zeros(LONG + len(one))
    for beat in beats:
        first = round(beat * BEAT * RATE)
        out[first : first + len(one)] += one
    return out[:LONG]


def _tone(hz: float, long: float, falls: float = 0.0, drop: float = 0.0) -> np.ndarray:
    t = np.arange(round(long * RATE)) / RATE
    return np.sin(2 * np.pi * (hz * t + drop / 30 * (1 - np.exp(-30 * t)))) * np.exp(-falls * t)


def _noise(long: float, falls: float, high: bool, seed: int = 1) -> np.ndarray:
    raw = np.random.default_rng(seed).standard_normal(round(long * RATE))
    raw = np.diff(raw, prepend=0.0) if high else raw
    return 0.3 * raw * np.exp(-falls * np.arange(len(raw)) / RATE)


def _chord(*hz: float) -> np.ndarray:
    t = np.arange(LONG) / RATE  # it has to go round without a click, so each tone fits the bar
    return sum(np.sin(2 * np.pi * round(f * LONG / RATE) * RATE / LONG * t) for f in hz) / len(hz)


def sounds() -> dict[str, np.ndarray]:
    four, off = (0, 1, 2, 3), (0.5, 1.5, 2.5, 3.5)

    def voice(f: float) -> np.ndarray:
        return _at((0.5, 1.75, 3.0), _tone(f, 0.35, 3) + 0.5 * _tone(2 * f, 0.35, 3) + 0.3 * _tone(3 * f, 0.35, 4))

    return {
        "kick": _at(four, _tone(50, 0.25, 12, 120)), "kick body": _at(four, _tone(55, 0.3, 9, 60)), "kick air": _at(four, 0.5 * _tone(90, 0.12, 30, 300)),
        "hat": _at(off, _noise(0.05, 80, True)), "hat 16": _at([n / 4 for n in range(16)], 0.6 * _noise(0.03, 120, True)),
        "clap": _at((1, 3), _noise(0.15, 25, False)), "fill": _at((2.5, 2.75, 3, 3.25, 3.5), _noise(0.08, 40, False, 2)),
        "break": _at((0, 0.75, 1, 2.25, 2.5, 3), _noise(0.12, 25, False, 3) + 0.5 * _tone(70, 0.12, 20)[: round(0.12 * RATE)]),
        "bass": _at(off, _tone(65, 0.2, 5)), "sub": _at((0, 2), _tone(45, 0.8, 1)), "voice": voice(220), "voice up": voice(330), "voice low": voice(110),
        "chord": _chord(220, 277, 330), "pad": _chord(165, 247, 330), "synth a": _at([n / 2 for n in range(8)], _tone(440, 0.15, 10)),
        "synth b": _at((0, 0.75, 1.5, 2.25, 3), _tone(660, 0.2, 8)), "arp": _at([n / 4 for n in range(16)], _tone(880, 0.08, 20)),
        "noise": 0.1 * _noise(4 * BEAT, 0, True, 5)[:LONG], "blip": _at((0, 3.5), _tone(1200, 0.05, 40)),
    }  # fmt: skip


def a_song(folder: Path, told: Row) -> Project:
    """The song of a session's file: {"name", "sound", "into", "db", "bars", "on", "file"} for each track, and edit lines."""
    project = Project.new(folder / "song", "Made up", told["tempo"])
    held, made = folder / "sounds", sounds()
    held.mkdir()
    common = {"pan": 0.0, "on": True, "xml": "", "flags": [], "devices": [], "clips": []}
    ids, tracks = {bus: 90 + n for n, bus in enumerate(told["buses"])}, list[Row]()
    for n, row in enumerate(told["tracks"], 1):
        tracks.append({**common, "id": n, "name": row["name"], "kind": "audio", "group": ids.get(row["into"], -1), "clips": [], "on": row["on"],
                       "out": "group" if row["into"] in ids else "main", "volume": 10 ** (row["db"] / 20), "sends": [0.0]})  # fmt: skip
    group = {**common, "group": -1, "out": "main", "volume": 1.0, "sends": [0.0]}
    tracks += [{**group, "id": at, "name": name, "kind": "group", "clips": []} for name, at in ids.items()]
    tracks += [{**group, "id": 98, "name": "Reverb", "kind": "return", "clips": []},
               {**group, "id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "sends": [], "clips": []}]  # fmt: skip
    project.data["tracks"], project.data["version"] = tracks, VERSION
    for row in told["tracks"]:
        if not row["sound"]:
            continue
        file = held / f"{row['file']}.wav"
        sf.write(file, 0.6 * made[row["sound"]] / np.abs(made[row["sound"]]).max(), RATE)
        edits.change(project, f"{row['name']}: audio 0 {file}")
        track = project.track(row["name"])
        one = track["clips"][0]
        track["clips"] = [
            {**one, "start": 4.0 * bar, "end": 4.0 * bar + 4} for a, b in row["bars"] for bar in range(a - 1, b)
        ]  # type: ignore[typeddict-item]
    for line in told["edits"]:
        edits.change(project, line)
    project.save()
    return project


NAMES = ["Drive", "Tone", "Mix", "Output", "Attack", "Release", "Threshold", "Ratio", "Cutoff", "Resonance", "Decay", "Width", "Bias", "LowCut", "HighCut", "Depth", "Rate", "Feedback", "Size", "Damping", "Glide", "Voices", "Detune", "LevelA", "LevelB", "PanA", "PanB", "Knee"]  # fmt: skip


def invented_knobs(plugs: int) -> Callable[[Project, str], list[str]]:
    """Knobs of so many plug-ins on each track."""

    def knobs(_project: Project, track: str) -> list[str]:
        rng = np.random.default_rng(sum(map(ord, track)))
        return [f"{track}, Plug {n}: " + "; ".join(f"{name} {rng.integers(0, 100)} %" for name in NAMES) for n in range(1, plugs + 1)]  # fmt: skip

    return knobs


# ---- the judge -------------------------------------------------------------------------------------------------------------


def wrong(must: Row, was: Project, now: Project, turn: chat.Turn) -> list[str]:
    """What doesn't hold after a step, [] when it is right. `must` has some of these, and all have to hold:

    heard, silent   [[track, first bar, last bar]]: it is heard in each of these bars, or in none
    only            [tracks]: no other track with clips is changed
    nothing_but     [tracks] with "in": [first, last]: no other track with clips is heard there
    level           {track: dB}: how much the fader changed
    edit            {"do", "track", "by", "from", "until"}: one edit like this, from that bar on, at least until the other
    no_edit         the song is as it was
    names           [words]: the answer has them
    says_something  there is an answer
    solos           [tracks]: they are offered alone
    """
    a, b = chat_words.state(was), chat_words.state(now)
    old, new = ({t["name"]: t for t in song["tracks"]} for song in (a, b))
    said, out = f"{turn.said} {turn.failed}".strip().lower(), list[str]()
    for name, first, last in must.get("heard", []):
        gone = [bar for bar in range(first, last + 1) if not chat_ears.within(new[name]["heard"], bar, bar)]
        out += [f"{name} isn't heard in bars {gone[0]} to {gone[-1]}"] if gone else []
    out += [
        f"{n} is heard in bars {x} to {y}"
        for n, x, y in must.get("silent", [])
        if chat_ears.within(new[n]["heard"], x, y)
    ]
    clips = [name for name, t in new.items() if t["kind"] in ("audio", "midi") and t.get("plays")]
    if "only" in must:
        out += [f"{name} is changed too" for name in clips if name not in must["only"] and old.get(name) != new[name]]
    if "nothing_but" in must:
        out += [f"{name} is still heard" for name in clips if name not in must["nothing_but"] and chat_ears.within(new[name]["heard"], *must["in"])]  # fmt: skip
    for name, by in must.get("level", {}).items():
        if abs(new[name]["db"] - old[name]["db"] - by) > 0.11:
            out.append(f"{name} went from {old[name]['db']} to {new[name]['db']} dB, and not by {by}")
    if want := must.get("edit"):
        some = [e for e in turn.edits if all(e.get(key) == want[key] for key in ("do", "track", "by") if key in want)]
        spans = [e.get("bars") or [1, b["bars"]] for e in some]
        if len(some) != 1 or spans[0][0] != want.get("from", 1) or spans[0][1] < want.get("until", 1):
            out.append(f"there is no such edit: {want}")
    out += ["the song is changed"] if must.get("no_edit") and was.data["tracks"] != now.data["tracks"] else []
    out += [f"the answer doesn't say {word}" for word in must.get("names", []) if word.lower() not in said]
    out += ["there is no answer"] if must.get("says_something") and not said else []
    out += ["these aren't offered alone"] if [row["name"] for row in turn.solos] != must.get("solos", []) else []
    return out


# ---- asking and marking --------------------------------------------------------------------------------------------------


class Counted(openrouter.Door):
    """The way out, with a purse. Each question is paid for ahead at the most that it can cost."""

    def __init__(self, key: Path, purse: Purse | None) -> None:
        super().__init__(key)
        self.purse, self.sizes = purse, list[int]()
        self.right = ""  # what is answered with no purse: a right answer, which also tries the marks

    def ask(self, minds: Any, rules: str, song: str, turns: Any) -> openrouter.Answer:
        size = sum(map(len, [rules, song, *(text for _who, text in turns)])) // 3 + 50
        self.sizes.append(size)
        if self.purse is None:
            return openrouter.Answer(self.right, "nobody", "here", 0.0, 0.0, 0.0)
        price = PRICES[minds[0].model]
        self.purse.ahead((size * price.read + 2500 * price.write) / 1e6)  # an answer of 2,500 tokens is a long one here
        try:
            got = super().ask(minds, rules, song, turns)
        except openrouter.Failed as why:
            self.purse.paid(why.dollars)
            raise
        self.purse.paid(got.dollars)
        return got


@dataclass
class Marks:
    arm: str
    rows: list[Row] = field(default_factory=list)


def session(
    arm: str, told: Row, base: Path, folder: Path, purse: Purse | None, key: Path, loud: bool
) -> tuple[Marks, Counted]:
    """One whole session in one arm, on a fresh copy of the song."""
    from zpkt.ableton_live import config

    shutil.copytree(base, folder)
    door = Counted(key, purse)
    chat_sees.knobs = invented_knobs(8 if arm == "most" else 2)
    door.tools = [chat_sees.CALL] if arm == "tools" else ()
    rig = dataclasses.replace(config.rig(), daw_chat=True, daw_chat_dollars=1000.0, daw_chat_tells=frozenset(ARMS[arm]),
                              edit_model_shadow=False, daw_chat_program=str(program.there() or ""))  # fmt: skip
    talk = chat.Chat(lambda: Project.load(folder), door=door, rig=rig)
    talk.book.file.unlink(missing_ok=True)
    out, last = Marks(arm), 0
    for n, step in enumerate(told["steps"], 1):
        was = Project.load(folder)
        for line in step.get("edits", []):
            edits.change(was, line)
        was.save()
        asked = "right" in step  # a model answers it
        said = f"careful: {step['say']}" if arm == "strong" and asked else step["say"]
        key, bars = step["here"]["key"], step["here"]["bars"]
        solo = next((t["id"] for t in reversed(talk.book.turns()) if t.get("solos")), 0)
        where = {"bars": bars, "at": bars[0], "id": solo if key.startswith("solo") else last, "key": key}
        before = len(door.sizes)
        answer = step.get("right", "")
        door.right = answer if isinstance(answer, str) else "\n".join(map(json.dumps, answer))
        turn = talk.say(said, versions=1 if asked else None, here=where)
        now = Project.load(folder)
        faults = wrong(step["must"], was, now, turn)
        last = turn.id if turn.edits else last
        out.rows.append({"n": n, "says": step["say"], "asked": asked, "wrong": faults, "nothing": not turn.edits, "dollars": turn.dollars,
                         "answer_s": turn.seconds.get("answer", 0.0), "playing_s": turn.seconds.get("playing"), "looked": turn.looked,
                         "changed": turn.changed, "said": turn.said, "failed": turn.failed, "tokens": door.sizes[before:], "by": turn.model})  # fmt: skip
        if loud:
            print(f"  {n:2} {'WRONG' if faults else 'right'} {turn.seconds.get('answer', 0):5.2f} s  {step['say']}")
            for line in ("; ".join(turn.changed), turn.said, turn.failed, f"looked at: {', '.join(turn.looked)}" * bool(turn.looked), f"WRONG: {'; '.join(faults)}" * bool(faults)):  # fmt: skip
                if line:
                    print(f"           {line}", flush=True)
        if faults:  # the song as it should be, for the next one
            _put_right(folder, was, answer)
        if talk._ready:
            talk._ready.join()  # its render is of this song, and the next one is another
        _make_room(folder)
        if turn.failed.startswith("stopped"):
            raise Enough(turn.failed)
    return out, door


def _make_room(folder: Path) -> None:
    """Drops old sounds of this copy of the song: each is 40 MB or more, and a session would leave 8 GB of them."""
    held = [file for part in ("renders", "cache") for file in (folder / part).rglob("*") if file.is_file()]
    kept = 0
    for file in sorted(held, key=lambda file: file.stat().st_mtime, reverse=True):
        kept += file.stat().st_size
        if kept > ROOM and file.suffix != ".sqlite":
            file.unlink()


def _put_right(folder: Path, was: Project, answer: str | Sequence[Row]) -> None:
    if isinstance(answer, str):
        Project(folder, was.data).save()
        return
    song = chat_words.state(was)
    Project(folder, chat_words.tried(was, [e for raw in answer for e in chat_words.edits_of(raw, song)])[0].data).save()


def table(all_: Sequence[Marks], told: Row) -> str:
    out = ["| arm | steps right | sessions right | wrong edits | answer, middle | 9 of 10 under | plays after | tokens, middle | looks | dollars |", "|---" * 10 + "|"]  # fmt: skip
    for arm in ARMS:
        some = [m for m in all_ if m.arm == arm]
        rows = [r for m in some for r in m.rows if r["asked"]]
        if not rows:
            continue
        took, plays = sorted(r["answer_s"] for r in rows), [r["playing_s"] for r in rows if r["playing_s"]]
        full = [m for m in some if len(m.rows) == len(told["steps"])]
        out.append(
            f"| {arm} | {sum(not r['wrong'] for r in rows)} of {len(rows)} | {sum(not any(r['wrong'] for r in m.rows) for m in full)} of {len(full)} "
            f"| {sum(bool(r['wrong']) and not r['nothing'] for r in rows)} | {statistics.median(took):.2f} s | {took[int(0.9 * (len(took) - 1))]:.2f} s "
            f"| {statistics.median(plays) if plays else 0:.2f} s | {statistics.median(sum(r['tokens']) for r in rows):.0f} | {sum(len(r['looked']) for r in rows)} "
            f"| {sum(r['dollars'] for r in rows):.3f} |"
        )
    steps = ["", "| step | " + " | ".join(ARMS) + " |", "|---" * (len(ARMS) + 1) + "|"]
    for n, step in enumerate(told["steps"]):
        cells = [[not m.rows[n]["wrong"] for m in all_ if m.arm == arm and len(m.rows) > n] for arm in ARMS]
        steps.append(f"| {step['say']} | " + " | ".join(f"{sum(c)} of {len(c)}" if c else "" for c in cells) + " |")
    return "\n".join([*out, *steps])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("what", choices=("plan", "run"))
    parser.add_argument("--most", type=float, default=3.0, help="dollars, at which it stops")
    parser.add_argument("--times", type=int, default=3, help="sessions of each arm")
    parser.add_argument("--only", nargs="*", choices=tuple(ARMS), default=list(ARMS))
    parser.add_argument("--session", type=Path, default=Path(__file__).parent / "data/chat_session.json")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("/tmp/zpkt-agents/chat-session.json"))
    asked = parser.parse_args()
    from zpkt.ableton_live import config

    key = config.rig().daw_chat_key
    told = json.loads(asked.session.read_text())
    chat_words.substitute.plugs = lambda project: [["Plug"] if t["kind"] == "audio" else [] for t in project.tracks]
    with tempfile.TemporaryDirectory(prefix="zpkt-session-", ignore_cleanup_errors=True) as name:
        home = Path(name)
        os.environ["ZPKT_DATA_DIR"] = str(home / "data")  # its conversations are nobody's
        config.rig.cache_clear()
        base = a_song(home, told).dir
        done, purse = (
            list[Marks](),
            None if asked.what == "plan" else Purse(asked.most, asked.most, home / "purse.json"),
        )
        order = [arm for n in range(asked.times if purse else 1) for arm in asked.only if n == 0 or arm not in ONCE]
        worst, began = 0.0, time.time()
        try:
            for arm in order:
                if purse:
                    print(f"{arm}: ${purse.spent:.2f} of ${asked.most:g} so far", flush=True)
                marks, door = session(
                    arm, told, base, home / f"try{len(done)}" / "song", purse, key, bool(purse) and not asked.quiet
                )
                done.append(marks)
                shutil.rmtree(home / f"try{len(done) - 1}", ignore_errors=True)
                if purse is None:
                    price = PRICES[(openrouter.CAREFUL if arm == "strong" else openrouter.QUICK).model]
                    rounds = 2 if ARMS[arm] and "looks" in ARMS[arm] else 1
                    if bad := [f"{row['says']}: {row['wrong']}" for row in marks.rows if row["wrong"]]:
                        print(f"the marks don't take a right answer to: {bad}")
                    one = sum((size * price.read + 700 * price.write) / 1e6 * rounds for size in door.sizes)
                    worst += one * (1 if arm in ONCE else asked.times)
                    print(
                        f"{arm:7} {len(door.sizes)} questions, {statistics.median(door.sizes):.0f} tokens in the middle, about ${one:.2f} a session"
                    )
        except Enough as why:
            print(why)
        if purse is None:
            print(f"{asked.times} sessions of each, and one of {ONCE[0]}: about ${worst:.2f}")
            return
        asked.out.parent.mkdir(parents=True, exist_ok=True)
        asked.out.write_text(json.dumps([dataclasses.asdict(m) for m in done], indent=1, ensure_ascii=False))
        print(
            f"\n{table(done, told)}\n\n${purse.spent:.2f} spent in {(time.time() - began) / 60:.0f} minutes. Every answer is in {asked.out}"
        )


if __name__ == "__main__":
    main()
