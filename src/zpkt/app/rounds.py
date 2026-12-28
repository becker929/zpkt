"""Rounds: an agent changes a song, Anthony hears versions side by side and picks one, with a word on why.

Anthony, 15 December 2026, on the Fun Lab's way of working brought to zpkt: "we use the same round, version, 'why'
comment structure ... each version is a render of the relevant part of the track, which can be a single bar or a whole
song (lean to the smaller for fast iterations); each version gets a saved .als file and zpkt project state snapshot;
the edits are freeform, anywhere in the process and with any tools available on the Mac."

A round asks one question about a few bars. Its versions (A, B, C ...) differ in one thing; A is usually the champion,
the version picked last time. The agent makes each version in Live by any means, then `round.take` keeps it: a render
of the bars (the mix, and each focus track alone), the set as Live saves it, and the step's own files. The page
(static/rounds, /rounds/) plays the versions at the same point in time, so switching compares them; what each one is
stays hidden until the pick (`reveal`), so the pick is by ear. `round.verdict` keeps the pick and the why; "=" means
no difference was heard. `round.restore` puts a version's set back in Live (the picked one, to build on).

Files, beside the step's others (zpkt.app.projects.step_dir):

    <step>/rounds/<NNN>/round.json          {n, set, question, bars, focus, versions: {A: {reveal, changed}}, state}
    <step>/rounds/<NNN>/verdict.json        {pick, why, at, stats}
    <step>/rounds/<NNN>/<key>/take.json     what was rendered and kept, and when
    <step>/rounds/<NNN>/<key>/mix.wav       16-bit, for the phone; focus tracks as <track>.wav
    <step>/rounds/<NNN>/<key>/set.als       the set as saved for this version
    <step>/rounds/<NNN>/<key>/state/        project.toml and the step's .json files, as they were

    round.read {n?}                 every round in short, and one (the newest unless `n`) in full; reveal only once
                                    picked
    round.new {question, bars, versions: {A: {reveal, changed?}}, focus?: [track], stage?}
                                    a new round, building
    round.take {n, key}             render, save and snapshot the version Live has now (Live)
    round.spread, round.levels, round.take_all
                                    every version in one export, side by side (zpkt.app.round_strip): the fast way
    round.ready {n}                 the round is ready to hear; a phone notification
    round.verdict {n, pick, why?, stats?}
                                    the person's pick: a key or "="
    round.restore {n, key}          the version's set and step files back, and Live opens it again (Live)

A round's versions need not come from Live: `create`, `take_file` and `make_ready` are the same steps for files that
were rendered elsewhere. `zpkt daw round new | take | ready | read` is that for the DAW of our own (zpkt.daw), whose
versions are edits and substitutes, not sets; such a version has nothing for `round.restore`.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from zpkt.app import effects, projects
from zpkt.app.bus import BadRequest, Command, Reply

if TYPE_CHECKING:
    from zpkt.app.bus import Bus
    from zpkt.app.desk import Desk

KEYS = "ABCDEFGHI"
SAME = "="
NAME = re.compile(r"^[A-Za-z0-9 ._-]{1,60}$")
PAGE = "/rounds/"
MAX_BARS = 512


# ---- the files ---------------------------------------------------------------------------------------------------


def root(set_name: str) -> Path:
    return projects.step_dir(set_name) / "rounds"


def folder(set_name: str, n: int) -> Path:
    return root(set_name) / f"{n:03d}"


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1))
    tmp.replace(path)


def numbers(set_name: str) -> list[int]:
    base = root(set_name)
    if not base.is_dir():
        return []
    return sorted(int(d.name) for d in base.iterdir() if d.is_dir() and d.name.isdigit())


def load(set_name: str, n: int) -> dict[str, Any]:
    r = read_json(folder(set_name, n) / "round.json")
    if not isinstance(r, dict):
        raise BadRequest(f"there is no round {n}")
    v = read_json(folder(set_name, n) / "verdict.json")
    if isinstance(v, dict):
        r["verdict"] = v
    return r


def public(r: dict[str, Any]) -> dict[str, Any]:
    """A round as the page may show it: what each version is stays hidden until the pick."""
    out = json.loads(json.dumps(r))
    if "verdict" not in out:
        for v in out.get("versions", {}).values():
            v.pop("reveal", None)
            v.pop("changed", None)
    return out


def short(r: dict[str, Any]) -> dict[str, Any]:
    v = r.get("verdict") or {}
    won = r["versions"].get(v.get("pick") or "", {}).get("reveal")
    return {
        "n": r["n"],
        "question": r["question"],
        "state": r["state"],
        "pick": v.get("pick"),
        "why": v.get("why"),
        "reveal": won,
    }


def number_of(args: Any) -> int:
    n = args.get("n")
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise BadRequest("'n' is a round's number")
    return n


def key_of(args: Any, r: dict[str, Any]) -> str:
    key = args.get("key")
    if key not in r["versions"]:
        raise BadRequest(f"'key' is one of the round's versions: {', '.join(r['versions'])}")
    return str(key)


# ---- the commands --------------------------------------------------------------------------------------------------


def read(desk: Desk, cmd: Command) -> Reply:
    s = desk.settings.set_name
    ns = numbers(s)
    rounds = [short(load(s, n)) for n in ns]
    n = cmd.args.get("n", ns[-1] if ns else None)
    one = public(load(s, n)) if isinstance(n, int) and n in ns else None
    return 200, {"ok": True, "set": s, "rounds": rounds, "round": one}


def new(desk: Desk, cmd: Command) -> Reply:
    return 200, {"ok": True, **create(desk.settings.set_name, cmd.args)}


def create(s: str, a: Mapping[str, Any]) -> dict[str, Any]:
    """A new round of the set `s`, building: {n, folder}. Also for a round whose versions no Live makes (the DAW of
    our own renders them and hands the files in with `take_file`: `zpkt daw round`)."""
    question = a.get("question")
    if not (isinstance(question, str) and question.strip()):
        raise BadRequest("'question' is what the round asks, in a short sentence")
    bars = a.get("bars")
    if not (
        isinstance(bars, list)
        and len(bars) == 2
        and all(isinstance(b, int) and not isinstance(b, bool) for b in bars)
        and 1 <= bars[0] <= bars[1] <= MAX_BARS
    ):
        raise BadRequest("'bars' is [first, last], whole bars from 1")
    versions = a.get("versions")
    if not (isinstance(versions, dict) and 1 <= len(versions) <= len(KEYS)):
        raise BadRequest(f"'versions' is 1 (a one-shot) to {len(KEYS)} versions by key, A first")
    if list(versions) != list(KEYS[: len(versions)]):
        raise BadRequest(f"the versions' keys are {', '.join(KEYS[: len(versions)])}, in order")
    kept: dict[str, Any] = {}
    for k, v in versions.items():
        if not (isinstance(v, dict) and isinstance(v.get("reveal"), str) and v["reveal"].strip()):
            raise BadRequest(f"version {k} needs 'reveal': what it is, shown after the pick")
        kept[k] = {"reveal": v["reveal"].strip(), "changed": str(v.get("changed") or "").strip()}
    focus = a.get("focus") or []
    if not (isinstance(focus, list) and all(isinstance(t, str) and NAME.match(t) for t in focus)):
        raise BadRequest("'focus' is a list of track names, each rendered alone as well")
    ns = numbers(s)
    n = ns[-1] + 1 if ns else 0
    r = {
        "n": n,
        "set": s,
        "stage": str(a.get("stage") or ""),
        "question": question.strip(),
        "bars": bars,
        "focus": focus,
        "versions": kept,
        "state": "building",
        "made": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    write_json(folder(s, n) / "round.json", r)
    return {"n": n, "folder": str(folder(s, n))}


def take_file(s: str, n: int, key: str, files: dict[str, Path], note: dict[str, Any] | None = None) -> dict[str, Any]:
    """Keep a version that was rendered elsewhere (by the DAW of our own): `files` is {"mix": file, track: file} over
    the round's bars. There is no set of Live's to save for it, so `round.restore` has nothing to put back; `note`
    says how it was made (the edits, the substitutes), so it can be made again."""
    r = load(s, n)
    if key not in r["versions"]:
        raise BadRequest(f"'key' is one of the round's versions: {', '.join(r['versions'])}")
    if "verdict" in r:
        raise BadRequest(f"round {n} is picked already; start a new round")
    if set(files) != {"mix", *r["focus"]}:
        raise BadRequest(f"a version is these files: {', '.join(['mix', *r['focus']])}")
    out = folder(s, n) / key
    if out.exists():
        shutil.rmtree(out)
    kept: dict[str, Any] = {}
    for what, src in files.items():
        name = "mix.wav" if what == "mix" else f"{re.sub(r'[^A-Za-z0-9._-]+', '-', what)}.wav"
        kept[what] = {"file": name, "seconds": phone_copy(src, out / name), "source": str(src)}
    t = {"key": key, "files": kept, "set": s, "state": [], "by": "file", "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    write_json(out / "take.json", {**t, **(note or {})})
    return t


def phone_copy(src: Path, dst: Path) -> float:
    """A 16-bit copy the phone plays and loops without a gap; its length in seconds."""
    import soundfile as sf

    data, rate = sf.read(str(src), always_2d=True)
    write_phone(data, rate, dst)
    return round(len(data) / rate, 3)


def write_phone(data: Any, rate: int, dst: Path) -> None:
    import soundfile as sf

    dst.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(dst), data, rate, subtype="PCM_16")
    # the same samples packed (a third to a half of the size): what the page asks for first, over a phone's link
    sf.write(str(dst.with_suffix(".flac")), data, rate, format="FLAC", subtype="PCM_16")


def snapshot(set_name: str, into: Path) -> list[str]:
    """The project's own small files as they are: project.toml and the step's .json files (tray, timeline, versions,
    length). Audio is not copied: the clips the set plays are never deleted (zpkt.app.collage_commands)."""
    kept = []
    into.mkdir(parents=True, exist_ok=True)
    step = projects.step_dir(set_name)
    found = projects.of_set(set_name)
    if found is not None:
        toml = Path(found[0]["folder"]) / "project.toml"
        if toml.is_file():
            shutil.copy2(toml, into / "project.toml")
            kept.append("project.toml")
    for f in sorted(step.glob("*.json")):
        shutil.copy2(f, into / f.name)
        kept.append(f.name)
    return kept


def take(desk: Desk, cmd: Command) -> Reply:
    """Keep the version Live has now: the bars rendered (the mix, then each focus track alone), the set saved and
    copied, the step's files copied, and what the lanes hold."""
    from zpkt.ableton_live import config
    from zpkt.app import bounce_commands, collage_commands, songs

    s = desk.settings.set_name
    n = number_of(cmd.args)
    r = load(s, n)
    key = key_of(cmd.args, r)
    if "verdict" in r:
        raise BadRequest(f"round {n} is picked already; start a new round")
    out = folder(s, n) / key
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    began = time.monotonic()
    files: dict[str, Any] = {}
    for what in ["mix", *r["focus"]]:
        sub = dataclasses.replace(
            cmd,
            kind="render.bounce",
            args={"what": what, "bars": r["bars"], "name": f"round {n} {key} {what}", "fresh": True, "silent_ok": True},
        )
        code, body = bounce_commands.bounce(desk, sub)
        if code != 200:
            raise BadRequest(f"the render of {what} failed: {body.get('error')}")
        got = (body.get("files") or [{}])[0]
        src = Path(str(got.get("file", "")))
        name = "mix.wav" if what == "mix" else f"{re.sub(r'[^A-Za-z0-9._-]+', '-', what)}.wav"
        seconds = phone_copy(src, out / name)
        files[what] = {"file": name, "seconds": seconds, "source": str(src), "sheet": got.get("sheet")}
    code, body = songs.song_save(desk, dataclasses.replace(cmd, kind="song.save", args={}))
    if code != 200:
        raise BadRequest(f"saving the set failed: {body.get('error')}")
    shutil.copy2(config.rig().set_path(s), out / "set.als")
    kept = snapshot(s, out / "state")
    code, lanes = collage_commands.read(desk, dataclasses.replace(cmd, kind="collage.read", args={}))
    if code == 200:
        write_json(out / "state" / "lanes.json", lanes.get("lanes"))
        kept.append("lanes.json")
    h = desk.history
    last = h.entries[h.pos - 1]["id"] if h.pos else None
    t = {
        "key": key,
        "files": files,
        "set": s,
        "state": kept,
        "history_at": last,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "took_s": round(time.monotonic() - began, 1),
    }
    write_json(out / "take.json", t)
    return 200, {"ok": True, **t}


