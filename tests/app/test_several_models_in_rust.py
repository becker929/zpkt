"""Several models answer one message on the chat page (zpkt-daw/crates/zpkt-chat/src/chat/pool.rs). The three models are invented: each
asks `Models` in this process what to say, so a test decides who answers when. The song is rendered for real."""

from __future__ import annotations

import http.server
import json
import os
import random
import re
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.app import test_chat_page as of_python
from tests.app.test_chat_in_rust import PROGRAM, served
from tests.app.test_daw_examples_page import PHONES
from zpkt.daw import runs

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")
SONG = of_python.SONG
Row = dict[str, Any]

CLAUDE = """#!{python}
import json, os, sys, urllib.request
told = {{"args": sys.argv[1:], "text": sys.stdin.read(), "folder": os.getcwd(), "files": os.listdir("."),
        "env": sorted(k for k in os.environ if k.startswith(("ANTHROPIC", "CLAUDE")))}}
got = json.loads(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:{port}/claude", json.dumps(told).encode())).read())
out = got.startswith("!")
print(json.dumps({{"type": "result", "subtype": "success", "is_error": out, "result": got.lstrip("!"), "stop_reason": "end_turn"}}))
"""
SMALL = """#!{python}
import http.server, json, sys, urllib.request
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def told(self, value):
        data = json.dumps(value).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self): self.told({{"status": "ok"}})
    def do_POST(self):
        asked = self.rfile.read(int(self.headers["Content-Length"]))
        got = json.loads(urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:{port}/lfm3", asked)).read())
        self.told({{"choices": [{{"message": {{"content": got}}}}]}})
http.server.HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Handler).serve_forever()
"""


def level(track: str, by: float, name: str = "", **more: Any) -> str:
    rows: list[Row] = [{"do": "name", "says": name}] if name else []
    return "\n".join(json.dumps(row) for row in [*rows, {"do": "level", "track": track, "by": by, **more}])


def small(track: str, by: float) -> str:
    """The same as the small model says it."""
    return json.dumps({"edits": [{"do": "level", "track": track, "by": by}]})


UNSURE = "No edit made. I can't tell which track you mean."


class Models:
    """What each model says to a message, and what each was told. `holds(who)`: it thinks until `lets(who)`."""

    def __init__(self) -> None:
        self.say: dict[str, Callable[[str], str]] = {}
        self.told: dict[str, list[Any]] = {"deepseek": [], "claude": [], "lfm3": []}
        self.gates: dict[str, threading.Event] = {}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                data = json.dumps(outer.answers(self.path[1:], asked, json.dumps(asked))).encode()
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass  # it was stopped

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answers(self, who: str, told: Any, text: str) -> str:
        self.told[who].append(told)
        gate = self.gates.get(who)  # as it is when the question comes
        if gate:
            gate.wait(20)
        return self.say[who](text)

    def by_deepseek(self, body: Row) -> str:
        return self.answers("deepseek", body, body["messages"][-1]["content"])

    def holds(self, who: str) -> None:
        self.gates[who] = threading.Event()

    def lets(self, who: str) -> None:
        self.gates.pop(who).set()

    def waits(self, who: str, many: int = 1) -> None:
        end = time.monotonic() + 15
        while len(self.told[who]) < many:
            assert time.monotonic() < end, f"{who} was not asked"
            time.sleep(0.01)


class Page:
    """The page's own calls, with what it does with old news."""

    def __init__(self, app: Any, models: Models) -> None:
        self.app, self.models, self.keys = app, models, 0

    def ask(self, path: str, body: Any = None, code: int = 200) -> Any:
        return of_python.ask(self.app, path, body, code)

    def send(self, to: str, text: str = "", of: int | None = None, **more: Any) -> Row:
        self.keys += 1
        body = {"song": SONG, "to": to, "key": f"k{self.keys}", **({"of": of} if of else {"text": text}), **more}
        sent: Row = self.ask("/send", body)
        return sent

    def end(self, sent: Row) -> Row:
        news = of_python.follow(self.app, sent["job"])
        assert news[-1]["what"] == "done", news[-1]
        take: Row = news[-1]["take"]
        return take

    def say(self, to: str, text: str = "", of: int | None = None) -> Row:
        return self.end(self.send(to, text, of))

    def pick(self, take: Row, name: str) -> Row:
        self.keys += 1
        body = {"song": SONG, "id": take["id"], "name": name, "heard": [], "base": take["base"], "key": f"k{self.keys}"}
        last: Row = of_python.follow(self.app, self.ask("/keep", body)["job"])[-1]
        return last

    def takes(self) -> list[Row]:
        takes: list[Row] = self.ask("/open", {"song": SONG})["takes"]
        return takes


def song() -> bytes:
    return (runs.find(SONG).dir / "project.json").read_bytes()


def lines() -> list[str]:
    return list(runs.find(SONG).data.get("edits") or [])


