"""The pages of zpkt daw as the zpkt program serves them (zpkt-daw/crates/zpkt-words): the tests of Python's own pages, on a
phone too, with the Rust server in the app's place. Its program is built as tests/daw/test_words_in_rust.py says."""

from __future__ import annotations

import dataclasses
import json
import os
import socket
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any

import pytest

from tests.app import test_daw_examples_page as of_examples
from tests.app import test_daw_plans_page as of_plans
from tests.app import test_daw_sheet_page as of_sheet
from tests.app.test_daw_examples_page import PHONES, raw
from tests.daw.words_door import DOOR, Rust
from zpkt.daw import runs, sheet

pytestmark = pytest.mark.skipif(not DOOR, reason="ZPKT_WORDS_DOOR names no program")
PAGES = ["/daw/examples", "/daw/plans", "/daw/sheet"]


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ZPKT_PAGE_SECRET_FILE", str(tmp_path / "page-secret"))
    rust = Rust(dict(os.environ))
    yield SimpleNamespace(url=f"http://127.0.0.1:{rust.ask('serve', port=0)}", rust=rust)
    rust.end()


@pytest.fixture
def examples_app(app: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The same two calls and the same message as for Python's page. Their sessions are none that are held out."""
    desk = SimpleNamespace(settings=Settings(), mounts=SimpleNamespace(add=lambda *_: None))
    make = getattr(of_examples.app, "__wrapped__", None) or of_examples.app.__pytest_wrapped__.obj
    make(SimpleNamespace(desk=desk), tmp_path, monkeypatch)
    file = runs.home() / "shadow.jsonl"
    file.write_text(file.read_text().replace("invented 0", "tried 1").replace("invented 1", "tried 4"))
    return app


@dataclasses.dataclass
class Settings:
    page_secret_file: Path | None = None


@pytest.fixture
def sheet_app(app: Any) -> Any:
    sheet.make("invented", "Which of these would you want to hear?", of_sheet.ROWS, 2)
    return app


# ---- who may ask -------------------------------------------------------------------------------------------------------


def test_only_the_page_itself_can_approve(examples_app: Any) -> None:
    of_examples.test_only_the_page_itself_can_approve(examples_app)


def test_a_wrong_answer_is_refused_in_words(examples_app: Any) -> None:
    of_examples.test_a_wrong_answer_is_refused_in_words(examples_app)


def test_only_a_tap_on_the_page_of_plans_counts(app: Any) -> None:
    of_plans.test_only_a_tap_on_the_page_counts(app)


def test_only_a_tap_on_the_sheet_counts(sheet_app: Any) -> None:
    of_sheet.test_only_a_tap_on_the_page_counts(sheet_app)


@pytest.mark.parametrize("page", PAGES)
def test_it_answers_for_its_own_names_and_pages_only(app: Any, page: str) -> None:
    own = {"Host": "mini.tail1.ts.net", "X-Forwarded-Host": "mini.tail1.ts.net", "X-Forwarded-Proto": "https"}
    code, body, headers = raw(app, "GET", page, own)
    assert code == 200 and b"<html" in body
    made = headers["Set-Cookie"]
    assert all(part in made for part in ("zpkt_page=", "HttpOnly", "SameSite=Strict", "Path=/"))
    cookie = {"Cookie": f"a=b; {made.split(';')[0]}"}
    assert raw(app, "GET", page, {"Host": "evil.example"})[0] == 403
    assert raw(app, "GET", f"{page}/next.json", {**cookie, "Host": "evil.example"})[0] == 403
    assert raw(app, "GET", f"{page}/next.json", {"Cookie": "zpkt_page="})[0] == 401
    assert raw(app, "GET", f"{page}/next.json", {**own, **cookie})[0] == 200
    phone = {**own, **cookie, "Origin": "https://mini.tail1.ts.net"}
    assert raw(app, "POST", f"{page}/undo", phone, {})[0] == 200
    for origin in ("https://evil.example", "null", "http://mini.tail1.ts.net", "https://mini.tail1.ts.net:9"):
        assert raw(app, "POST", f"{page}/undo", {**phone, "Origin": origin}, {})[0] == 403, origin
    assert raw(app, "PUT", f"{page}/undo", phone, {})[0] == 404 and raw(app, "GET", f"{page}/other", phone)[0] == 404
    code, body, headers = raw(app, "HEAD", page, own)
    assert code == 200 and body == b"" and int(headers["Content-Length"]) > 1000


def test_what_is_no_request_harms_nobody(app: Any) -> None:
    door = ("127.0.0.1", int(app.url.rsplit(":", 1)[1]))
    page = b"Host: localhost\r\n"
    for asked, code in (
        (b"nonsense\r\n\r\n", b"400"), (b"\xff\xfe\r\n\r\n", b"400"), (b"GET /../etc/passwd HTTP/1.1\r\n" + page + b"\r\n", b"404"),
        (b"POST /daw/plans/undo HTTP/1.1\r\n" + page + b"Content-Length: -4\r\n\r\n", b"400"),
        (b"POST /daw/plans/undo HTTP/1.1\r\n" + page + b"Content-Length: 99999999999\r\n\r\n", b"413"),
        (b"POST /daw/plans/undo HTTP/1.1\r\n" + page + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n", b"411"),
        (b"GET /daw/plans HTTP/1.1\r\n\r\n", b"403"), (b"GET / HTTP/1.1\r\nX: " + b"a" * 100_000 + b"\r\n\r\n", b""),
    ):  # fmt: skip
        with socket.create_connection(door, timeout=10) as line:
            try:
                line.sendall(asked)
                got = line.recv(4096)
            except ConnectionError:
                got = b""
        assert got.split(b" ")[1:2] == ([code] if code else []), asked[:60]
    assert raw(app, "GET", "/daw/plans", {})[0] == 200


def test_what_has_no_page_here_goes_to_the_app(app: Any) -> None:
    seen: list[Any] = []

    class There(BaseHTTPRequestHandler):
        def answer(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, self.headers["Host"], self.headers["Cookie"], body))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for n in range(3):
                self.wfile.write(b"data: %d\n\n" % n)
                self.wfile.flush()

        do_GET = do_POST = answer

        def log_message(self, *_: Any) -> None:
            pass

    there = HTTPServer(("127.0.0.1", 0), There)
    Thread(target=there.serve_forever, daemon=True).start()
    both = SimpleNamespace(
        url=f"http://127.0.0.1:{app.rust.ask('serve', port=0, app=f'127.0.0.1:{there.server_port}')}"
    )
    code, body, _ = raw(both, "GET", "/app/ask?x=1", {"Host": "mini.tail1.ts.net", "Cookie": "a=b"})
    assert code == 200 and body == b"data: 0\n\ndata: 1\n\ndata: 2\n\n"
    big = "x" * 300_000
    assert raw(both, "POST", "/api/command", {}, big)[0] == 200
    assert seen[0] == ("GET", "/app/ask?x=1", "mini.tail1.ts.net", "a=b", b"")
    assert seen[1][1] == "/api/command" and json.loads(seen[1][4]) == big
    assert raw(both, "GET", "/daw/plans", {})[1][:15] == raw(app, "GET", "/daw/plans", {})[1][:15] and len(seen) == 2
    there.shutdown()
    there.server_close()
    assert raw(both, "GET", "/app/ask", {})[0] == 502 and raw(app, "GET", "/app/ask", {})[0] == 404


# ---- on a phone --------------------------------------------------------------------------------------------------------


@pytest.mark.browser
@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_an_answer_in_own_words_on_a_phone(examples_app: Any, browser: Any, viewport: Any) -> None:
    of_examples.test_an_answer_in_own_words_on_a_phone(examples_app, browser, viewport)


@pytest.mark.browser
@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_a_plan_is_changed_heard_and_kept_on_a_phone(app: Any, browser: Any, viewport: Any) -> None:
    of_plans.test_a_plan_is_changed_heard_and_kept_on_a_phone(app, browser, viewport)


@pytest.mark.browser
@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_a_few_taps_on_a_phone(sheet_app: Any, browser: Any, viewport: Any) -> None:
    of_sheet.test_a_few_taps_on_a_phone(sheet_app, browser, viewport)
