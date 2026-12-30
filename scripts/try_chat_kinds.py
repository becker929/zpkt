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
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from zpkt.daw import chat, chat_words, edits, openrouter, orders
from zpkt.daw.model import VERSION, Project

DROP = "the drop is bars 41 to 72, the break is bars 73 to 88 and the second drop is bars 97 to 128"


@dataclass
class Case:
    says: str
    want: tuple[Any, ...] | list[tuple[str, ...]]  # edit lines or whole edits, or several ways that are all right
    before: str = ""  # said long ago
    done: tuple[dict[str, Any], ...] = ()  # edits of the message before it, which are in the song
    versions: bool = False  # `want` has the versions that it should offer, in their order
    or_so: tuple[tuple[str, ...], ...] = ()  # other versions that are as right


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
    Case("sub down 2 dB in the second drop", ({"do": "level", "track": "Sub", "by": -2, "bars": [97, 128]},), DROP),
    Case("mute the pad and the drone in the break", ("Pad.on@ 0:on 288:off 352:on", "Drone.on@ 0:on 288:off 352:on"), DROP),
    Case("take the shaker out for the last 4 bars of the drop", [("Shaker: cut 272 288",), ("Shaker.on@ 0:on 272:off 288:on",)], DROP),
    Case("copy the piano from bars 73 to 80 to bar 105", ("Piano: copy 288 320 to 416",)),
    # and the tracks themselves (zpkt.daw.chat_tracks), which need `make rust`
    Case("rename Fill 1 to Snare fill, and call the drone Low drone", ('+names {"Fill 1":"Snare fill","Drone":"Low drone"}',)),
    Case("swap the names of Fill 1 and Fill 2", ('+names {"Fill 1":"Fill 2","Fill 2":"Fill 1"}',)),
    Case("delete the siren and glitch tracks", ('-tracks ["Siren","Glitch"]',)),
    Case("put all hats in a group called Hats, and turn that group down 2 dB", ("+group Hats", "Hat Closed.group=Hats", "Hat Open.group=Hats", "Hat Pedal.group=Hats", "Hats.volume=-2dB")),
    Case("take the siren out in bars 41 to 48", [("Siren: cut 160 192",), ("Siren.on@ 0:on 160:off 192:on",)]),
    # and clips by the beat (zpkt.daw.chat_beats), much as they were said on December 29, 2026
    Case("Try starting the vox shout clips on different beats in the first measure: 2, 3, 4", [(f"Vox Shout: move 156 384 to {at}",) for at in (1, 2, 3)], versions=True,
         or_so=tuple((f"Vox Shout: move 156 384 to {at}",) for at in (157, 158, 159))),  # they begin in bar 40, so its first measure may be that one
    Case("start the vox spoken on beat 3", ("Vox Spoken: move 288 352 to 290",)),
    Case("shift the riser half a beat earlier", ("Riser: move 128 384 to 127.5",)),
    Case("Mute the pad. Also shift the two vox shout clips so that the first starts on the downbeat of bar 41", ("Pad.on=false", "Vox Shout: move 156 384 to 160")),
    Case("Replace the first clip of the vox chop with its last one", [("Vox Chop: cut 160 288", "Vox Chop: copy 384 512 to 160"), ("Vox Chop: copy 384 512 to 160",)]),
    Case("Shift them back to where they were and leave them unmuted", ("Vox Shout: move 157 385 to 156",), done=({"do": "shift", "track": "Vox Shout", "from": 156.0, "until": 384.0, "beats": 1.0, "clips": 2, "bars": [40, 97]},)),
    Case("Shift the riser back to where it was", ()),
    Case("Try starting the clips on different beats in the first measure: 2, 3, 4", [(f"Vox Shout: move 4 40 to {at}",) for at in (1, 2, 3)], versions=True,
         done=({"do": "repeat", "track": "Vox Shout", "bars": [40, 40], "into": [2, 2], "goal": 2}, {"do": "repeat", "track": "Vox Shout", "bars": [96, 96], "into": [10, 10], "goal": 10})),
]  # fmt: skip