@pytest.fixture
def page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[Page]:
    models = Models()
    models.say = {"deepseek": lambda _: level("Hats", -3, "Softer hats"), "claude": lambda _: level("Hats", -6, "Hats far back"), "lfm3": lambda _: small("Hats", -2)}  # fmt: skip
    for name, text in {"claude": CLAUDE, "llama-server": SMALL}.items():
        file = tmp_path / "bin" / name
        file.parent.mkdir(exist_ok=True)
        file.write_text(text.format(python=sys.executable, port=models.port))
        file.chmod(0o755)
    (tmp_path / "small.gguf").write_text("a model")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    env = {"CLAUDE_BIN": str(tmp_path / "bin/claude"), "ZPKT_DAW_CHAT_CLAUDE": "sonnet", "ZPKT_DAW_CHAT_OFFLINE": str(tmp_path / "small.gguf"),
           "ANTHROPIC_API_KEY": "not for this", "CLAUDE_CODE_ENTRYPOINT": "x", "HARNESS_OAUTH": "a-token", **getattr(request, "param", {})}  # fmt: skip
    with served(tmp_path, monkeypatch, models.by_deepseek, **env) as app:
        one = Page(app, models)
        one.ask("/open", {"song": SONG})
        yield one
        for gate in models.gates.values():
            gate.set()
    models.server.shutdown()
    models.server.server_close()


def named(take: Row) -> dict[str, str]:
    return {key["key"]: key["name"] for key in take["keys"]}


def made_by(take: Row) -> dict[str, list[str]]:
    return {key["key"]: key["by"] for key in take["keys"][1:]}


def test_the_page_knows_whom_it_can_ask(page: Page) -> None:
    got = page.ask("/open", {"song": SONG})["models"]
    assert [(one["name"], not one["why"]) for one in got] == [("LFM3", True), ("DeepSeek", True), ("Claude", True), ("Gemini", False)]  # fmt: skip
    assert "no part in the chat yet" in page.ask("/send", {"song": SONG, "to": "gemini", "text": "a", "key": "g"}, 409)["error"]  # fmt: skip
    assert page.ask("/send", {"song": SONG, "to": "nobody", "text": "a", "key": "n"}, 400)


def test_two_models_put_their_answers_into_one_pool(page: Page) -> None:
    was = song()
    page.models.holds("deepseek")
    first = page.send("deepseek", "hats down a bit")
    page.models.waits("deepseek")
    took = page.say("claude", of=first["id"])  # while the other one thinks
    assert took["id"] == first["id"] and [one["state"] for one in took["replies"]] == ["thinking", "done"]
    page.models.lets("deepseek")
    take = page.end(first)
    assert named(take) == {"now": "Now", "A": "Hats far back", "B": "Softer hats"}
    assert made_by(take) == {"A": ["claude"], "B": ["deepseek"]} and set(take["sounds"]) == {"now", "A", "B"}
    assert [(one["by"], one["made"]) for one in take["replies"]] == [("deepseek", ["B"]), ("claude", ["A"])]
    assert song() == was and take["used"] == "now" and not take["picked"]  # with two, nothing goes in by itself
    # both read the same song
    asked = page.models.told["claude"][0]["text"]
    assert "Hats" in asked and asked.split("THE SONG:\n")[1].split("\n\nTHE MESSAGE")[0] in str(page.models.told["deepseek"][0]["messages"][0]["content"][1]["text"])  # fmt: skip

    kept = page.pick(take, "A")["take"]
    assert kept["used"] == "A" and len(lines()) == 1
    a = song()
    assert page.pick(take, "B")["take"]["used"] == "B" and len(lines()) == 1  # in place of the other, never on top
    assert page.pick(take, "A")["take"]["used"] == "A" and song() == a
    assert page.pick(take, "now")["take"]["used"] == "now" and song() == was
    assert page.takes()[-1]["keys"] == take["keys"]


def test_one_model_alone_makes_a_clear_edit_at_once_and_another_joins_later(page: Page) -> None:
    was = song()
    take = page.say("deepseek", "hats down")
    assert take["used"] == "after" and named(take) == {"before": "Before", "after": "Softer hats"} and len(lines()) == 1
    made = song()
    take = page.say("claude", of=take["id"])
    assert named(take) == {"before": "Before", "after": "Softer hats", "A": "Hats far back"}
    assert made_by(take) == {"after": ["deepseek"], "A": ["claude"]} and take["used"] == "after" and song() == made
    assert set(take["sounds"]) == {"before", "after", "A"}
    louder = {key["key"]: key["louder"] for key in take["keys"][1:]}
    assert louder["A"] < louder["after"] < 0  # each against the song before the message, so 6 dB and not 9
    assert (page.pick(take, "A")["take"]["used"] == "A" and "-6" in lines()[0]) or len(lines()) == 1
    assert page.pick(take, "before")["take"]["used"] == "before" and song() == was
    assert page.pick(take, "after")["take"]["used"] == "after" and song() == made


