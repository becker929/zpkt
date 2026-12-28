"""Audit fix 5: the lasting command log, the page secret a write as you needs, the backup before a proposal."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from zpkt.app import web
from zpkt.app.bus import OK, Bus, Command, Spec


def test_every_answered_command_is_kept_with_its_arguments(tmp_path: Path) -> None:
    log = tmp_path / "bus-log.jsonl"
    bus = Bus(log_file=log)
    bus.register("live.run", Spec(handler=lambda cmd: OK, effect="move"))
    bus.register("boom", Spec(handler=lambda cmd: (_ for _ in ()).throw(ValueError("x")), effect="read"))
    bus.submit(Command("live.run", "agent", {"code": "song.tempo = 124"}, group="g1"))
    bus.submit(Command("boom", "cli", {}))
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert lines[0]["kind"] == "live.run" and lines[0]["who"] == "agent" and "song.tempo = 124" in lines[0]["args"]
    assert len(lines[0]["args_sha256"]) == 64 and lines[0]["group"] == "g1"
    assert lines[1]["status"] == 500 and lines[1]["error"]


def test_a_log_that_cannot_be_written_never_stops_a_command(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    bus = Bus(log_file=tmp_path / "file" / "under-a-file.jsonl")
    bus.register("x", Spec(handler=lambda cmd: OK, effect="read"))
    assert bus.submit(Command("x", "you", {}))[0] == 200


def test_the_page_secret_is_made_once_and_private(tmp_path: Path) -> None:
    path = tmp_path / "cfg" / "page-secret"
    a = web.page_secret(path)
    assert a and web.page_secret(path) == a
    assert (path.stat().st_mode & 0o777) == 0o600
    assert web.page_secret(None) is None


def _post(url: str, headers: dict[str, str]) -> int:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        url + "/api/command",
        data=json.dumps({"kind": "nope"}).encode(),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def test_an_origin_alone_is_not_you_once_pages_carry_a_secret(rig: Any, tmp_path: Path) -> None:
    import dataclasses
    import urllib.request

    rig.desk.settings = dataclasses.replace(rig.desk.settings, page_secret_file=tmp_path / "page-secret")
    assert _post(rig.url, {"Origin": rig.url}) == 401  # a forged Origin, no page cookie
    with urllib.request.urlopen(rig.url + "/app/", timeout=10) as r:  # the page sets the cookie
        cookie = r.headers["Set-Cookie"].split(";")[0]
        assert "SameSite=Strict" in r.headers["Set-Cookie"] and "HttpOnly" in r.headers["Set-Cookie"]
    assert _post(rig.url, {"Origin": rig.url, "Cookie": cookie}) == 404  # through to the bus: no such command
    assert _post(rig.url, {"Origin": rig.url, "Cookie": "zpkt_page=wrong"}) == 401


def test_a_token_says_who_asked_on_the_web_server_too(rig: Any, tmp_path: Path, monkeypatch: Any) -> None:
    from zpkt.app import token

    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(tmp_path / "config"))
    seen: list[str] = []
    rig.desk.bus.register("nope", Spec(handler=lambda cmd: (seen.append(cmd.who), OK)[1], effect="read"))
    for who in ("agent", "cli"):
        assert _post(rig.url, {"Authorization": f"Bearer {token.ensure_token(None, who)}"}) == 200
    assert _post(rig.url, {"Origin": rig.url}) == 200
    assert seen == ["agent", "cli", "you"]
