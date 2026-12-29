"""The pages of zpkt-daw/crates/zpkt-words against Python's: the same taps on both, the same answers, the same files.

It runs as tests/daw/test_words_in_rust.py does. What is asked here is invented, or stands in the repo.
"""

from __future__ import annotations

import json
import os
import random
import re
import stat
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from tests.daw.test_shadow_in_rust import model  # noqa: F401  (a fixture)
from tests.daw.test_words_in_rust import plainly
from tests.daw.words_door import DOOR, Rust, sentences
from zpkt.ableton_live import config
from zpkt.app.adapters.daw import ExamplesMount, PlansMount, SheetMount
from zpkt.app.mounts import Request
from zpkt.daw import from_live, orders, runs, say, sheet

pytestmark = pytest.mark.skipif(not DOOR, reason="ZPKT_WORDS_DOOR names no program")
SEED = int(os.environ.get("ZPKT_SEED", "8"))  # another one taps other things
MOUNTS = {"/daw/examples": ExamplesMount(), "/daw/plans": PlansMount(), "/daw/sheet": SheetMount()}
Row = dict[str, Any]
LIVE = [
    'find_track("Hats").mixer_device.volume.value = 0.85', "song.tempo = 128", "print(1)",
    't = next(t for t in song.tracks if t.name == "Hats")\nt.mixer_device.volume.value -= 0.05\nt.mute = True',
    "song.tracks[1].mixer_device.panning.value = -0.2\nsong.tracks[7].mute = True", "x = song.tracks[0]\nx.delete_clip(1)",
    'find_track("Pad").clip_slots[0].clip.add_new_notes(((60, 0, 1, 100),))', "for t in song.tracks: t.mute = False",
]  # fmt: skip


class Both:
    """The pages of Python and of Rust, each with files of its own that began the same."""

    def __init__(self, folder: Path, patch: pytest.MonkeyPatch) -> None:
        self.folder, self.patch, self.pairs = folder, patch, list[tuple[Any, Any, Any]]()
        env = os.environ | {"ZPKT_DATA_DIR": str(folder / "rust"), "ZPKT_PAGE_SECRET_FILE": str(folder / "secret")}
        self.rust = Rust(env)
        self.url = f"http://127.0.0.1:{self.rust.ask('serve', port=0)}"
        with urllib.request.urlopen(f"{self.url}/daw/plans", timeout=10) as page:
            self.head = {"Cookie": page.headers["Set-Cookie"].split(";")[0], "Origin": self.url}
        patch.setenv("ZPKT_DATA_DIR", str(folder / "python"))
        config.rig.cache_clear()

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        """Python's answer. Rust's is held against it."""
        page = next(page for page in MOUNTS if path.startswith(page))
        rest = path.split("?")[0].removeprefix(page)
        query = dict(part.split("=") for part in path.partition("?")[2].split("&") if part)
        data = None if body is None else json.dumps(body).encode()
        door = SimpleNamespace(yours=lambda: True, person=lambda: True)
        reply = MOUNTS[page].handle(Request(method, path, rest or "/", query, lambda _most: data, door))
        assert reply is not None
        want = (reply.code, told(reply.body))
        asked = urllib.request.Request(self.url + path, data=data, method=method, headers=self.head)
        try:
            with urllib.request.urlopen(asked, timeout=20) as answer:
                got = (answer.status, told(answer.read()))
        except urllib.error.HTTPError as no:
            got = (no.code, told(no.read()))
        self.pairs.append(((method, path, body), steady(want), steady(got)))
        return want[1]

    def files(self, *names: str) -> None:
        """What each of them left behind is the same."""
        for name in names:
            want, got = (self.folder / who / "daw" / name for who in ("python", "rust"))
            assert want.exists() == got.exists(), name
            if want.exists():
                self.pairs.append((name, steady(lines(want)), steady(lines(got))))
                assert stat.S_IMODE(want.stat().st_mode) == stat.S_IMODE(got.stat().st_mode) == 0o600, name

    def done(self) -> None:
        self.rust.end()
        wrong = [(what, *next(apart(want, got))) for what, want, got in self.pairs if want != got]
        told = "\n".join(
            f"{json.dumps(what)[:400]}\n  at {at}\n  python {want!r:.300}\n  rust   {got!r:.300}"
            for what, at, want, got in wrong[:6]
        )
        assert not wrong, f"{len(wrong)} of {len(self.pairs)} differ:\n{told}"