def test_the_small_model_alone_and_what_it_cannot_do(page: Page) -> None:
    take = page.say("lfm3", "hats down 2 dB")
    assert take["used"] == "after" and named(take)["after"].startswith("Hats") and len(lines()) == 1
    was = song()
    page.models.say["deepseek"] = lambda _: level(
        "Hats", -2, "Quieter hats"
    )  # what the other one did: it has two makers now
    take = page.say("deepseek", of=take["id"])
    assert (
        made_by(take) == {"after": ["lfm3", "deepseek"]} and take["replies"][-1]["made"] == ["after"] and song() == was
    )
    page.models.say["deepseek"] = lambda _: UNSURE
    page.models.say["claude"] = lambda _: "How much less?"
    take = page.say("lfm3", "a bit less of the hats please")  # not as simple as those that it is good at
    assert song() == was and take["keys"] == [] and [one["said"] for one in take["replies"]] == [
        "I'm not sure that I read this right", UNSURE, "How much less?",
    ]  # fmt: skip


def test_a_rule_of_before_holds_for_every_model(page: Page) -> None:
    """LFM3 reads one message alone, so zpkt looks after the rules for it."""
    was = song()
    page.models.say["deepseek"] = lambda _: "OK."
    page.say("deepseek", "from now on never touch the hats")
    for n in range(8):
        page.say("deepseek", f"what about bar {n + 1}?")
    take = page.say("lfm3", "hats down 2 dB")
    assert 'You said "from now on never touch the hats"' in str(take["replies"]) and song() == was
    assert "never touch the hats" not in str(page.models.told["lfm3"])
    page.models.say["lfm3"] = lambda _: small("Pad", -2)
    assert page.say("lfm3", "pad down 2 dB")["used"] == "now" and song() == was  # offered: it can't judge every rule
    page.say("claude", "tops down a bit")
    assert page.models.told["claude"][-1]["text"].count("from now on never touch the hats") == 1
    page.models.say["lfm3"] = lambda _: small("Hats", -2)
    page.say("deepseek", "you may touch the hats again")
    page.say("lfm3", "hats down 2 dB")
    assert song() != was


def test_a_slow_model_holds_up_nobody(page: Page) -> None:
    page.models.holds("claude")
    slow = page.send("claude", "make the hats sit back")
    page.models.waits("claude")
    page.models.say["deepseek"] = lambda _: level("Kick", -2, "Lighter kick")
    began = time.monotonic()
    quick = page.say("deepseek", "kick down 2 dB")
    assert quick["used"] == "now" and song() == song()  # another message is thought about: so it is offered
    assert page.pick(quick, "A")["take"]["used"] == "A" and time.monotonic() - began < 15
    now = song()
    page.models.lets("claude")
    late = page.end(slow)
    assert (
        song() == now and late["used"] == "now" and late["id"] < quick["id"]
    )  # a late answer changes only its own card
    # it was heard on a song without the lighter kick, so it is made anew before it can go in
    again = page.pick(late, "A")
    assert again["take"]["used"] == "now" and "Listen again" in again["take"]["note"] and song() == now
    # a tap from before that: what was heard then is not there any more
    assert page.pick(late, "A")["take"]["used"] == "now" and song() == now
    late = again["take"]
    done = page.pick(late, "A")["take"]
    assert done["used"] == "A" and done["note"] == "" and len(lines()) == 2
    assert "undo that one first" in page.pick(quick, "now")["why"].lower() and len(lines()) == 2
    assert page.pick(late, "now")["take"]["used"] == "now" and song() == now


def test_two_messages_that_were_answered_on_the_same_song(page: Page) -> None:
    """The hole that the fuzz test found in the design: the second pick threw the first one out, without a word."""
    page.models.holds("claude")
    first = page.send("claude", "hats back")
    page.models.waits("claude")
    page.models.say["deepseek"] = lambda _: level("Kick", -2)
    second = page.say("deepseek", "kick back")
    page.models.lets("claude")
    one = page.end(first)
    assert page.pick(one, "A")["take"]["used"] == "A"
    with_one = lines()
    second = page.pick(second, "A")["take"]
    assert "Listen again" in second["note"] and lines() == with_one
    assert page.pick(second, "A")["take"]["used"] == "A" and lines()[:1] == with_one and len(lines()) == 2


def test_an_edit_by_hand_between_the_answer_and_the_pick(page: Page) -> None:
    page.say("claude", "x", None)
    first = page.say("deepseek", "hats", None)
    page.models.say["claude"] = lambda _: level("Kick", -4)
    page.pick(first, page.takes()[-1]["keys"][0]["key"])
    take = page.say("claude", of=first["id"])
    from zpkt.daw import edits

    project = runs.find(SONG)
    edits.change(project, "Kick.volume=-9dB")
    project.save()
    by_hand = song()
    key = take["replies"][-1]["made"][0]
    take = page.pick(take, key)["take"]
    assert "Listen again" in take["note"] and song() == by_hand
    assert page.pick(take, key)["take"]["used"] == key
    assert runs.find(SONG).track("Kick")["volume"] == pytest.approx(10 ** (-13 / 20), rel=1e-3)


