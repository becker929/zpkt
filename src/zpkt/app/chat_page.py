"""The chat page's side of zpkt.daw.chat: /daw/chat. You type, the edit is made, and its card plays before and after.

    /daw/chat                 the page (static/chat). Nothing is asked of a model before you send a message
    /daw/chat/songs.json      the songs, the one changed last first, and whether the chat is on
    /daw/chat/open            POST {song}: the song, what was said lately, and the message that is worked on, if any
    /daw/chat/say             POST {song, text, here}: {job}. The work goes on when the page is closed. `here` is what you
                              listen to: {bars: [first, last], at: the bar that plays, id and key: the card and its key that
                              plays}. So the answer plays there, and "this" is the track that you hear alone
    /daw/chat/keep            POST {song, id, name, heard}: {job}. Another version of a message goes into the song
    /daw/chat/why             POST {song, id, why}: a word on a pick
    /daw/chat/versions        ?song=: the saved versions of a song, the newest first (zpkt.daw.versions)
    /daw/chat/save            POST {song, name}: the song as it is, as a version. The name may be empty
    /daw/chat/put-back        POST {song, n}: a version into the song. What was there is saved first
    /daw/chat/news            ?job=N&from=K: what is new. It waits up to WAIT_S for something
    /daw/chat/now             ?song=: the whole song as it is, once it is rendered
    /daw/chat/whole           ?song=&had=: every track and clip as the Song tab draws them (zpkt.daw.timeline). `rev` names
                              this state of the song. With `had` the same as before: {"same": true}
    /daw/chat/outline/T.json  the outline of a file that a clip of the song plays
    /daw/chat/sound/T.flac    a sound of an answer; ?bars=1-32 cuts these bars out of a whole song
    /daw/chat/sound/T.json    which bars of a whole song have sound in them; ?tempo=

**Off until `daw_chat = true`** in `rig.toml` (zpkt.daw.chat). With it off the page says so, and nothing can be sent.

**Only the page itself can use it.** What you type and your songs go to nobody else. A message changes a song and costs
money, so it has to be a tap on this page: no token will do, so no agent can send one here.

**A file has a name that says nothing.** The page gets a mark for each sound, never a path. Only sounds that an answer
named can be had.

**Your picks stay on this machine**, in `<data_dir>/daw/chat/picks.jsonl`, for its owner alone: the message, the edits of
each version, what was heard, the pick and why. One day they can teach a model, if you say so."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from zpkt.app.mounts import MountReply, Request
from zpkt.app.outline import outline
from zpkt.daw import chat, chat_ears, runs, timeline
from zpkt.daw.model import ProjectError
from zpkt.daw.words import BAR

Row = dict[str, Any]
WAIT_S = 20.0  # a request for news waits so long: under the half minute after which a phone gives up
LATELY = 10  # messages of before that the page shows
SOUNDS = 400  # that can be asked for: some more than the last messages have
JOBS = 30
QUIET = 10 ** (-60 / 20)  # a bar whose loudest sample is lower than this is silent to a listener
FILES = {"/chat.css": "text/css; charset=utf-8", "/chat.js": "text/javascript; charset=utf-8",
         "/chat-api.js": "text/javascript; charset=utf-8", "/player.js": "text/javascript; charset=utf-8",
         "/whole.js": "text/javascript; charset=utf-8"}  # fmt: skip
SHARED = {"/timeline.css": "text/css; charset=utf-8", "/timeline.js": "text/javascript; charset=utf-8"}  # static/shell
OUTLINE = 50  # values for a second of a file: more than a phone has pixels for, down to two bars


@dataclass
class Job:
    """One message or pick that is worked on, and all that was told of it."""

    song: str
    text: str = ""
    news: list[Row] = field(default_factory=list)
    done: bool = False


class Sounds:
    """The files that the page may play, each by a mark. A file that is written anew gets a new mark."""

    def __init__(self) -> None:
        self._held, self._lock = dict[str, Path](), threading.Lock()

    def mark(self, file: str) -> str:
        if not file:
            return ""
        path = Path(file)
        try:
            made = path.stat()
        except OSError:
            return ""
        mark = hashlib.sha256(f"{path}|{made.st_mtime_ns}|{made.st_size}".encode()).hexdigest()[:24]
        with self._lock:
            self._held.pop(mark, None)
            self._held[mark] = path
            while len(self._held) > SOUNDS:
                self._held.pop(next(iter(self._held)))
        return mark

    def find(self, mark: str) -> Path | None:
        with self._lock:
            return self._held.get(mark)


def packed(file: Path, bars: tuple[int, int] | None = None, tempo: float = 120.0) -> bytes | None:
    """The sound as FLAC, a quarter of the file's size, so that a phone has it soon. `bars`: only these of a whole song."""
    import soundfile as sf

    begin, end = ((bars[0] - 1) * BAR, bars[1] * BAR) if bars else (0.0, None)
    if (cut := chat._cut(str(file), begin, end, tempo)) is None or not len(cut[0]):
        return None
    out = io.BytesIO()
    sf.write(out, cut[0].clip(-1.0, 1.0), cut[1], format="FLAC", subtype="PCM_16")
    return out.getvalue()