def ready(desk: Desk, cmd: Command) -> Reply:
    n = number_of(cmd.args)
    make_ready(desk.settings.set_name, n, cmd.args.get("url"))
    return 200, {"ok": True, "n": n}


def make_ready(s: str, n: int, url: str | None = None) -> threading.Thread:
    """The round is ready to hear. Answers the thread that sends the phone notification (a command line waits for
    it; the app does not)."""
    r = load(s, n)
    missing = [k for k in r["versions"] if not (folder(s, n) / k / "take.json").is_file()]
    if missing:
        raise BadRequest(f"version {', '.join(missing)} is not taken yet (round.take)")
    r.pop("verdict", None)
    r["state"] = "ready"
    r["ready"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    write_json(folder(s, n) / "round.json", r)
    how = "Tap to listen and pick one." if url else "Open the Rounds page in zpkt to listen and pick one."
    return notify(f"zpkt: round {n} is ready to hear", f"{r['question']}\n{how}", url)


def verdict(desk: Desk, cmd: Command) -> Reply:
    s = desk.settings.set_name
    n = number_of(cmd.args)
    r = load(s, n)
    if r["state"] != "ready":
        raise BadRequest(f"round {n} is {r['state']}, not ready to pick")
    pick = cmd.args.get("pick")
    if pick != SAME and pick not in r["versions"]:
        raise BadRequest(f"'pick' is one of {', '.join(r['versions'])}, or {SAME} for no difference")
    why = cmd.args.get("why") or ""
    stats = cmd.args.get("stats") or {}
    if not isinstance(why, str) or len(why) > 2000 or not isinstance(stats, dict):
        raise BadRequest("'why' is a few words; 'stats' is what the page counted")
    v = {"pick": pick, "why": why.strip(), "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "who": cmd.who, "stats": stats}
    write_json(folder(s, n) / "verdict.json", v)
    r["state"] = "picked"
    write_json(folder(s, n) / "round.json", r)
    return 200, {"ok": True, "round": public({**r, "verdict": v})}


def restore(desk: Desk, cmd: Command) -> Reply:
    """Put a version back: its saved set over the working one, its step files back, and Live opens the set again,
    dropping what Live had unsaved (the version is what is wanted)."""
    from zpkt.ableton_live import config, session
    from zpkt.app import round_strip

    s = desk.settings.set_name
    n = number_of(cmd.args)
    r = load(s, n)
    key = key_of(cmd.args, r)
    src = folder(s, n) / key
    if not (src / "set.als").is_file():
        raise BadRequest(f"version {key} of round {n} has no saved set")
    path = config.rig().set_path(s)
    backup = folder(s, n) / f"before-restore-{time.strftime('%Y%m%d-%H%M%S')}.als"
    shutil.copy2(path, backup)
    shutil.copy2(src / "set.als", path)
    step = projects.step_dir(s)
    for f in (src / "state").glob("*.json"):
        if f.name != "lanes.json":
            shutil.copy2(f, step / f.name)
    try:  # Live will not reload the set it has open: reopen swaps it out, answering its save prompt with Don't Save
        session.reopen(desk.conn, s)
    except session.Guard as exc:
        shutil.copy2(backup, path)
        raise BadRequest(f"Live did not open the version: {exc}") from exc
    round_strip.promote(desk, read_json(src / "take.json") or {})
    desk.forget_arrangement()
    return 200, {"ok": True, "n": n, "key": key, "backup": str(backup)}


# ---- the phone -----------------------------------------------------------------------------------------------------


def notify(title: str, body: str, url: str | None = None) -> threading.Thread:
    """A phone notification through ntfy, in the background; the topic is read from the Keychain at send time and
    never written or logged (zpkt.ableton_live.rigwatch). Nothing happens without one."""

    def send() -> None:
        from zpkt.ableton_live import rigwatch

        topic = rigwatch.keychain_topic(subprocess.run)
        if not topic:
            return
        with contextlib.suppress(OSError):
            rigwatch.send_ntfy(topic, title, body, tags="headphones", priority="default", click=url or "")

    thread = threading.Thread(target=send, daemon=True)
    thread.start()
    return thread


def audio_file(set_name: str, rest: str) -> Path | None:
    """The file `<NNN>/<key>/<name>.wav` of a round, or None: nothing outside a version's own WAVs and their
    packed copies (.flac)."""
    m = re.fullmatch(rf"(\d{{3}})/([{KEYS}])/([A-Za-z0-9._-]+\.(?:wav|flac))", rest)
    if m is None:
        return None
    f = root(set_name) / m.group(1) / m.group(2) / m.group(3)
    return f if f.is_file() and not f.is_symlink() else None


def register(bus: Bus, desk: Desk) -> None:
    from zpkt.app import round_strip

    effects.register(bus, "round.read", lambda cmd: read(desk, cmd))
    effects.register(bus, "round.new", lambda cmd: new(desk, cmd))
    effects.register(bus, "round.take", lambda cmd: take(desk, cmd), touches_live=True)
    effects.register(bus, "round.spread", lambda cmd: round_strip.spread(desk, cmd), touches_live=True)
    effects.register(bus, "round.levels", lambda cmd: round_strip.levels(desk, cmd), touches_live=True)
    effects.register(bus, "round.take_all", lambda cmd: round_strip.take_all(desk, cmd), touches_live=True)
    effects.register(bus, "round.ready", lambda cmd: ready(desk, cmd))
    effects.register(bus, "round.verdict", lambda cmd: verdict(desk, cmd))
    effects.register(bus, "round.restore", lambda cmd: restore(desk, cmd), touches_live=True)