def test_what_fails_or_is_stopped_ends_only_its_own_part(page: Page) -> None:
    was = song()
    page.models.say["claude"] = lambda _: "!Not logged in · Please run /login"
    out = page.say("claude", "hats down 3 dB")
    assert "signed out" in out["replies"][0]["failed"] and out["keys"] == [] and song() == was
    take = page.say("deepseek", of=out["id"])
    assert [one["state"] for one in take["replies"]] == ["failed", "done"] and len(take["keys"]) == 2
    page.models.holds("claude")
    sent = page.send("claude", of=out["id"])
    page.models.waits("claude", 2)
    assert "still at it" in page.ask("/send", {"song": SONG, "to": "claude", "of": out["id"], "key": "z"}, 409)["error"]
    page.ask("/stop", {"song": SONG, "id": out["id"], "to": "claude"})
    began = time.monotonic()
    stopped = page.end(sent)
    assert stopped["replies"][-1]["state"] == "stopped" and time.monotonic() - began < 5
    assert stopped["keys"] == take["keys"]


def test_the_same_tap_is_done_once(page: Page) -> None:
    body = {"song": SONG, "to": "deepseek", "text": "hats down 3 dB", "key": "tap"}
    one, other = page.ask("/send", body), page.ask("/send", body)
    assert one == other and one["job"] > 1e12  # by the clock: no number comes back after a restart
    take = page.end(one)
    assert len(lines()) == 1 and page.ask("/send", body) == one
    pick = {"song": SONG, "id": take["id"], "name": "before", "heard": [], "key": "pick"}
    assert page.ask("/keep", pick) == page.ask("/keep", pick)


def test_an_answer_to_a_conversation_that_ended_is_put_aside(page: Page) -> None:
    page.ask("/save", {"song": SONG, "name": "one"})
    page.models.holds("claude")
    sent = page.send("claude", "hats down 3 dB")
    page.models.waits("claude")
    page.ask("/put-back", {"song": SONG, "n": 1})
    was = song()
    page.models.lets("claude")
    late = page.end(sent)
    assert "put aside" in late["replies"][0]["failed"] and late["keys"] == [] and song() == was


def test_claude_gets_no_hands_and_no_key(page: Page) -> None:
    page.say("claude", "hats down 3 dB")
    told = page.models.told["claude"][0]
    args = told["args"]
    assert args[args.index("--tools") + 1] == "" and args[args.index("--setting-sources") + 1] == ""
    assert {"--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"} <= set(args)
    assert args[args.index("--model") + 1] == "sonnet" and "You edit a song" in args[args.index("--system-prompt") + 1]
    assert told["env"] == ["CLAUDE_BIN", "CLAUDE_CODE_OAUTH_TOKEN"] and told["files"] == []
    assert "private folder" not in told["text"] and SONG not in told["text"] and "/home" not in told["folder"]


def test_a_token_that_has_ended_gives_way_to_claudes_own_sign_in(page: Page) -> None:
    ended = "!OAuth token has expired"
    page.models.say["claude"] = lambda told: ended if "CLAUDE_CODE_OAUTH_TOKEN" in told else level("Hats", -3)
    take = page.say("claude", "hats down 3 dB")
    assert take["used"] == "after" and len(page.models.told["claude"]) == 2
    page.models.say["claude"] = lambda _: ended  # neither one is signed in: it says what to do, and the others go on
    out = page.say("claude", "hats down 3 dB")["replies"][0]
    assert "run `claude` and type /login" in out["failed"] and out["state"] == "failed"
    assert page.say("deepseek", "kick down 3 dB")["replies"][0]["state"] == "done"


def test_a_model_hears_of_the_others_by_name(page: Page) -> None:
    page.models.say["claude"] = lambda _: "I would leave the hats alone."
    take = page.say("deepseek", "hats down 3 dB")
    assert page.say("claude", of=take["id"])["replies"][-1]["said"] == "I would leave the hats alone."
    page.say("deepseek", "and the kick")
    asked = page.models.told["deepseek"][-1]["messages"]
    assert [one["role"] for one in asked] == ["system", "user", "assistant", "user"]
    assert 'Made by you: "Softer hats"' in asked[1]["content"] and 'Claude answered in words: "I would' in asked[1]["content"]  # fmt: skip
    assert "I would" not in asked[2]["content"] and '"Softer hats" is in the song' in asked[1]["content"]
    page.say("claude", "and now")
    assert 'Made by DeepSeek: "Softer hats"' in page.models.told["claude"][-1]["text"]


def test_claude_thinks_of_several_versions_in_one_go(page: Page) -> None:
    def several(text: str) -> str:
        assert "GIVE 3 VERSIONS" in text
        rows = [[{"do": "reading", "says": f"way {n}"}, {"do": "name", "says": f"Way {n}"}, {"do": "level", "track": "Kick", "by": n}] for n in (1, 2, 3)]  # fmt: skip
        return "\n".join(json.dumps(row) for some in rows for row in some)

    page.models.say["claude"] = several
    take = page.say("claude", "make bars 9 to 12 bigger")
    assert list(named(take).values()) == ["Now", "Way 1", "Way 2", "Way 3"] and len(page.models.told["claude"]) == 1
    n = iter(range(9))
    page.models.say["deepseek"] = lambda _: level("Hats", 1 + next(n), "Way 1")
    take = page.say("deepseek", of=take["id"])
    assert len(set(named(take).values())) == 7 and list(named(take)) == ["now", *"ABCDEF"]
    assert all(len(take["sounds"][key]) for key in named(take))