def told(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return body.decode()


def apart(want: Any, got: Any, at: str = "") -> Iterator[tuple[str, Any, Any]]:
    """The places where two values differ."""
    if isinstance(want, dict) and isinstance(got, dict) and list(want) == list(got):
        for key in want:
            yield from apart(want[key], got[key], f"{at}.{key}")
    elif isinstance(want, list) and isinstance(got, list) and len(want) == len(got):
        for n, (one, other) in enumerate(zip(want, got, strict=True)):
            yield from apart(one, other, f"{at}[{n}]")
    elif want != got:
        yield at, want, got


def lines(file: Path) -> list[Any]:
    return [[json.loads(line), list(json.loads(line))] for line in file.read_text().splitlines()]


def steady(value: Any) -> Any:
    """Without times, and with the ids that were made up told by their order."""
    ids = dict[str, str]()
    text = re.sub(r'"t": "20[^"]+[+-]\d{4}"', '"t": "then"', json.dumps(value))
    text = re.sub(r'"(n[0-9a-f]{6}|[0-9a-f]{12})"', lambda m: ids.setdefault(m[0], f'"id{len(ids)}"'), text)
    return json.loads(text)


def written(folder: Path, patch: pytest.MonkeyPatch) -> list[Row]:
    """The same logs for both: every open sentence as a prompt or as a message, with edits that fit, or that don't."""
    chance, known = random.Random(SEED), sentences()
    song = made_up(json.loads(ASKS.read_text())["song"], folder / "asks")
    mixes = [say.mix_of(song), {**say.mix_of(song), "tempo": 100.0}]
    edits = ["Hats.volume=-9dB", "Clap.on=false", "Bass.pan=-0.2", "Pad.volume=-12dB", "Ride.volume@ 0:-6dB 64:-9dB"]

    def lines_for(text: str) -> list[str]:
        rows = orders.taken(song, text)
        made = [e for r in rows for e in r["edits"]]
        fit = orders.lines(song, made) if made else None
        return fit if fit and chance.random() < 0.6 else chance.sample(edits, chance.randint(1, 2))

    calls, asks = list[Row](), list[Row]()
    for n, text in enumerate(known):
        if n % 3 == 0:
            prompts = [text, chance.choice(known)] if chance.random() < 0.2 else [text]
            model = [
                chance.choice([{"lines": lines_for(p)}, {"said": "by how much?"}, {"failed": "late"}]) for p in prompts
            ]
            calls.append({
                "t": f"2026-12-{chance.randint(1, 28):02}T10:00:00-0800", "by": "cli", "command": "set", "prompts": prompts,
                "did": [lines_for(text)] if chance.random() < 0.8 else [], "project": chance.choice(["asks", "HW003", "night", "song 7", ""]),
                "folder": f"/songs/{chance.randint(1, 4)}", "edits_before": chance.sample(edits, 1), "mix": chance.choice([*mixes, None]),
                "model": "small.gguf", "form": chance.choice(["zpkt daw", "zpkt daw", None]), "worked": chance.random() < 0.9,
                "kept": chance.random() < 0.7, "options": [{"prompt": p, **m} for p, m in zip(prompts, model, strict=True)],
            })  # fmt: skip
        elif n % 3 == 1:
            code, tracks = chance.choice(LIVE), chance.choice([{}, {"0": "Kick", "1": "Hats"}])
            made = [{"way": "zpkt daw", "did": lines_for(text)}, {"way": "zpkt daw", "tried": [["; ".join(lines_for(text))]]},
                    {"way": "live", "did": [code], "tracks": tracks}, {"way": "live", "did": [code], "failed": True}]  # fmt: skip
            both = f"{text}. {chance.choice(known)}" if chance.random() < 0.4 else text
            asks.append({"t": "2026-12-01T10:00:00-0800", "from": "app", "session": f"s{chance.randint(1, 9)}", "asked": both,
                         "sound": chance.random() < 0.95, "song": chance.choice([None, "asks", "HW003 drums", "night drive"]),
                         "edits": chance.sample(made, chance.randint(0, 3)), "kept": chance.choice([None, "taken back", "kept"])})  # fmt: skip
    chosen = {"songs": {"hw003": True, "night drive": False, "asks": False}}
    for who in ("python", "rust"):
        patch.setenv("ZPKT_DATA_DIR", str(folder / who))
        config.rig.cache_clear()
        (runs.home() / "plans").mkdir(parents=True)
        for name, rows in (("shadow", calls), ("transcripts", asks)):
            (runs.home() / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        (runs.home() / "plans/locked.json").write_text(json.dumps(chosen))
        song.save()
        runs.register(song)
        assert from_live.write() > 5
    return calls


def test_the_same_taps_on_examples_leave_the_same_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    written(tmp_path, monkeypatch)
    both, chance, page = Both(tmp_path, monkeypatch), random.Random(SEED), "/daw/examples"
    seen, skip = set[str](), list[str]()
    now = both.ask("GET", f"{page}/next.json")
    both.ask("GET", f"{page}/next.json?aside=1")
    own = [
        "hats 3 dB down",
        "mute the clap in bars 9 to 16\nand the pad 2 dB up",
        "make it warmer",
        "add a riser",
        "  ",
    ]
    edits = [
        {"do": "level", "track": "Hats", "by": -3},
        {"do": "mute", "track": "Clap", "bars": [9, 16]},
        {"do": "agent", "part": "a fill"},
    ]
    for _ in range(130):
        example = now.get("example")
        if not example:  # of those set aside, there is none
            now = both.ask("GET", f"{page}/next.json")
            continue
        ident, offered = example["id"], [row["edit"] for row in example["edits"]]
        seen.add(example["why"])
        what, aside = chance.random(), chance.random() < 0.15
        text = chance.choice(own) if chance.random() < 0.3 else ""
        if chance.random() < 0.3:
            both.ask("POST", f"{page}/read", {"id": ident, "written": text or example["asked"]})
            both.ask(
                "POST", f"{page}/read", {"id": ident, "edit": chance.choice([*edits, *offered, {"do": "level"}, 3])}
            )
        if what < 0.6:
            given = chance.choice([offered, offered, offered, [*offered, chance.choice(edits)], [chance.choice(edits)]])
            body = {"id": ident, "answer": "approved", "edits": given, "written": text, "skip": skip, "aside": aside}
        elif what < 0.8:
            body = {"id": ident, "answer": "no edit", "aside": aside}
        elif what < 0.9:
            skip = [*skip, ident][-6:]
            now = both.ask("GET", f"{page}/next.json?skip={','.join(skip)}")
            continue
        else:
            now = both.ask("POST", f"{page}/undo", {})
            continue
        got = both.ask("POST", f"{page}/answer", body)
        now = got if "example" in got else both.ask("GET", f"{page}/next.json")
    for wrong in (
        {},
        [],
        {"id": 3, "answer": "approved"},
        {"id": "x", "answer": "no edit"},
        {"id": "x", "written": "a"},
    ):
        both.ask("POST", f"{page}/answer", wrong)
        both.ask("POST", f"{page}/read", wrong)
    both.files(*(f"examples/{name}.jsonl" for name in ("decisions", "train", "test_yours", "test_agents")))
    both.done()
    kept = lines(tmp_path / "rust/daw/examples/decisions.jsonl")
    assert len(kept) > 60 and len(seen) >= 4 and lines(tmp_path / "rust/daw/examples/train.jsonl")


def test_the_model_is_asked_what_it_was_not_asked_yet(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    model: str,  # noqa: F811
) -> None:
    monkeypatch.setenv("ZPKT_EDIT_MODEL_URL", model)
    written(tmp_path, monkeypatch)
    both, page = Both(tmp_path, monkeypatch), "/daw/examples"
    both.ask("GET", f"{page}/next.json")
    for who in ("python", "rust"):
        file, size = tmp_path / who / "daw/examples/answers.jsonl", -1
        while size < 0 or size != file.stat().st_size:  # until it has nothing to add
            size = file.stat().st_size if file.exists() else -1
            time.sleep(1.5)
    both.ask("GET", f"{page}/next.json")
    both.ask("GET", f"{page}/next.json?aside=1")
    both.files("examples/answers.jsonl")
    both.done()
    assert len(lines(tmp_path / "rust/daw/examples/answers.jsonl")) > 60


def test_the_same_taps_on_plans_leave_the_same_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    both, chance, page = Both(tmp_path, monkeypatch), random.Random(SEED), "/daw/plans"
    known, now = sentences(), both.ask("GET", f"{page}/next.json")
    for _ in range(140):
        plan, what = now.get("plan"), chance.random()
        if not plan or what < 0.05:
            now = both.ask("POST", f"{page}/again", {})
            continue
        steps = [dict(row) for row in plan["steps"]]
        if what < 0.2:
            now = both.ask("POST", f"{page}/undo", {})
            continue
        if what < 0.3:
            now = both.ask("GET", f"{page}/next.json?skip={plan['id']},t3")
            continue
        for row in list(steps):
            if row["edits"] and chance.random() < 0.4:
                edit = row["edits"][0] = dict(row["edits"][0])
                for field in ("by", "hz", "bars"):
                    if field in edit:
                        edit[field] = {"by": -4.5, "hz": 200, "bars": [chance.randint(0, 9), 12]}[field]
                got = both.ask("POST", f"{page}/step", {"text": row["text"], "edits": row["edits"]})
                row |= got.get("step", {})
            elif chance.random() < 0.15:
                row["off"] = True
            elif chance.random() < 0.15:
                steps.remove(row)
        if chance.random() < 0.5:
            got = both.ask("POST", f"{page}/step", {"text": chance.choice(known)})
            steps.insert(chance.randint(0, len(steps)), got.get("step", {"text": "x"}))
        chance.shuffle(steps) if chance.random() < 0.2 else None
        heard = chance.choice(
            [None, {"plan": -1.26, "before": 0}, {"plan": 1, "agent": 2.25, "before": "0"}, {"before": 1}]
        )
        answer = chance.choice(["keep", "keep", "keep", "neither", "no edit", "yes"])
        words = chance.choice(["", "more subtle, mail a@b.co"])
        body = {"id": plan["id"], "answer": answer, "steps": steps, "words": words, "heard": heard}
        got = both.ask("POST", f"{page}/answer", body)
        now = got if "plan" in got else both.ask("GET", f"{page}/next.json")
    first = now["plan"]["id"] if now.get("plan") else "t0"
    for wrong in ({}, [], {"id": first, "answer": "keep", "steps": [3]}, {"id": first, "answer": "keep", "steps": [{}] * 21},
                  {"id": first, "answer": "neither", "heard": [1]}, {"id": first, "answer": "keep", "steps": [{"text": " "}]}):  # fmt: skip
        both.ask("POST", f"{page}/answer", wrong)
    for text in known[::4]:
        both.ask("POST", f"{page}/step", {"text": text})
    both.files("plans/tryout.jsonl")
    both.done()
    assert len(lines(tmp_path / "rust/daw/plans/tryout.jsonl")) > 100


def test_the_same_taps_on_the_sheet_leave_the_same_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    both, page = Both(tmp_path, monkeypatch), "/daw/sheet"
    both.ask("GET", f"{page}/next.json")
    rows = [
        {"id": f"a{n}", "ask": f"é {n}", "options": [{"steps": ["x"], "whose": ["one"]}, {"steps": [], "whose": ["b"]}]}
        for n in range(5)
    ]
    sheet.make("invented", "Which?", rows, 2)
    made = (tmp_path / "python/daw/plans/sheet.json").read_text()
    (tmp_path / "rust/daw/plans/sheet.json").write_text(made)
    for path, body in (
        ("undo", {}), ("answer", {"id": "a0", "good": [0], "words": "gentler é"}), ("answer", {"id": "a0", "good": []}),
        ("answer", {"id": "a1", "good": []}), ("undo", {}), ("answer", {"id": "a1", "good": [1, 0]}),
        ("answer", {"id": "a2", "good": [2]}), ("answer", {"id": "a2", "good": [0, 0]}), ("answer", {"id": "a2", "good": [1.0]}),
        ("answer", {"id": "a2"}), ("answer", {"id": "a2", "good": "0"}), ("answer", {"id": "a2", "good": 1}), ("answer", []),
        ("answer", {"id": "a4", "good": [1]}), ("answer", {"id": "a2", "good": [1]}), ("answer", {"id": "a3", "good": [1]}),
        ("undo", {}), ("undo", {}),
    ):  # fmt: skip
        both.ask("POST", f"{page}/{path}", body)
    both.files("plans/sheet-answers.jsonl")
    both.done()
    assert plainly(sheet.state())["done"] == 3
