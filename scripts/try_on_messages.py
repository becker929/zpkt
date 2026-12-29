"""Try a trained model on the messages that a person really sent on one day, and make a page to judge its answers on.

    .venv/bin/python -m scripts.try_on_messages MODEL.gguf --day 2026-12-29 --page ~/zpkt-listen/lfm3/2026-12-29.html

The page shows each message that asks for a change of the sound, the edits the model would have made of it, and what was
really done. The person taps Right, Missing or Wrong. The model reads the message alone, as `zpkt.daw.say_several` has it.

It changes no song, and nothing of what runs. It writes one file, the page, for its owner alone. The messages are private:
**it prints counts and never a word of a message, a track's name or an edit.** Nothing leaves this machine.

Where the messages come from:

    the log of plans        with the song as it was before the first edit (zpkt.daw.planlog)
    the agents' transcripts for messages that the log missed. Their song is as it is now, or nobody knows it

A message whose song nobody knows is counted and not tried. zpkt doesn't know a song's sections, so "in the drop" can only
be turned down.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import time
from collections import Counter
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

from scripts import compile_transcripts
from scripts.try_planners import planner

from zpkt.daw import asked, locked, orders, planlog, runs, say, say_several, shadow
from zpkt.daw.model import Project, ProjectError

Row = dict[str, Any]


def _key(text: str) -> str:
    return " ".join(text.lower().split())[:200]


def on_the_day(t: float, day: date) -> bool:
    return bool(t) and datetime.fromtimestamp(t).date() == day


# ---- the messages ------------------------------------------------------------------------------------------------------


def logged(day: date) -> list[Row]:
    """The day's messages in the log: {"words", "t", "song", "mix", "did"}. `mix` is None where nobody knows the song."""
    out = list[Row]()
    for r in planlog.records():
        if r["by"] != "person" or not r["words"] or not on_the_day(float(r["said_at"] or 0), day):
            continue
        song = r["songs"][0] if r["songs"] else None
        own = [c for c in r["calls"] if c["kept"] and c["worked"] and song and c["folder"] == song["folder"]]
        out.append({
            "words": r["words"], "t": float(r["said_at"]), "song": song["project"] if song else r["project"],
            "mix": song["state"] if song else None, "did": [line for c in own for lines in c["did"] for line in lines],
            "edits": bool(r["calls"]), "as it was": bool(song),
        })  # fmt: skip
    return out


def from_transcripts(day: date, home: Path) -> list[Row]:
    """The day's messages in the transcripts, and which song each was about."""
    midnight = datetime(day.year, day.month, day.day).timestamp()
    asks = list[compile_transcripts.Ask]()
    for place in compile_transcripts.places(home):
        if place[1].stat().st_mtime >= midnight:
            asks += compile_transcripts.read(place)[1]
    asks = [a for a in compile_transcripts.joined(asks) if on_the_day(a.t, day)]
    compile_transcripts.find_songs(asks, compile_transcripts.songs_at.all_of_them())
    out = list[Row]()
    for a in asks:
        good = [e for e in a.edits if e.get("way") == "zpkt daw" and "did" in e and not e.get("failed")]
        out.append({"words": asked.clean(a.text[: asked.MOST]), "t": a.t, "song": a.song, "mix": None,
                    "did": [line for e in good for line in e["did"]], "edits": bool(a.edits), "as it was": False})  # fmt: skip
    return out


def project_called(song: str | None) -> Project | None:
    """The one project with this name. Two, or none: nobody knows."""
    folders = {folder for name, folder in runs.projects().items() if song and locked.key(name) == locked.key(song)}
    if len(folders) != 1:
        return None
    try:
        return Project.load(folders.pop())
    except (ProjectError, OSError, ValueError):
        return None


def gathered(day: date, home: Path) -> tuple[list[Row], Counter[str]]:
    """The messages to try, the oldest first, and what was left out, in numbers."""
    first = logged(day)
    seen, counts = {_key(r["words"]) for r in first}, Counter[str]()
    rows = [*first, *(r for r in from_transcripts(day, home) if _key(r["words"]) not in seen)]
    counts["messages of the day"] = len(rows)
    out = list[Row]()
    for r in sorted(rows, key=lambda r: r["t"]):
        if not (r["edits"] or asked.asks_for_sound(r["words"])):
            counts["left out: about something else"] += 1
            continue
        if r["mix"] is None and (project := project_called(r["song"])):
            r["mix"] = say.mix_of(project)
        if r["mix"] is None:
            counts["left out: nobody knows the song"] += 1
            continue
        out.append(r)
    counts["to try"] = len(out)
    return out, counts


# ---- what the model makes of them --------------------------------------------------------------------------------------


def tried(row: Row, model: say.Model) -> Row:
    """`makes` and `refused`: edits in plain words. `open`: parts that it passed on. `same`: as was really done, or None."""
    project = orders.song_of(row["mix"])
    began = time.perf_counter()
    try:
        got = say_several.understood(project, row["words"], model)
    except (ProjectError, KeyError, ValueError, TypeError) as why:
        return {**row, "makes": [], "refused": [], "open": [], "failed": str(why), "same": None, "seconds": 0.0}
    seconds, theirs = time.perf_counter() - began, shadow._tracks(project, row["did"]) if row["did"] else None
    ours = shadow._tracks(project, got.lines) if got.lines else None
    return {
        **row, "seconds": seconds, "failed": "",
        "makes": [say_several.as_said(one.edit) for one in got.made if not one.why],
        "refused": [f"{say_several.as_said(one.edit)}: {one.why}" for one in got.refused], "open": got.open,
        "same": None if theirs is None else ours is not None and say.alike(ours, theirs),
    }  # fmt: skip