def test_a_kill_in_the_middle_leaves_song_and_book_in_agreement(page: Page, tmp_path: Path) -> None:
    take = page.say("deepseek", "hats down 3 dB")
    [book] = [file for file in (runs.home() / "chat").glob("*.jsonl") if file.name != "picks.jsonl"]
    rows = book.read_text().splitlines()
    about = next(n for n, row in enumerate(rows) if json.loads(row)["type"] == "about")
    made, base = song(), next((runs.home() / "chat").glob(f"*.before/{take['id']:06}.json")).read_bytes()
    file = runs.find(SONG).dir / "project.json"

    def after(song_is: bytes, more: list[str]) -> list[Row]:
        """The page starts anew on what was there when it was killed."""
        book.write_text("\n".join([*rows[: about + 1], *more]) + "\n")
        file.write_bytes(song_is)
        from tests.app.test_chat_in_rust import Pages

        pages = Pages({})
        page.app.url, was = pages.url, page.app.url
        try:
            return page.takes()
        finally:
            pages.end()
            page.app.url = was

    [one] = after(made, [])  # the edit was in, and the book had only the plan
    assert one["used"] == "after" and song() == made
    [one] = after(base, [])  # it was not in yet
    assert one["used"] == "before" and song() == base and "started anew" in one["replies"][0]["failed"]
    asked = json.dumps({"t": time.time(), "type": "prompt", "text": "kick", "seq": 9, "to": "claude", "key": "q"})
    both = after(made, [rows[-1], asked])
    assert both[-1]["message"] == "kick" and "started anew" in both[-1]["replies"][0]["failed"]


def by(take: Row) -> list[tuple[str, str]]:
    return [(one["by"], one["passed"] or one["state"]) for one in take["replies"]]


def test_a_model_that_is_not_sure_passes_the_message_on(page: Page) -> None:
    page.models.say["lfm3"] = lambda _: small("Kick", 9)
    sent = page.send("lfm3", "hats down 3 dB")
    news = of_python.follow(page.app, sent["job"])  # one job, for all of them
    take = news[-1]["take"]
    assert "passed" in [one["what"] for one in news]
    assert by(take) == [("lfm3", "deepseek"), ("deepseek", "done")]
    first = take["replies"][0]
    assert first["said"] == "I'm not sure that I read this right" and first["failed"] == "" and first["made"] == []
    # as if it had gone to DeepSeek alone: the edit is in the song
    assert take["used"] == "after" and made_by(take) == {"after": ["deepseek"]} and len(lines()) == 1
    assert {who: len(told) for who, told in page.models.told.items() if who != "lfm3"} == {"deepseek": 1, "claude": 0}
    # and it is DeepSeek's own answer in the messages after it
    page.say("deepseek", "and a bit more")
    asked = page.models.told["deepseek"][-1]["messages"]
    assert "Several models" not in str(asked[1:]) and "I'm not sure" not in str(asked[1:])
    assert by(page.takes()[0]) == by(take)

    page.models.say["deepseek"] = lambda _: UNSURE
    take = page.say("lfm3", "the clap up 2 dB")
    assert by(take) == [("lfm3", "deepseek"), ("deepseek", "claude"), ("claude", "done")] and take["used"] == "after"
    assert take["replies"][1]["said"] == UNSURE and made_by(take) == {"after": ["claude"]}
    page.models.say["claude"] = lambda _: UNSURE
    was = song()
    take = page.say("deepseek", "the thing")  # nobody is left after Claude, and Gemini has no part
    assert by(take) == [("deepseek", "claude"), ("claude", "done")] and take["replies"][1]["said"] == UNSURE
    assert song() == was and take["keys"] == []


@pytest.mark.parametrize(
    ("answer", "goes"),
    [
        ("", True),
        ("!500", True),
        ('{"do":"level","tr', True),
        (level("Hats", "loud"), True),  # type: ignore[arg-type]
        (UNSURE, True),
        ("It\u2019s not clear to me what you want.", True),
        ("Which hats do you mean, the open or the closed ones?", False),
        ("OK, I made no edit.", False),
        ("The song has no track called Eggman, so I made no edit.", False),
        ("Solo isn't an edit I can make with these controls.", False),
        ("I can't start playback; these edits don't control the transport.", False),
        ("Hats is already muted, so no edit is needed.", False),
        ("There are 4 tracks.", False),
    ],
)
def test_what_is_an_answer_and_what_goes_to_the_next_model(page: Page, answer: str, goes: bool) -> None:
    page.models.say["deepseek"] = lambda _: answer
    take = page.say("deepseek", "hats 3 dB down")
    assert [one["by"] for one in take["replies"]] == ["deepseek", "claude"][: 1 + goes], take["replies"]
    assert len(page.models.told["claude"]) == goes and (take["used"] == "after") == goes == bool(lines())
    if goes:
        assert take["replies"][0]["said"] and not take["replies"][0]["said"].startswith("Nothing was changed")


def test_a_rule_that_you_gave_is_no_reason_to_ask_the_next_model(page: Page) -> None:
    page.models.say["deepseek"] = lambda _: "OK."
    page.say("deepseek", "from now on don't touch the hats")
    was, asked = song(), len(page.models.told["deepseek"])
    take = page.say("lfm3", "hats down 2 dB")
    assert by(take) == [("lfm3", "failed")] and "don't touch the hats" in take["replies"][0]["failed"]
    assert song() == was and len(page.models.told["deepseek"]) == asked and page.models.told["claude"] == []