def look(project: Project, bars: int) -> list[Any]:
    """What a person would call the same song: which bars each track plays, its level and where it is switched on."""
    state = chat_words.state(project)
    return [
        (
            t["name"],
            t["heard"],
            t["db"],
            t["pan"],
            t["sends"],
            t.get("into"),
            whole_clips(track),
            (track.get("moves") or {}).get("volume"),
        )
        for t, track in zip(state["tracks"], project.tracks, strict=True)
    ]


def made_of(project: Project, way: Sequence[Any]) -> Project:
    """The song with these edit lines or whole edits."""
    for one in way:
        project = edits.apply(project, [one]) if isinstance(one, str) else chat_words.tried(project, [one])[0]
    return project


def whole_clips(track: Any) -> list[list[float]]:
    """The beats where it has clips, whether it is one or several side by side. Not where nobody hears them."""
    out = list[list[float]]()
    for clip in sorted(track["clips"], key=lambda clip: clip["start"]):
        if out and clip["start"] <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], clip["end"])
        else:
            out.append([clip["start"], clip["end"]])
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    parser.add_argument("what", choices=("plan", "run"))
    parser.add_argument("--most", type=float, default=0.05, help="dollars, at which it stops")
    parser.add_argument("--times", type=int, default=1)
    parser.add_argument("--only", default="", help="only the messages with these words in them")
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
        for case in [case for case in CASES if asked.only.lower() in case.says.lower()] * asked.times:
            now, made_before = chat_words.tried(project, case.done)
            talk = chat.Chat(lambda now=now: now, lambda *_: 1, openrouter.Door(key))
            talk.book.file.unlink(missing_ok=True)
            if case.done:
                row = chat.Turn("the clips a beat later", 1, list(case.done), made_before, kept="after")
                talk.book.add(type="turn", **asdict(row))
            if case.before:
                talk.book.add(type="prompt", text=case.before)
            if asked.what == "plan":
                print(talk.question(case.says, now)[2][0][-1][1], "\n")
                continue
            if spent > asked.most:
                print("the money is spent")
                break
            turn, began = chat.Turn(case.says), time.perf_counter()
            needs = talk._needed(case.says, talk._state(now))
            try:
                minds = (openrouter.QUICK, openrouter.CAREFUL)
                made, offered = talk._answer(turn, talk.door, minds, now, needs, began, case.versions)
                each = [row["lines"] for row in offered] or [chat_words.tried(now, made)[1]]
            except openrouter.Failed as why:
                print(why)
                spent += why.dollars
                continue
            spent += turn.dollars
            ways = [case.want] if isinstance(case.want, tuple) else case.want
            got = [look(edits.apply(now, lines), mix["bars"]) for lines in each]
            wanted = [look(made_of(now, way), mix["bars"]) for way in ways]
            also = [look(made_of(now, way), mix["bars"]) for way in case.or_so]
            fits = got in (wanted, also) if case.versions else got[0] in wanted
            right, all_ = right + (fits and bool(ways)), all_ + bool(ways)
            told = [row["says"] for row in offered] or [chat_words.in_plain(e) for e in made]
            mark = "look " if not ways else "right" if fits else "WRONG"
            print(f"{mark} {turn.seconds['answer']:.2f} s  {case.says}\n      {told}")  # fmt: skip
            if not fits:  # what it did, so that a wrong mark is seen too
                print(f"      made:   {each}\n      wanted: {ways}")
            for name in ("said", "doubts", "left_out", "failed"):
                if value := getattr(turn, name):
                    print(f"      {name}: {value}")
            if "Sonnet" in turn.model:
                print(f"      by {turn.model}")
        if asked.what == "run":
            print(f"{right} of {all_} right, ${spent:.4f}")


if __name__ == "__main__":
    main()
