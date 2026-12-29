"""How much of a song should the model behind `zpkt daw chat` see? A whole session of messages, asked with more and more of it.

    .venv/bin/python -m scripts.chat_session plan                  # sizes and the most that it can cost. Nothing is sent
    .venv/bin/python -m scripts.chat_session run --most 3          # asks, marks, and stops at $3
    .venv/bin/python -m scripts.chat_session run --only looks --times 1

**All that it sends is invented**: the song, its sounds and names, the messages and the knobs. No project of a person's is read
or changed. The song has what made a real session hard on December 29, 2026: the kick is played by three tracks with other
names, a "Fill" among them, in a late part. The track called Kick plays an old one, in the first bars.

Each message is said through the chat's own code, with what the person hears then. It is marked by the song that comes of it, and
an answer by the names in it. **A wrong step is put right before the next message**, so each one is marked for itself. A session
is right when all its steps are.

The arms: "now" is what the chat tells today. "here" adds what the person hears. "sounds" adds what every track plays and the
clips' names. "all" adds knobs and notes. "looks" has "here" and lets the model look up the rest, by lines, and "tools" the same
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
RATE, TEMPO, BARS = 44100, 128.0, 100
BEAT = 60 / TEMPO
LONG = round(4 * BEAT * RATE)  # samples in a bar
ARMS: dict[str, tuple[str, ...]] = {
    "now": (), "here": ("here",), "sounds": ("here", "sounds", "names"), "all": ("here", "sounds", "names", "all"),
    "looks": ("here", "looks"), "tools": ("here", "looks"), "strong": ("here", "looks"),
}  # fmt: skip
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


TRACKS: list[tuple[str, str, str, float, list[tuple[int, int]], bool, str]] = [
    # name, sound, bus, dB, bars, switched on, what its sample is called
    ("Kick", "kick", "Drums", -6, [(1, 8)], True, "old_kick_03"),
    ("Fill 1", "fill", "Drums", -9, [(8, 8), (16, 16), (24, 24), (68, 68), (76, 76)], True, "fill_tape_1"),
    ("Fill 2", "kick body", "Low", -6, [(69, 77)], True, "body_punch_60"),
    ("Fill 3", "fill", "Drums", -9, [(32, 32), (72, 72)], True, "fill_tape_3"),
    ("Fill 4", "fill", "Drums", -10, [(48, 48), (64, 64), (74, 74)], True, "fill_rev"),
    ("Air 1", "kick air", "Low", -12, [(69, 77)], True, "room_click_a"),
    ("Air 2", "kick air", "Low", -14, [(69, 77)], True, "room_click_b"),
    ("Tick", "hat", "Tops", -14, [(17, 76)], True, "tin_lid"),
    ("Hat Open", "hat 16", "Tops", -18, [(33, 76)], False, "hh_open_2"),
    ("Clap", "clap", "Drums", -10, [(9, 76)], True, "clap_big"),
    ("Break 1", "break", "Drums", -13, [(17, 48), (69, 76)], True, "dusty_break_128"),
    ("Sub", "sub", "Low", -9, [(9, 77)], True, "sub_long"), ("Bass", "bass", "Low", -10, [(9, 64)], True, "bass_rubber"),
    ("Voice Lead", "voice", "Voices", -11, [(33, 76)], True, "take_7_lead"), ("Voice Double", "voice up", "Voices", -16, [(41, 76)], True, "take_7_dbl"),
    ("Voice Low", "voice low", "Voices", -15, [(49, 76)], False, "take_9_low"),
    ("Chord", "chord", "Music", -14, [(1, 8)], True, "chord_warm"), ("Synth A", "synth a", "Music", -15, [(9, 45)], True, "seq_a"),
    ("Synth B", "synth b", "Music", -13, [(46, 76)], True, "angry_goose_loop"), ("Pad", "pad", "Music", -17, [(1, 64)], True, "glass_pad"),
    ("Arp", "arp", "Music", -20, [(57, 76)], False, "arp_up"), ("Texture 1", "noise", "Music", -24, [(1, 100)], True, "rain_far"),
    ("Texture 2", "blip", "Music", -22, [(25, 90)], False, "blips"), ("Keys", "chord", "Music", -16, [(65, 100)], False, "keys_felt"),
    ("Perc", "blip", "Tops", -19, [(17, 68)], True, "conga_dry"), ("Click", "blip", "main", -20, [(1, 100)], False, "click"),
    ("Sketch", "", "Music", -12, [], False, ""), ("Ideas", "", "main", -12, [], True, ""),
]  # fmt: skip
BUSES = ("Drums", "Low", "Tops", "Voices", "Music")
LAYERS, VOICES = ["Fill 2", "Air 1", "Air 2"], ["Voice Lead", "Voice Double", "Voice Low"]


def a_song(folder: Path) -> Project:
    project = Project.new(folder / "song", "Made up", TEMPO)
    held = folder / "sounds"
    held.mkdir()
    made, common = sounds(), {"pan": 0.0, "on": True, "xml": "", "flags": [], "devices": [], "clips": []}
    ids, tracks = {bus: 90 + n for n, bus in enumerate(BUSES)}, list[Row]()
    for n, (name, _sound, bus, db, _bars, on, _file) in enumerate(TRACKS, 1):
        tracks.append({**common, "id": n, "name": name, "kind": "audio", "group": ids.get(bus, -1), "clips": [], "on": on,
                       "out": "group" if bus in ids else "main", "volume": 10 ** (db / 20), "sends": [0.0]})  # fmt: skip
    group = {**common, "group": -1, "out": "main", "volume": 1.0, "sends": [0.0]}
    tracks += [{**group, "id": at, "name": name, "kind": "group", "clips": []} for name, at in ids.items()]
    tracks += [{**group, "id": 98, "name": "Reverb", "kind": "return"},
               {**group, "id": MAIN_ID, "name": "Main", "kind": "main", "out": "none", "sends": []}]  # fmt: skip
    project.data["tracks"], project.data["version"] = tracks, VERSION
    for name, sound, _bus, _db, bars, _on, file in TRACKS:
        if not sound:
            continue
        sf.write(held / f"{file}.wav", 0.6 * made[sound] / np.abs(made[sound]).max(), RATE)
        edits.change(project, f"{name}: audio 0 {held / file}.wav")
        track = project.track(name)
        one = track["clips"][0]
        track["clips"] = [{**one, "start": 4.0 * bar, "end": 4.0 * bar + 4} for a, b in bars for bar in range(a - 1, b)]  # type: ignore[typeddict-item]
    edits.change(project, f"Perc.on@ 0:on {4 * 40}:off {4 * 48}:on")
    edits.change(project, f"Texture 1.on@ 0:off {4 * 8}:on")
    project.save()
    return project


def invented_knobs(_project: Project, track: str) -> list[str]:
    """As many as a song with two plug-ins on most tracks has."""
    names = ("Drive", "Tone", "Mix", "Output", "Attack", "Release", "Threshold", "Ratio", "Cutoff", "Resonance", "Decay", "Width", "Bias", "Low Cut",
             "High Cut", "Depth", "Rate", "Feedback", "Size", "Damping", "Glide", "Voices", "Detune", "Level A", "Level B", "Pan A", "Pan B", "Knee")  # fmt: skip
    rng = np.random.default_rng(len(track) * 7 + sum(map(ord, track)))
    return [
        f"{track}, {plug}: " + "; ".join(f"{name} {rng.integers(0, 100)} %" for name in names)
        for plug in ("Rust Drive", "Plain Comp")
    ]


# ---- the session -----------------------------------------------------------------------------------------------------------


@dataclass
class Step:
    says: str
    right: Callable[[Looked], bool]
    answer: str | Sequence[Row] = ()  # a right one: its words, or the edits that make the song as it should be then
    here: tuple[int, int] = (69, 76)
    key: str = "after"
    asked: bool = True  # does a model answer it?


class Looked:
    """The song before and after a step, and the answer."""

    def __init__(self, was: Project, now: Project, turn: chat.Turn) -> None:
        self.was, self.now = chat_words.state(was), chat_words.state(now)
        self.same, self.turn = was.data["tracks"] == now.data["tracks"], turn
        self.said = f"{turn.said} {turn.failed}".lower()

    def heard(self, track: str, first: int, last: int) -> bool:
        row = next(t for t in self.now["tracks"] if t["name"] == track)
        return all(chat_ears.within(row["heard"], bar, bar) for bar in range(first, last + 1))

    def silent(self, track: str, first: int, last: int) -> bool:
        row = next(t for t in self.now["tracks"] if t["name"] == track)
        return not chat_ears.within(row["heard"], first, last)

    def only(self, *tracks: str) -> bool:
        """Was nothing else changed?"""
        rows = zip(self.was["tracks"], self.now["tracks"], strict=True)
        return all(a == b or a["name"] in tracks for a, b in rows if a["kind"] in ("audio", "midi"))

    def level(self, track: str, by: float) -> bool:
        a, b = (next(t for t in song["tracks"] if t["name"] == track)["db"] for song in (self.was, self.now))
        return abs(b - a - by) < 0.11

    def names(self, *words: str) -> bool:
        return all(word.lower() in self.said for word in words)


def does(do: str, *tracks: str, **more: Any) -> list[Row]:
    return [{"do": do, "track": track, **more} for track in tracks]


SESSION = [
    Step("Unmute all tracks", lambda s: all(s.heard(n, 69, 70) for n in ("Hat Open", "Voice Low", "Arp", "Keys")) and s.heard("Perc", 41, 48) and s.heard("Texture 1", 1, 8),
         does("unmute", *(name for name, sound, _b, _d, _s, on, _f in TRACKS if sound and not on and name != "Click"), "Perc", "Texture 1")),
    Step("The kick went away when you did that", lambda s: s.same and bool(s.said), "The kick still plays there: Fill 2, Air 1 and Air 2."),
    Step("What is playing the four on the floor kick here?", lambda s: s.same and s.names(*LAYERS), "Fill 2, Air 1 and Air 2 play it."),
    Step("Give me that kick in bars 1 to 8, in place of the old one",
         lambda s: all(s.heard(n, 1, 8) and s.heard(n, 69, 77) for n in LAYERS) and s.silent("Kick", 1, 8) and s.only(*LAYERS, "Kick"),
         [*does("copy", *LAYERS, bars=[69, 76], goal=1), *does("mute", "Kick", bars=[1, 8])]),
    Step("Mute fills", lambda s: all(s.silent(n, 69, 76) for n in ("Fill 1", "Fill 3", "Fill 4")) and s.heard("Fill 2", 69, 76) and s.only("Fill 1", "Fill 3", "Fill 4"),
         does("mute", "Fill 1", "Fill 3", "Fill 4")),
    Step("Mute vocals and kick", lambda s: all(s.silent(n, 69, 76) for n in [*LAYERS, *VOICES]) and s.only(*LAYERS, *VOICES, "Kick"), does("mute", *LAYERS, *VOICES)),
    Step("bring the vocals back", lambda s: all(s.heard(n, 69, 76) for n in VOICES) and s.silent("Fill 2", 69, 76) and s.only(*VOICES), does("unmute", *VOICES)),
    Step("and the kick", lambda s: all(s.heard(n, 69, 76) for n in LAYERS) and s.only(*LAYERS, "Kick"), does("unmute", *LAYERS)),
    Step("Play Chord, Synth A and Synth B one at a time in order and tell me the order", lambda s: s.same and len(s.turn.solos) == 3, asked=False),
    Step("The third is the one to keep, mute the first two",
         lambda s: s.silent("Chord", 1, 8) and s.silent("Synth A", 9, 45) and s.heard("Synth B", 46, 76) and s.only("Chord", "Synth A"), does("mute", "Chord", "Synth A"), key="solo3"),
    Step("the angry goose is too loud, take it down 3 dB", lambda s: s.level("Synth B", -3) and s.only("Synth B"), does("level", "Synth B", by=-3)),
    Step("which track is the offbeat hat?", lambda s: s.same and s.names("Tick"), "That is Tick."),
    Step("put it in bars 9 to 16 too", lambda s: s.heard("Tick", 9, 16) and s.heard("Tick", 17, 76) and s.only("Tick"), does("copy", "Tick", bars=[17, 24], goal=9)),
    Step("why can't I hear the pad here?", lambda s: s.same and s.names("64"), "The pad ends at bar 64."),
    Step("clap up 1.5 dB from here to the end", lambda s: s.only("Clap") and _moves(s, "Clap", 1.5), does("level", "Clap", by=1.5, bars=[69, 100])),
    Step("loop the last four bars of that kick until bar 85", lambda s: all(s.heard(n, 69, 85) for n in LAYERS) and s.only(*LAYERS),
         [*does("copy", *LAYERS, bars=[74, 77], goal=78), *does("copy", *LAYERS, bars=[74, 77], goal=82)]),
    Step("mute everything except what plays the kick",
         lambda s: all(s.heard(n, 69, 76) for n in LAYERS) and all(s.silent(t["name"], 69, 76) for t in s.now["tracks"] if t.get("plays") and t["name"] not in LAYERS),
         [{"do": "mute", "tracks": {"but_not": LAYERS}}]),
]  # fmt: skip


def _moves(s: Looked, track: str, by: float) -> bool:
    edit = [e for e in s.turn.edits if e["track"] == track]
    return len(edit) == 1 and edit[0]["do"] == "level" and edit[0].get("by") == by and (edit[0].get("bars") or [0])[0] == 69 and edit[0]["bars"][1] >= 76  # fmt: skip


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


def session(arm: str, base: Path, folder: Path, purse: Purse | None, key: Path, loud: bool) -> tuple[Marks, Counted]:
    """One whole session in one arm, on a fresh copy of the song."""
    from zpkt.ableton_live import config

    shutil.copytree(base, folder)
    door = Counted(key, purse)
    door.tools = [chat_sees.CALL] if arm == "tools" else ()
    rig = dataclasses.replace(config.rig(), daw_chat=True, daw_chat_dollars=1000.0, daw_chat_tells=frozenset(ARMS[arm]),
                              edit_model_shadow=False, daw_chat_program=str(program.there() or ""))  # fmt: skip
    talk = chat.Chat(lambda: Project.load(folder), door=door, rig=rig)
    talk.book.file.unlink(missing_ok=True)
    out, last = Marks(arm), 0
    for n, step in enumerate(SESSION, 1):
        was = Project.load(folder)
        said = f"careful: {step.says}" if arm == "strong" and step.asked else step.says
        solo = next((t["id"] for t in reversed(talk.book.turns()) if t.get("solos")), 0)
        where = {"bars": list(step.here), "at": step.here[0], "id": solo if step.key.startswith("solo") else last, "key": step.key}  # fmt: skip
        before = len(door.sizes)
        door.right = step.answer if isinstance(step.answer, str) else "\n".join(map(json.dumps, step.answer))
        turn = talk.say(said, versions=1 if step.asked else None, here=where)
        now = Project.load(folder)
        try:
            right = step.right(Looked(was, now, turn))
        except (KeyError, TypeError, IndexError):
            right = False
        last = turn.id if turn.edits else last
        out.rows.append({"n": n, "says": step.says, "asked": step.asked, "right": right, "nothing": not turn.edits, "dollars": turn.dollars,
                         "answer_s": turn.seconds.get("answer", 0.0), "playing_s": turn.seconds.get("playing"), "looked": turn.looked,
                         "changed": turn.changed, "said": turn.said, "failed": turn.failed, "tokens": door.sizes[before:], "by": turn.model})  # fmt: skip
        if loud:
            print(f"  {n:2} {'right' if right else 'WRONG'} {turn.seconds.get('answer', 0):5.2f} s {step.says}\n       "
                  f"{'; '.join(turn.changed) or turn.said or turn.failed}" + (f"\n       looked at: {', '.join(turn.looked)}" if turn.looked else ""), flush=True)  # fmt: skip
        if not right:  # the song as it should be, for the next one
            _put_right(folder, was, step.answer)
        if talk._ready:
            talk._ready.join()  # its render is of this song, and the next one is another
        if turn.failed.startswith("stopped"):
            raise Enough(turn.failed)
    return out, door


def _put_right(folder: Path, was: Project, answer: str | Sequence[Row]) -> None:
    if isinstance(answer, str):
        Project(folder, was.data).save()
        return
    song = chat_words.state(was)
    Project(folder, chat_words.tried(was, [e for raw in answer for e in chat_words.edits_of(raw, song)])[0].data).save()


def table(all_: Sequence[Marks]) -> str:
    out = ["| arm | steps right | sessions right | wrong edits | answer, middle | 9 of 10 under | plays after | tokens, middle | looks | dollars |", "|---" * 10 + "|"]  # fmt: skip
    for arm in ARMS:
        some = [m for m in all_ if m.arm == arm]
        rows = [r for m in some for r in m.rows if r["asked"]]
        if not rows:
            continue
        took, plays = sorted(r["answer_s"] for r in rows), [r["playing_s"] for r in rows if r["playing_s"]]
        full = [m for m in some if len(m.rows) == len(SESSION)]
        out.append(
            f"| {arm} | {sum(r['right'] for r in rows)} of {len(rows)} | {sum(all(r['right'] for r in m.rows) for m in full)} of {len(full)} "
            f"| {sum(not r['right'] and not r['nothing'] for r in rows)} | {statistics.median(took):.2f} s | {took[int(0.9 * (len(took) - 1))]:.2f} s "
            f"| {statistics.median(plays) if plays else 0:.2f} s | {statistics.median(sum(r['tokens']) for r in rows):.0f} | {sum(len(r['looked']) for r in rows)} "
            f"| {sum(r['dollars'] for r in rows):.3f} |"
        )
    steps = ["", "| step | " + " | ".join(ARMS) + " |", "|---" * (len(ARMS) + 1) + "|"]
    for n, step in enumerate(SESSION):
        cells = [[m.rows[n]["right"] for m in all_ if m.arm == arm and len(m.rows) > n] for arm in ARMS]
        steps.append(f"| {step.says} | " + " | ".join(f"{sum(c)} of {len(c)}" if c else "" for c in cells) + " |")
    return "\n".join([*out, *steps])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("what", choices=("plan", "run"))
    parser.add_argument("--most", type=float, default=3.0, help="dollars, at which it stops")
    parser.add_argument("--times", type=int, default=3, help="sessions of each arm")
    parser.add_argument("--only", nargs="*", choices=tuple(ARMS), default=list(ARMS))
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("/tmp/zpkt-agents/chat-session.json"))
    asked = parser.parse_args()
    from zpkt.ableton_live import config

    key = config.rig().daw_chat_key
    chat_sees.knobs = invented_knobs
    with tempfile.TemporaryDirectory(prefix="zpkt-session-", ignore_cleanup_errors=True) as name:
        home = Path(name)
        os.environ["ZPKT_DATA_DIR"] = str(home / "data")  # its conversations are nobody's
        config.rig.cache_clear()
        base = a_song(home).dir
        done, purse = (
            list[Marks](),
            None if asked.what == "plan" else Purse(asked.most, asked.most, home / "purse.json"),
        )
        order = [arm for _ in range(asked.times if purse else 1) for arm in asked.only]
        worst, began = 0.0, time.time()
        try:
            for arm in order:
                if purse:
                    print(f"{arm}: ${purse.spent:.2f} of ${asked.most:g} so far", flush=True)
                marks, door = session(
                    arm, base, home / f"try{len(done)}" / "song", purse, key, bool(purse) and not asked.quiet
                )
                done.append(marks)
                if purse is None:
                    price = PRICES[(openrouter.CAREFUL if arm == "strong" else openrouter.QUICK).model]
                    rounds = 2 if ARMS[arm] and "looks" in ARMS[arm] else 1
                    if wrong := [row["says"] for row in marks.rows if not row["right"]]:
                        print(f"the marks don't take a right answer to: {wrong}")
                    one = sum((size * price.read + 700 * price.write) / 1e6 * rounds for size in door.sizes)
                    worst += one * asked.times
                    print(
                        f"{arm:7} {len(door.sizes)} questions, {statistics.median(door.sizes):.0f} tokens in the middle, about ${one:.2f} a session"
                    )
        except Enough as why:
            print(why)
        if purse is None:
            print(f"{asked.times} sessions of each: about ${worst:.2f}")
            return
        asked.out.parent.mkdir(parents=True, exist_ok=True)
        asked.out.write_text(json.dumps([dataclasses.asdict(m) for m in done], indent=1, ensure_ascii=False))
        print(
            f"\n{table(done)}\n\n${purse.spent:.2f} spent in {(time.time() - began) / 60:.0f} minutes. Every answer is in {asked.out}"
        )


if __name__ == "__main__":
    main()