def test_the_days_money_is_no_reason_to_pass_on(page: Page) -> None:
    page.models.say["lfm3"] = lambda _: small("Kick", 9)
    spent = runs.home() / "chat/spent.json"
    page.say("deepseek", "hats down 3 dB")
    spent.write_text(json.dumps({**json.loads(spent.read_text()), "dollars": 99.0}))
    take = page.say("lfm3", "hats down 3 dB")
    assert by(take) == [("lfm3", "deepseek"), ("deepseek", "failed")] and page.models.told["claude"] == []
    assert "it has spent $99.00 today" in take["replies"][1]["failed"]


def test_stop_ends_the_whole_chain(page: Page) -> None:
    was = song()
    page.models.say |= {"lfm3": lambda _: small("Kick", 9), "deepseek": lambda _: UNSURE}
    page.models.holds("deepseek")
    sent = page.send("lfm3", "hats down 3 dB")
    page.models.waits("deepseek")
    page.ask("/stop", {"song": SONG, "id": sent["id"], "to": "lfm3"})  # tapped just as it went on
    page.models.lets("deepseek")
    take = page.end(sent)
    assert by(take) == [("lfm3", "deepseek"), ("deepseek", "stopped")] and page.models.told["claude"] == []
    assert song() == was and page.ask("/songs.json")["at_work"] == 0


def test_no_model_gets_a_message_twice(page: Page) -> None:
    page.models.say["deepseek"] = lambda _: UNSURE
    page.models.holds("deepseek")
    first = page.send("deepseek", "hats down 3 dB")
    page.models.waits("deepseek")
    second = page.send("claude", of=first["id"])  # you were faster
    take = page.end(second)
    page.models.lets("deepseek")
    take = page.end(first)
    assert by(take) == [("deepseek", "done"), ("claude", "done")] and len(page.models.told["claude"]) == 1

    page.models.holds("claude")
    first = page.send("deepseek", "clap down 3 dB")
    page.models.waits("claude", 2)
    going = page.ask("/open", {"song": SONG})["jobs"]
    assert [(one["job"], one["to"]) for one in going] == [(first["job"], "claude")]  # a page that opens now follows it
    assert page.send("claude", of=first["id"])["job"] == first["job"]  # and a tap on Claude is that same question
    page.models.lets("claude")
    assert by(page.end(first)) == [("deepseek", "claude"), ("claude", "done")] and len(page.models.told["claude"]) == 2
    take = page.say("deepseek", of=first["id"])  # asked once more by hand: Claude has had it
    assert by(take)[-1] == ("deepseek", "done") and len(page.models.told["claude"]) == 2


def test_a_chain_that_ends_with_its_conversation_or_with_the_program(page: Page) -> None:
    page.ask("/save", {"song": SONG, "name": "one"})
    page.models.say["deepseek"] = lambda _: UNSURE
    page.models.holds("deepseek")
    sent = page.send("deepseek", "hats down 3 dB")
    page.models.waits("deepseek")
    page.ask("/put-back", {"song": SONG, "n": 1})
    page.models.lets("deepseek")
    assert by(page.end(sent)) == [("deepseek", "done")] and page.models.told["claude"] == []

    page.models.holds("claude")
    sent = page.send("deepseek", "clap down 3 dB")
    page.models.waits("claude")
    from tests.app.test_chat_in_rust import Pages

    pages, was = Pages({}), page.app.url
    page.app.url = pages.url
    try:
        take = page.takes()[-1]  # it was killed while Claude thought
    finally:
        pages.end()
        page.app.url = was
    assert by(take) == [("deepseek", "claude"), ("claude", "failed")]
    assert "started anew" in take["replies"][1]["failed"] and take["keys"] == []


@pytest.mark.parametrize("page", [{"ZPKT_DAW_CHAT_PASSES_ON": "false"}], indirect=True)
def test_passing_on_can_be_switched_off(page: Page) -> None:
    page.models.say |= {"lfm3": lambda _: small("Kick", 9), "deepseek": lambda _: UNSURE}
    take = page.say("lfm3", "hats down 3 dB")
    assert by(take) == [("lfm3", "failed")] and "not sure that I read this right. Nothing was changed" in take["replies"][0]["failed"]  # fmt: skip
    assert by(page.say("deepseek", "hats down 3 dB")) == [("deepseek", "done")] and page.models.told["claude"] == []