def done(row: Row) -> list[str]:
    """What was really done, in plain words where zpkt has them."""
    project = orders.song_of(row["mix"])
    try:
        made = orders.of_lines(project, row["did"], row["mix"])
    except (ProjectError, KeyError, ValueError, TypeError):
        return list(row["did"])
    return [str(e.get("line") or orders.plain(e)) for e in made]


# ---- the page ----------------------------------------------------------------------------------------------------------

LOOK = """
:root{color-scheme:light dark;--line:#8884;--soft:#8881}
body{font:16px/1.45 system-ui;margin:0 auto;padding:16px;max-width:680px}
article{border:1px solid var(--line);border-radius:12px;padding:14px;margin:14px 0}
blockquote{margin:0 0 10px;font-size:18px;white-space:pre-wrap;overflow-wrap:anywhere}
h2{font-size:14px;margin:12px 0 4px;opacity:.7}ul{margin:0;padding-left:20px;overflow-wrap:anywhere}small{opacity:.7}
.taps{display:flex;gap:8px;margin-top:14px}.taps button{flex:1;min-height:44px;border-radius:10px;border:1px solid var(--line);
background:var(--soft);color:inherit;font:inherit}.taps button[aria-pressed=true]{background:#2563eb;color:#fff}
#sum{position:sticky;top:0;background:Canvas;padding:10px 0;border-bottom:1px solid var(--line);font-weight:600}
"""
TAPS = """
const names=["Right","Missing","Wrong"],key="lfm3 "+document.body.dataset.day
let kept={};try{kept=JSON.parse(localStorage.getItem(key))||{}}catch{}
const all=[...document.querySelectorAll("article")]
function show(){
  for(const a of all)for(const b of a.querySelectorAll("button"))b.setAttribute("aria-pressed",kept[a.id]===b.textContent)
  const n=w=>all.filter(a=>kept[a.id]===w).length
  document.getElementById("sum").textContent=names.map(w=>n(w)+" "+w.toLowerCase()).join(", ")+" of "+all.length
}
for(const a of all)for(const b of a.querySelectorAll("button"))b.onclick=()=>{
  if(kept[a.id]===b.textContent)delete kept[a.id];else kept[a.id]=b.textContent
  try{localStorage.setItem(key,JSON.stringify(kept))}catch{}
  show()}
show()
"""


def _list(title: str, some: Sequence[str]) -> str:
    items = "".join(f"<li>{html.escape(one)}</li>" for one in some)
    return f"<h2>{title}</h2><ul>{items}</ul>" if some else ""


def page(rows: Sequence[Row], day: date) -> str:
    out = [
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">',
        f'<title>LFM3 on your messages</title><style>{LOOK}</style><body data-day="{day}">',
        f"<h1>LFM3 on your messages, {day}</h1><p>None of this was applied to a song. For each message, tap what fits."
        " <b>Right</b>: all you asked for, and nothing else. <b>Missing</b>: a part is not there, or it asked."
        ' <b>Wrong</b>: an edit you didn\'t ask for.</p><div id="sum"></div>',
    ]
    for n, r in enumerate(rows, 1):
        when = datetime.fromtimestamp(r["t"]).strftime("%H:%M")
        song = html.escape(str(r["song"] or "")) + ("" if r["as it was"] else ", as the song is now")
        makes = _list("LFM3 would have done", r["makes"]) or "<h2>LFM3 would have done nothing</h2>"
        out.append(
            f'<article id="m{n}"><blockquote>{html.escape(r["words"])}</blockquote><small>{when}, {song}</small>'
            + makes + _list("It asks, or says zpkt can't", r["open"]) + _list("zpkt turned these down", r["refused"])
            + (_list("No answer", [r["failed"]]) if r["failed"] else "") + _list("What was done", done(r))
            + '<div class="taps"><button>Right</button><button>Missing</button><button>Wrong</button></div></article>'
        )  # fmt: skip
    return "\n".join([*out, f"<script>{TAPS}</script></body></html>"])


def keep(file: Path, text: str) -> None:
    file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = file.with_name(f".{file.name}.{os.getpid()}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(text)
    os.replace(tmp, file)


def counted(rows: Sequence[Row]) -> Counter[str]:
    out = Counter[str]()
    for r in rows:
        out["gave edits"] += bool(r["makes"])
        out["passed a part on"] += bool(r["open"])
        out["had an edit turned down"] += bool(r["refused"])
        out["gave nothing at all"] += not (r["makes"] or r["open"] or r["refused"])
        out["failed"] += bool(r["failed"])
        out["real edits to compare with"] += r["same"] is not None
        out["the same as what was done"] += r["same"] is True
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("model", type=Path)
    p.add_argument("--day", type=date.fromisoformat, default=date.today(), help="default: today")
    p.add_argument("--page", type=Path, help="where the page goes")
    p.add_argument("--home", type=Path, default=Path.home(), help="whose transcripts")
    p.add_argument("--count", action="store_true", help="only count the messages: no model, no page")
    args = p.parse_args()
    rows, counts = gathered(args.day, args.home)
    print(json.dumps(counts, indent=1))
    if args.count or not rows:
        return
    if not args.page:
        p.error("--page says where the page goes")
    with planner(args.model.expanduser()) as server:
        model = say.served(server.url, 60)
        out = [tried(r, model) for r in rows]
    keep(args.page.expanduser(), page(out, args.day))
    took = sorted(r["seconds"] for r in out)
    print(json.dumps(counted(out), indent=1))
    print(f"seconds a message: {took[len(took) // 2]:.2f} in the middle, {took[-1]:.2f} at worst")
    print(f"the page has {len(out)} messages")


if __name__ == "__main__":
    main()
