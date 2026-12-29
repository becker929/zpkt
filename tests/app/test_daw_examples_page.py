"""The page of examples for the edit model (/daw/examples): on a phone, and closed to everybody but the person."""

from __future__ import annotations

import dataclasses
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest
from scripts.score_plain_edits import ASKS, made_up

from zpkt.app import token
from zpkt.app.adapters.daw import ExamplesMount
from zpkt.daw import examples, runs, say

PAGE = "/daw/examples"
PHONES = [{"width": 375, "height": 667}, {"width": 430, "height": 932}]


@pytest.fixture
def app(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The app with the page, and two invented calls of shadow mode in its log."""
    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(examples, "HOLD_OUT", 10**12)  # neither session is for the test
    rig.desk.settings = dataclasses.replace(rig.desk.settings, page_secret_file=tmp_path / "page-secret")
    rig.desk.mounts.add(PAGE, ExamplesMount())
    mix = say.mix_of(made_up(json.loads(ASKS.read_text())["song"], tmp_path / "asks"))
    calls = [
        ("drop the hats 3 dB", "Hats.volume=-7.5dB", {"lines": ["Hats.volume=-1.5dB"]}),
        (
            "make the pad 2 dB softer, please, because it covers everything else",
            "Pad.volume=-12dB",
            {"said": "how much?"},
        ),
    ]
    file = runs.home() / "shadow.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"t": "2026-12-03T10:00:00-0800", "project": f"invented {n}", "prompts": [asked], "did": [[did]], "mix": mix,
         "edits_before": [], "worked": True, "kept": True, "form": "zpkt daw", "options": [{"prompt": asked, **model}]}
        for n, (asked, did, model) in enumerate(calls)
    ]  # fmt: skip
    file.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return rig


def raw(app: Any, method: str, path: str, headers: dict[str, str], body: Any = None) -> tuple[int, Any, Any]:
    data = None if body is None else json.dumps(body).encode()
    asked = urllib.request.Request(app.url + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(asked, timeout=10) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def test_only_the_page_itself_can_approve(app: Any) -> None:
    code, _page, headers = raw(app, "GET", PAGE, {})
    cookie = {"Cookie": headers["Set-Cookie"].split(";")[0]}
    origin = {"Origin": app.url}
    tokens = {who: {"Authorization": f"Bearer {token.ensure_token(None, who)}"} for who in ("agent", "cli")}
    assert code == 200
    for nobody in ({}, origin, tokens["agent"]):  # the orders are private
        assert raw(app, "GET", f"{PAGE}/next.json", nobody)[0] == 401
    got = json.loads(raw(app, "GET", f"{PAGE}/next.json", cookie)[1])
    ident = got["example"]["id"]
    for path, body in (("/answer", {"id": ident, "answer": "rejected"}), ("/undo", {})):
        for not_the_page in ({}, origin, cookie, *tokens.values(), {**origin, **cookie, **tokens["cli"]}):
            assert raw(app, "POST", PAGE + path, not_the_page, body)[0] == 401
        assert raw(app, "POST", PAGE + path, {**cookie, "Origin": "https://evil.example"}, body)[0] == 403
    assert not (examples.home() / "decisions.jsonl").exists()
    assert raw(app, "POST", f"{PAGE}/answer", {**cookie, **origin}, {"id": ident, "answer": "rejected"})[0] == 200


def test_a_wrong_answer_is_refused_in_words(app: Any) -> None:
    cookie = raw(app, "GET", PAGE, {})[2]["Set-Cookie"].split(";")[0]
    page = {"Cookie": cookie, "Origin": app.url}
    ident = json.loads(raw(app, "GET", f"{PAGE}/next.json", page)[1])["example"]["id"]
    loud = [{"do": "level", "track": "Hats", "by": 9}]
    for body, code in (
        ({"id": ident, "answer": "approved", "edits": loud}, 409), ({"id": ident, "answer": "maybe"}, 409),
        ({"id": "nobody's", "answer": "rejected"}, 409), ({"answer": "rejected"}, 400), ([], 400),
        ({"id": ident, "answer": "approved", "edits": "all"}, 409),
    ):  # fmt: skip
        got = raw(app, "POST", f"{PAGE}/answer", page, body)
        assert got[0] == code and json.loads(got[1])["error"], body


@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_approve_fix_and_undo_on_a_phone(app: Any, browser: Any, viewport: Any) -> None:
    pg = browser.new_context(viewport=viewport).new_page()
    pg.goto(app.url + PAGE)
    pg.get_by_text("“drop the hats 3 dB”").wait_for()
    assert "did different things" in pg.locator("#why").inner_text()
    assert pg.locator("#edit").inner_text() == "Hats 3 dB quieter"
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    keys = pg.locator("#tap button").evaluate_all("all => all.map(b => b.getBoundingClientRect().toJSON())")
    assert len(keys) == 4 and all(
        k["height"] >= 44 and k["width"] >= 44 and k["bottom"] <= viewport["height"] for k in keys
    )

    pg.get_by_role("button", name="Fix").click()
    pg.get_by_label("The words").fill("drop the hats 4 dB")
    pg.get_by_role("button", name="Read the new words").click()
    pg.get_by_role("button", name="Hats 4 dB quieter").click()
    pg.get_by_text("make the pad 2 dB softer").wait_for()
    pg.get_by_role("button", name="Approve").click()
    pg.get_by_text("All done for now").wait_for()
    taught = [json.loads(line)["messages"] for line in (examples.home() / "train.jsonl").read_text().splitlines()]
    assert taught[0][1]["content"] == "drop the Hats 4 dB"
    assert taught[1][2]["content"] == '{"edits":[{"do":"level","track":"Pad","by":-2}]}'

    pg.reload()
    pg.get_by_text("All done for now").wait_for()
    pg.get_by_role("button", name="Undo").click()
    pg.get_by_text("make the pad 2 dB softer").wait_for()
    assert len((examples.home() / "train.jsonl").read_text().splitlines()) == 1