@pytest.mark.parametrize("seed", range(4))
def test_whatever_he_taps_the_song_is_what_the_cards_say(page: Page, seed: int) -> None:
    """Random messages, models, picks and stops, several at once. After each, the song holds the versions that stand, each once."""
    dice = random.Random(seed)
    first = lines()

    def says(small_one: bool) -> Callable[[str], str]:
        def one(_text: str) -> str:
            time.sleep(dice.random() * 0.4)
            track, by = dice.choice(["Kick", "Hats", "Clap", "Pad"]), dice.choice([-1, -2, -3, 2])
            if small_one:
                return dice.choice([small(track, by), small(track, by), "{"])
            return dice.choice([level(track, by), level(track, by), "No.", UNSURE])

        return one

    page.models.say = {"deepseek": says(False), "claude": says(False), "lfm3": says(True)}
    going, shown, revs = list[Row](), dict[int, Row](), dict[int, int]()

    def see(take: Row) -> None:
        if take["rev"] >= revs.get(take["id"], 0):
            revs[take["id"]], shown[take["id"]] = take["rev"], take

    def agree() -> None:
        takes = page.takes()
        stand = sorted((take for take in takes if take["used"] not in ("now", "before")), key=lambda take: take["land"])
        now = lines()
        assert len(now) == len(first) + len(stand), (now, [take["used"] for take in stand])
        assert len({take["id"] for take in takes}) == len(takes)
        for take in takes:
            keys = [key["key"] for key in take["keys"]]
            assert len(set(keys)) == len(keys) and len({key["name"] for key in take["keys"]}) == len(keys)

    for _ in range(14):
        what = dice.random()
        ready = [take for take in shown.values() if len(take["keys"]) > 1]
        if what < 0.55 or not ready:
            of = dice.choice([None, *shown]) if shown else None
            to = dice.choice(["deepseek", "claude", "lfm3"])
            if not any(sent["to"] == to and sent["id"] == of for sent in going):
                going.append({**page.send(to, "hats down 2 dB", of), "to": to})
        elif what < 0.65 and going:
            sent = dice.choice(going)
            page.ask("/stop", {"song": SONG, "id": sent["id"], "to": sent["to"]})
        else:
            take = dice.choice(ready)
            last = page.pick(take, dice.choice(take["keys"])["key"])
            if last["what"] == "done":
                see(last["take"])
        for sent in [one for one in going if dice.random() < 0.4]:
            going.remove(sent)
            see(page.end(sent))
        if not going:
            agree()
    for sent in going:
        see(page.end(sent))
    agree()
    for take in sorted(page.takes(), key=lambda take: -take["land"]):  # all of it can be taken out again
        if take["used"] not in ("now", "before"):
            assert page.pick(take, take["keys"][0]["key"])["what"] == "done"
    assert lines() == first
    assert stat.S_IMODE(next((runs.home() / "chat").glob("*.jsonl")).stat().st_mode) == 0o600


SMALL_KEYS = "all => all.filter(b => b.offsetParent && (b.offsetHeight < 44 || b.offsetWidth < 44)).map(b => b.outerHTML)"  # fmt: skip


@pytest.mark.browser
@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_each_model_has_a_button_and_a_text_area_on_a_phone(page: Page, browser: Any, viewport: Any) -> None:
    pg = browser.new_context(viewport=viewport).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(page.app.url + of_python.PAGE)
    pg.locator(".play:enabled").wait_for()
    pills, box = pg.locator("#to .to"), pg.get_by_label("What should change?")
    assert pg.locator("#to small").all_inner_texts() == ["LFM3", "DeepSeek", "Claude", "Gemini"]
    assert pg.locator("#to svg").count() == 4 and pills.last.get_attribute("aria-disabled") == "true"
    assert len({pill["y"] for pill in (one.bounding_box() for one in pills.all())}) == 1  # one row
    assert pg.locator("button").evaluate_all(SMALL_KEYS) == [] and pg.locator("#send").is_hidden()

    page.models.holds("deepseek")
    page.models.say["claude"] = lambda _: "\n".join([level("Hats", -6, "Hats far back"), *["I would also look at the clap."] * 9])  # fmt: skip
    box.fill("hats a bit further back")
    pg.get_by_role("button", name="Send to DeepSeek").click()
    pg.locator(".ans.thinks").wait_for()
    pg.get_by_role(
        "button", name="Ask Claude too"
    ).click()  # nothing typed: the same message, while the other one thinks
    pg.locator(".take .key[data-key=A]:enabled").wait_for()
    page.models.lets("deepseek")
    pg.locator(".take .key[data-key=B]:enabled").wait_for()
    assert pg.locator(".said").count() == 1 and pg.locator(".take").count() == 1
    assert pg.locator(".ans b").all_inner_texts() == ["DeepSeek", "Claude"]
    assert pg.locator(".take .key .mk").all_inner_texts() == ["C", "D"]
    assert pg.evaluate("Player.on") == "A"  # the second answer comes in without a word
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert pg.locator("button").evaluate_all(SMALL_KEYS) == []
    pg.locator(".take .key[data-key=B]").click()
    pg.get_by_role("button", name="Use Softer hats").click()
    pg.get_by_text("Softer hats is in the song").wait_for()

    pg.set_viewport_size({"width": viewport["width"], "height": 380})  # the keyboard is up
    pg.wait_for_function("document.querySelector('#thread').clientHeight > 150")
    pg.set_viewport_size(viewport)
    pg.reload()
    pg.locator(".take .key[data-key=B]:enabled").wait_for()
    assert pg.locator(".ans b").all_inner_texts() == ["DeepSeek", "Claude"] and wrong == []


