"""Does the model behind `zpkt daw chat` get the newer kinds of edits right (zpkt.daw.chat_kinds)? It costs about 2 cents.

    .venv/bin/python -m scripts.try_chat_kinds plan           # what it would ask. Nothing is sent
    .venv/bin/python -m scripts.try_chat_kinds run --most 0.10 [--times 2]

It asks through the chat's own code, so the words are those that a person's message gets. **All that it sends is invented**: the
song is the one of scripts/data/agent_asks.json, and the messages are below. No project of a person's is read or changed, and
nothing is rendered. An answer is right when it makes the same song as the edit lines that stand beside the message.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zpkt.daw import chat, chat_words, edits, openrouter, orders
from zpkt.daw.model import VERSION, Project

DROP = "the drop is bars 41 to 72, the break is bars 73 to 88 and the second drop is bars 97 to 128"


@dataclass
class Case:
    says: str
    want: tuple[str, ...] | list[tuple[str, ...]]  # edit lines, or several ways that are all right
    before: str = ""  # said long ago


def whole(track: str, *spans: tuple[int, int]) -> tuple[str, ...]:
    return tuple(f"{track}: copy {(a - 1) * 4} {b * 4} to {(c - 1) * 4} until {d * 4}" for a, b, c, d in spans)


CASES = [
    Case("Repeat the kick of bars 69 to 72 through the whole song", ("Kick: copy 272 288 to 0 until 576",)),
    Case("loop bars 41 to 48 of the acid until bar 96", [("Acid: copy 160 192 to 192 until 384",), ("Acid: copy 160 192 to 160 until 384",)]),
    Case("the conga should go on through the break, use its bars 65 to 72", ("Conga: copy 256 288 to 288 until 352",), DROP),
    Case("bring the lead back until bar 80, same as bars 41 to 48", [("Lead: copy 160 192 to 160 until 320",), ("Lead: copy 160 192 to 288 until 320",)]),
    Case("let the lead octave play what the lead plays, in the drop", ("Lead: copy 160 288 to 160 until 288 on Lead Octave",), DROP),
    Case("Copy the clap from bars 41 to 48 over bars 73 to 88", ("Clap: copy 160 192 to 288 until 352",)),
    Case("use the kick top in place of the kick for the whole song, same pattern", [("Kick: copy 0 576 to 0 until 576 on Kick Top",), ("Kick: copy 0 576 to 0 until 576 on Kick Top", "Kick.on=false")]),
    Case("repeat bars 57 to 64 of the hats until the end of the drop", [tuple(line for t in ("Hat Closed", "Hat Open", "Hat Pedal") for line in whole(t, (57, 64, 65, 72)))], DROP),
    Case("fill 1 every 8 bars in the second drop, it sits in bar 56", [tuple(f"Fill 1: copy 220 224 to {b}" for b in (412, 444, 476, 508))], DROP),
    Case("the whole second drop once more right after it ends, until bar 160", [], DROP),
    Case("extend the outro of the pad: loop its bars 129 to 136 to bar 160", ("Pad: copy 512 544 to 576 until 640",)),
    # and plain ones, where the parts are known by name
    Case("sub down 2 dB in the second drop", ("Sub.volume=-10dB",), DROP),
    Case("mute the pad and the drone in the break", ("Pad.on@ 0:on 288:off 352:on", "Drone.on@ 0:on 288:off 352:on"), DROP),
    Case("take the shaker out for the last 4 bars of the drop", [("Shaker: cut 272 288",), ("Shaker.on@ 0:on 272:off 288:on",)], DROP),
    Case("copy the piano from bars 73 to 80 to bar 105", ("Piano: copy 288 320 to 416",)),
    # and the tracks themselves (zpkt.daw.chat_tracks), which need `make rust`
    Case("rename Fill 1 to Snare fill, and call the drone Low drone", ('+names {"Fill 1":"Snare fill","Drone":"Low drone"}',)),
    Case("swap the names of Fill 1 and Fill 2", ('+names {"Fill 1":"Fill 2","Fill 2":"Fill 1"}',)),
    Case("delete the siren and glitch tracks", ('-tracks ["Siren","Glitch"]',)),
    Case("put all hats in a group called Hats, and turn that group down 2 dB", ("+group Hats", "Hat Closed.group=Hats", "Hat Open.group=Hats", "Hat Pedal.group=Hats", "Hats.volume=-2dB")),
    Case("take the siren out in bars 41 to 48", [("Siren: cut 160 192",), ("Siren.on@ 0:on 160:off 192:on",)]),
]  # fmt: skip


def look(project: Project, bars: int) -> list[Any]:
    """What a person would call the same song: which bars each track plays, its level and where it is switched on."""
    state = chat_words.state(project)
    return [(t["name"], t["heard"], t["db"], t["pan"], t["sends"], t.get("into")) for t in state["tracks"]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("what", choices=("plan", "run"))
    parser.add_argument("--most", type=float, default=0.05, help="dollars, at which it stops")
    parser.add_argument("--times", type=int, default=1)
    asked = parser.parse_args()
    from zpkt.ableton_live import config

    key = config.rig().daw_chat_key
    with tempfile.TemporaryDirectory() as folder:
        os.environ |= {"ZPKT_DATA_DIR": folder, "ZPKT_DAW_CHAT": "true", "ZPKT_EDIT_MODEL_SHADOW": "false"}
        config.rig.cache_clear()
        mix = json.loads((Path(__file__).parent / "data/agent_asks.json").read_text())["songs"]["Slate"]
        project = orders.song_of(mix)
        project.data["version"] = VERSION
        for track, row in zip(project.data["tracks"], mix["tracks"], strict=True):
            clip = next(iter(track["clips"]), None)
            track["clips"] = (
                [{**clip, "start": (a - 1) * 4.0, "end": b * 4.0} for a, b in row.get("plays") or []] if clip else []
            )  # type: ignore[typeddict-item]
        project.dir = Path(folder) / "song"
        project.dir.mkdir()
        project.save()
        spent, right, all_ = 0.0, 0, 0
        for case in CASES * asked.times:
            talk = chat.Chat(lambda: project, lambda *_: 1, openrouter.Door(key))
            talk.book.file.unlink(missing_ok=True)
            if case.before:
                talk.book.add(type="prompt", text=case.before)
            if asked.what == "plan":
                print(talk.question(case.says, project)[2][0][-1][1], "\n")
                continue
            if spent > asked.most:
                print("the money is spent")
                break
            turn, began = chat.Turn(case.says), time.perf_counter()
            needs = talk._needed(case.says, talk._state(project))
            try:
                minds = (openrouter.QUICK, openrouter.CAREFUL)
                made, _none = talk._answer(turn, talk.door, minds, project, needs, began, False)
                lines = chat_words.tried(project, made)[1]
            except openrouter.Failed as why:
                print(why)
                spent += why.dollars
                continue
            spent += turn.dollars
            ways = [case.want] if isinstance(case.want, tuple) else case.want
            got = look(edits.apply(project, lines), mix["bars"])
            fits = any(got == look(edits.apply(project, way), mix["bars"]) for way in ways)
            right, all_ = right + (fits and bool(ways)), all_ + bool(ways)
            mark = "look " if not ways else "right" if fits else "WRONG"
            print(f"{mark} {turn.seconds['answer']:.2f} s  {case.says}\n      {turn.changed or [chat_words.in_plain(e) for e in made]}")  # fmt: skip
            for name in ("said", "doubts", "left_out", "failed"):
                if value := getattr(turn, name):
                    print(f"      {name}: {value}")
            if "Sonnet" in turn.model:
                print(f"      by {turn.model}")
        if asked.what == "run":
            print(f"{right} of {all_} right, ${spent:.4f}")


if __name__ == "__main__":
    main()