def loud_bars(file: Path, tempo: float) -> list[list[int]] | None:
    """The stretches of a whole song that have sound, first and last bar. It is measured: a clip or a level proves nothing."""
    import soundfile as sf

    try:
        with sf.SoundFile(file) as held:
            long, loud = BAR * 60 / tempo * held.samplerate, set[int]()
            for bar in range(math.ceil(held.frames / long)):
                part = held.read(round((bar + 1) * long) - round(bar * long), dtype="float32", always_2d=True)
                if len(part) and float(abs(part).max()) >= QUIET:
                    loud.add(bar + 1)
    except (OSError, RuntimeError):
        return None
    return chat_ears.spans(loud)


class ChatPage:
    """The conversations that the page has open, one for each song."""

    def __init__(self, talk: Callable[[str], chat.Chat] | None = None) -> None:
        self._make = talk or (lambda name: chat.Chat(lambda: runs.find(name)))
        self._talks, self._jobs = dict[str, chat.Chat](), dict[int, Job]()
        self._last = time.time_ns() // 1_000_000  # a page from before a restart asks for a job that is no other one now
        self._new, self._renders = threading.Condition(), dict[str, _Render]()
        self.sounds = Sounds()
        self.files = Sounds()  # what the clips play. Only their outlines can be had

    def talk(self, song: str) -> chat.Chat:
        if song not in runs.projects():
            raise ProjectError("this song is not here any more")
        with self._new:
            if song not in self._talks:
                self._talks[song] = self._make(song)
            return self._talks[song]

    # ---- what the page is told -----------------------------------------------------------------------------------------

    def songs(self) -> Row:
        from zpkt.ableton_live import config

        def changed(item: tuple[str, Path]) -> float:
            try:
                return (item[1] / "project.json").stat().st_mtime
            except OSError:
                return 0.0

        found = sorted(runs.projects().items(), key=changed, reverse=True)
        return {"on": config.rig().daw_chat, "songs": [name for name, _folder in found]}

    def open(self, song: str) -> Row:
        talk = self.talk(song)
        project = talk._load()
        if talk.on:
            talk.get_ready()
        with self._new:
            going = next(
                (n for n, job in reversed(self._jobs.items()) if job.song == song and job.text and not job.done), None
            )
            text = self._jobs[going].text if going else ""
        return {
            "song": {"name": song, "tempo": project.tempo, "bars": max(1, -int(-project.end_beat() // BAR))},
            "on": talk.on,
            "takes": [self.take(turn) for turn in talk.history()[-LATELY:]],
            "job": going,
            "text": text,
        }

    def take(self, turn: Row) -> Row:
        """A turn (zpkt.daw.chat.Turn) as the page's card. No path is in it."""
        several = bool(turn["versions"])
        old = "now" if several else "before"
        files = {old: turn["before"], **({v["name"]: v["after"] for v in turn["versions"]} if several else {"after": turn["after"]})}  # fmt: skip
        whole = {old: turn["song_before"]} if turn["song"] or turn["no_sound"] else {}  # no sound: the old one plays
        if turn["song"] and turn["kept"] not in ("", old):
            whole[turn["kept"]] = turn["song"]
        places = [edit["bars"] for edit in turn["edits"] if edit.get("bars")]
        everywhere = len(places) < len(turn["edits"]) or not places
        keys: list[Row] = [{"key": old, "name": old.capitalize()}]
        if several:
            keys += [{"key": v["name"], "name": v["name"], "says": v["changed"], "means": v.get("says", ""), "louder": v["louder"],
                      "failed": bool(v["no_sound"])} for v in turn["versions"]]  # fmt: skip
        else:
            keys.append({"key": "after", "name": "After", "louder": turn["louder"]})
        solos = turn.get(
            "solos", []
        )  # tracks alone. The page writes the name of one into a message, and nothing is kept
        if solos:
            files = {old: turn["before"], **{f"solo{n}": one["file"] for n, one in enumerate(solos, 1)}}
            keys = [
                {"key": old, "name": "All"},
                *(
                    {"key": f"solo{n}", "name": one["name"], "n": n, "bars": one.get("bars")}
                    for n, one in enumerate(solos, 1)
                ),
            ]
        doubts = [*turn["doubts"], *(d for v in turn["versions"] if v["name"] == turn["kept"] for d in v["doubts"])]
        return {
            "id": turn["id"],
            "message": turn.get("typed") or turn["message"],
            "what": turn["changed"],
            "said": turn["said"],
            "failed": turn["failed"],
            "doubts": [f"{d['edit']}: {d['why']}" for d in {json.dumps(d): d for d in doubts}.values()],
            "left_out": [f"{d['edit']}: {d['why']}" for d in turn["left_out"]],
            "no_sound": turn["no_sound"],
            "silent": turn.get("silent", ""),  # a talk from before this was told has none
            "missing": turn.get("missing", []),  # the tracks that a sound leaves out
            "short": turn.get("short", {}),  # one line for a field that is long: {field: line}
            "blind": several,
            "meant": any(
                v.get("says") for v in turn["versions"]
            ),  # they are what the message can mean, so each has its name
            "used": turn["kept"] or (old if several else "after" if turn["edits"] else old),
            "picked": bool(turn["kept"]),
            "solo": bool(solos),
            "in_order": bool(turn.get("in_order")),  # the solos go one after another
            "plays": turn.get("plays")
            or None,  # {"from", "to"}: bars that you asked to hear. The page plays them itself
            "keys": keys if turn["edits"] or turn["lines"] or several or solos else [],
            "bars": turn["bars"],
            "changed": None if everywhere else [min(a for a, _ in places), max(b for _, b in places)],
            "sounds": {key: mark for key, file in files.items() if (mark := self.sounds.mark(file))},
            "whole": {key: mark for key, file in whole.items() if (mark := self.sounds.mark(file))},
            "seconds": turn["seconds"],
            "by": turn["model"],
        }

    # ---- the work ------------------------------------------------------------------------------------------------------

    def _start(self, song: str, text: str, work: Callable[[chat.Tell], chat.Turn]) -> int:
        with self._new:
            self._last += 1
            ident = self._last
            job = self._jobs[ident] = Job(song, text)
            while len(self._jobs) > JOBS:
                self._jobs.pop(next(iter(self._jobs)))

        def told(row: Row, done: bool = False) -> None:
            with self._new:
                job.news.append(row)
                job.done = done
                self._new.notify_all()

        def run() -> None:
            try:
                turn = work(lambda what, row: told({"what": what, "take": self.take(row)}))
                told({"what": "done", "take": self.take(asdict(turn))}, done=True)
            except ProjectError as why:
                told({"what": "failed", "why": str(why)}, done=True)
            except Exception as why:  # the page has to hear of it, whatever it is
                told({"what": "failed", "why": f"This went wrong in zpkt: {type(why).__name__}"}, done=True)
                raise

        threading.Thread(target=run, name="chat-page", daemon=True).start()
        return ident

    def say(self, song: str, text: str, here: Any = None) -> int:
        talk = self.talk(song)
        if not talk.on:
            raise ProjectError(OFF)
        if not text.strip():
            raise ProjectError("say what to change")
        return self._start(song, text, lambda tell: talk.say(text, tell, here=here))

    def keep(self, song: str, ident: int, name: str, heard: list[str]) -> int:
        talk = self.talk(song)

        def work(tell: chat.Tell) -> chat.Turn:
            turn = talk.keep(ident, name, tell)
            edits = {str(v["name"]): v["edits"] for v in turn.versions} or {"after": turn.edits}
            self.note(type="pick", song=talk.book.id, turn=ident, message=turn.message, versions=edits, picked=name,
                      heard=heard)  # fmt: skip
            return turn

        return self._start(song, "", work)

    def versions(self, song: str) -> Row:
        return {"versions": self.talk(song).saved()[::-1]}

    def put_back(self, song: str, n: int) -> Row:
        """Opens a version. The messages of before were about another state of the song, so a new conversation begins."""
        talk = self.talk(song)
        done = talk.open(n)
        talk.new()
        return {
            **done,
            "notes": [re.sub(r"^/.*/", "", note) for note in done["notes"]],
        }  # a file's name, and not where it is

    def whole(self, song: str, had: str = "") -> Row:
        """The song as the Song tab draws it. It is asked for every few seconds, so without a change nothing is read."""
        if (folder := runs.projects().get(song)) is None:
            raise ProjectError("this song is not here any more")
        made = (folder / "project.json").stat()
        rev = f"{made.st_mtime_ns}-{made.st_size}"
        if rev == had:
            return {"same": True}
        found = timeline.view(runs.find(song))
        marks = {file: self.files.mark(file) for file in found.pop("files")}
        for clip in found["clips"].values():
            if "file" in clip:
                clip["file"] = marks[clip["file"]]
        return {"rev": rev, **found}

    def why(self, song: str, ident: int, words: str) -> None:
        self.note(type="why", song=self.talk(song).book.id, turn=ident, why=words[:2000])

    def note(self, **row: Any) -> None:
        home = runs.home() / "chat"
        home.mkdir(parents=True, exist_ok=True)
        home.chmod(0o700)
        with os.fdopen(os.open(home / "picks.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as f:
            f.write(json.dumps({"t": time.time(), **row}, ensure_ascii=False) + "\n")

    def news(self, ident: int, since: int, wait: float = WAIT_S) -> Row:
        with self._new:
            job = self._jobs.get(ident)
            if job is None:
                raise ProjectError("zpkt was started anew meanwhile. Reload the page to see what was done")
            self._new.wait_for(lambda: job.done or len(job.news) > since, wait)
            return {"news": job.news[since:], "at": len(job.news), "done": job.done}

    def now(self, song: str, wait: float = WAIT_S) -> Row:
        """The mark of the whole song as it is. `ready` is False while it is rendered: the page asks again then."""
        talk = self.talk(song)
        with self._new:
            work = self._renders.get(song)
            if work is None:
                work = self._renders[song] = _Render(talk)
                work.start()
        work.join(wait)
        if work.is_alive():
            return {"ready": False}
        with self._new:
            if self._renders.get(song) is work:
                del self._renders[song]
        return {"ready": True, "whole": self.sounds.mark(work.file)}


class _Render(threading.Thread):
    def __init__(self, talk: chat.Chat) -> None:
        super().__init__(name="chat-page-song", daemon=True)
        self.talk, self.file = talk, ""

    def run(self) -> None:
        self.file = self.talk.now()


OFF = "The chat is off. Put daw_chat = true in ~/.config/zpkt/rig.toml and start the app again"


def _json(value: Any, code: int = 200) -> MountReply:
    return MountReply(code, json.dumps(value, ensure_ascii=False).encode())


class ChatMount:
    def __init__(self, page: ChatPage | None = None) -> None:
        self.page = page or ChatPage()

    def handle(self, request: Request) -> MountReply:
        door, rest = request.connection, request.rest.rstrip("/")
        static = resources.files("zpkt.app").joinpath("static/chat")
        if request.method in ("GET", "HEAD") and rest == "":
            return MountReply(200, static.joinpath("index.html").read_bytes(), "text/html; charset=utf-8")
        if request.method in ("GET", "HEAD") and rest in FILES:
            return MountReply(200, static.joinpath(rest[1:]).read_bytes(), FILES[rest])
        if request.method in ("GET", "HEAD") and rest in SHARED:
            return MountReply(
                200, resources.files("zpkt.app").joinpath(f"static/shell{rest}").read_bytes(), SHARED[rest]
            )
        try:
            if request.method in ("GET", "HEAD"):
                if not door.yours():
                    return _json({"error": "Open the chat in the app, or reload it"}, 401)
                return self._get(rest, request.query)
            if request.method != "POST" or rest not in ("/open", "/say", "/keep", "/why", "/save", "/put-back"):
                return MountReply(404, b"not found", "text/plain")
            if not door.person():
                return _json({"error": "Only this page can do that. Reload it and try again"}, 401)
            return self._post(rest, json.loads(request.read_body(20_000) or b"{}"))
        except ProjectError as why:
            return _json({"error": str(why)}, 409)
        except (ValueError, KeyError, TypeError, AttributeError):
            return _json({"error": "The page asked for something that isn't there"}, 400)

    def _get(self, rest: str, query: dict[str, str]) -> MountReply:
        if rest == "/songs.json":
            return _json(self.page.songs())
        if rest == "/news":
            return _json(self.page.news(int(query["job"]), max(0, int(query.get("from", "0")))))
        if rest == "/versions":
            return _json(self.page.versions(query["song"]))
        if rest == "/now":
            return _json(self.page.now(query["song"]))
        if rest == "/whole":
            return _json(self.page.whole(query["song"], query.get("had", "")))
        if rest.startswith("/outline/") and rest.endswith(".json"):
            file = self.page.files.find(rest[len("/outline/") : -len(".json")])
            try:
                drawn = json.dumps(outline(file, OUTLINE)).encode() if file else None
            except (OSError, RuntimeError):  # it went away, or it is no sound
                drawn = None
            if drawn is None:
                return _json({"error": "This file is not here any more"}, 404)
            return MountReply(200, drawn, "application/json", "private, max-age=86400, immutable")
        if rest.startswith("/sound/") and rest.endswith(".json"):
            file = self.page.sounds.find(rest[len("/sound/") : -len(".json")])
            loud = loud_bars(file, float(query["tempo"])) if file else None
            return _json({"loud": loud} if loud is not None else {"error": "This sound is not here any more"},
                         200 if loud is not None else 404)  # fmt: skip
        if rest.startswith("/sound/") and rest.endswith(".flac"):
            file = self.page.sounds.find(rest[len("/sound/") : -len(".flac")])
            bars = None
            if "bars" in query:
                a, b = (int(x) for x in query["bars"].split("-"))
                bars = (max(1, a), min(max(a, b), a + 63))
            sound = packed(file, bars, float(query.get("tempo", "120"))) if file else None
            if sound is None:
                return _json({"error": "This sound is not here any more. Reload the page"}, 404)
            return MountReply(200, sound, "audio/flac", "private, max-age=86400, immutable")
        return MountReply(404, b"not found", "text/plain")

    def _post(self, rest: str, asked: Row) -> MountReply:
        song = str(asked["song"])
        if rest == "/open":
            return _json(self.page.open(song))
        if rest == "/say":
            return _json({"job": self.page.say(song, str(asked["text"])[:4000], asked.get("here"))})
        if rest == "/save":
            return _json(self.page.talk(song).save(str(asked.get("name") or "")))
        if rest == "/put-back":
            return _json(self.page.put_back(song, int(asked["n"])))
        if rest == "/keep":
            heard = [str(x)[:10] for x in list(asked.get("heard") or [])[:10]]
            return _json({"job": self.page.keep(song, int(asked["id"]), str(asked["name"])[:10], heard)})
        self.page.why(song, int(asked["id"]), str(asked["why"]))
        return _json({"ok": True})