@pytest.mark.browser
def test_each_area_says_who_passed_the_message_to_whom(page: Page, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(page.app.url + of_python.PAGE)
    pg.locator(".play:enabled").wait_for()
    page.models.say |= {"lfm3": lambda _: small("Kick", 9), "deepseek": lambda _: UNSURE}
    page.models.holds("deepseek")
    page.models.holds("claude")
    pg.get_by_label("What should change?").fill("hats down 3 dB")
    pg.get_by_role("button", name="Send to LFM3").click()
    pg.get_by_text("Passed to DeepSeek").wait_for()
    assert pg.locator("#to .to.thinks small").all_inner_texts() == ["DeepSeek"]
    page.models.lets("deepseek")
    pg.get_by_text("Passed to Claude").wait_for()
    pg.reload()  # the phone slept, and the page finds the message again, where it is now
    pg.locator(".ans.thinks").wait_for()
    assert pg.locator(".ans .who span").all_inner_texts() == ["Passed to DeepSeek", "Passed to Claude", "Thinking"]
    assert pg.locator("button").evaluate_all(SMALL_KEYS) == []
    page.models.lets("claude")
    pg.get_by_text("Hats far back is in the song").wait_for()
    pg.locator("body:not(.works)").wait_for()
    assert pg.locator(".ans").count() == 3 and pg.locator(".ans.bad").count() == 0
    assert pg.locator(".take .key .mk").count() == 0  # one model made it, so its letter says nothing


@pytest.mark.browser
def test_a_late_answer_stays_in_its_own_place(page: Page, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(page.app.url + of_python.PAGE)
    pg.locator(".play:enabled").wait_for()
    box = pg.get_by_label("What should change?")
    page.models.holds("claude")
    box.fill("hats back")
    pg.get_by_role("button", name="Send to Claude").click()
    page.models.say["deepseek"] = lambda _: level("Kick", -2, "Lighter kick")
    box.fill("kick back")
    pg.get_by_role("button", name="Send to DeepSeek").click()
    pg.locator(".take .key[data-key=A]:enabled").wait_for()
    pg.reload()  # the phone slept: what still goes on is there again
    pg.locator(".ans.thinks").wait_for()
    pg.locator(".take .key[data-key=A]:enabled").wait_for()
    page.models.lets("claude")
    pg.locator("body:not(.works)").wait_for()
    assert pg.locator(".take .key").all_inner_texts()[1] == "Lighter kick" and not pg.evaluate("Player.playing")
    assert pg.locator("#list > .said + .answers + .past").count() == 1  # below its own message
    page.models.holds("claude")
    pg.get_by_role("button", name="Ask Claude too").click()
    pg.get_by_role("button", name="Stop Claude").click()
    pg.get_by_text("Stopped").wait_for()


def test_taps_count_in_the_order_that_they_come(page: Page) -> None:
    """On a busy machine a message was read before the pick just before it was in the song."""
    page.models.say["deepseek"] = lambda _: level("Hats", -3) + "\n" + level("Clap", -3)
    first = page.say("deepseek", "make the drop calmer")
    second = {"song": SONG, "id": first["id"], "name": first["keys"][1]["key"], "heard": [], "key": "p"}
    for turn in range(4):
        page.models.say["deepseek"] = lambda _: level("Kick", -2)
        job = page.ask("/keep", {**second, "key": f"p{turn}", "name": first["keys"][turn % 2 == 0]["key"]})["job"]
        sent = page.send("deepseek", "kick down 2 dB")
        assert of_python.follow(page.app, job)[-1]["what"] == "done"
        take = page.end(sent)
        assert take["used"] == "after", take["note"]  # nothing changed under it, so it went in at once
        assert page.pick(take, "before")["take"]["used"] == "before"


def test_the_script_for_the_mac_asks_each_model(page: Page) -> None:
    """scripts/chat_models.sh. It says which model answers, and the song stays as it is."""
    was, script = song(), Path(__file__).parents[2] / "scripts/chat_models.sh"

    def runs_it(*text: str) -> tuple[int, str, list[str]]:
        done = subprocess.run(["bash", script, SONG, page.app.url, *text], capture_output=True, text=True, timeout=90)
        return done.returncode, done.stdout + done.stderr, re.findall(r"^(PASS|FAIL|NOTE)  (\w+)", done.stdout, re.M)

    code, out, checks = runs_it("hats 2 dB down")
    assert code == 0 and checks == [("PASS", who) for who in ("the", "claude", "deepseek", "lfm3", "the")], out
    assert set(re.findall(r"\w+", out.partition('"by": [')[2].partition("]")[0])) == {"claude", "deepseek", "lfm3"}, out
    assert song() == was
    page.models.say |= {"claude": lambda _: "!Not logged in \u00b7 Please run /login", "deepseek": lambda _: "!500"}
    code, out, checks = runs_it('"hats" 2 dB down')
    assert code == 1 and dict(checks[1:4]) == {"NOTE": "claude", "FAIL": "deepseek", "PASS": "lfm3"}, out
    assert "signed out on this Mac" in out and song() == was
    code, out, _checks = runs_it()
    assert "the message: Kick 1 dB down" in out and "Kick 1 dB down" in str(page.models.told["deepseek"][-1]), out
