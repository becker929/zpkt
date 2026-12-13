"""Old one-port pages run under a prefix of the app (zpkt.app.legacy), and the studio's homepage at "/"."""

from __future__ import annotations

import importlib.util
import json
import sys
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from tests.app.conftest import Rig
from zpkt.app.legacy import LegacyMount, rewrite_html
from zpkt.app.mounts import MountReply, Request

REPO = Path(__file__).resolve().parents[2]
DATA = bytes(range(256)) * 8


class Old(BaseHTTPRequestHandler):
    """A page written for "/": a link, a media file with byte ranges, a write, a redirect."""

    def do_GET(self) -> None:
        if self.path == "/":
            return self._send(200, b'<a href="/x">x</a> <img src=/m.png> <a href="//cdn/y">', "text/html")
        if self.path == "/old":
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return None
        if self.path == "/m.bin":
            rng = self.headers.get("Range", "")
            if rng:
                a, b = (int(x) for x in rng[6:].split("-"))
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{b}/{len(DATA)}")
                self.send_header("Content-Length", str(b - a + 1))
                self.end_headers()
                self.wfile.write(DATA[a : b + 1])
                return None
            return self._send(200, DATA, "application/octet-stream")
        return self._send(200, self.path.encode(), "text/plain")

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        self._send(200, json.dumps({"got": json.loads(self.rfile.read(n))}).encode(), "application/json")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Home:
    def handle(self, request: Request) -> MountReply:
        return MountReply(200, b"home", "text/html")


def _get(rig: Rig, path: str, headers: dict[str, str] | None = None) -> tuple[int, bytes, dict[str, str]]:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a: object, **k: object) -> None:
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(urllib.request.Request(rig.url + path, headers=headers or {}), timeout=10) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def test_old_page_under_a_prefix(rig: Rig) -> None:
    rig.desk.mounts.add("/old", LegacyMount("/old", Old))
    rig.desk.mounts.add("/old/inner", LegacyMount("/old/inner", Old))
    rig.desk.mounts.set_home(Home())
    assert _get(rig, "/")[1] == b"home"
    code, _, head = _get(rig, "/old")
    assert (code, head["Location"]) == (301, "/old/")
    code, body, head = _get(rig, "/old/")
    assert body == b'<a href="/old/x">x</a> <img src=/old/m.png> <a href="//cdn/y">'
    assert int(head["Content-Length"]) == len(body)
    assert _get(rig, "/old/old")[2]["Location"] == "/old/"
    code, body, head = _get(rig, "/old/m.bin", {"Range": "bytes=10-19"})
    assert (code, body, head["Content-Range"]) == (206, DATA[10:20], f"bytes 10-19/{len(DATA)}")
    assert _get(rig, "/old/m.bin")[1] == DATA
    assert _get(rig, "/old/inner/a?b=1")[1] == b"/a?b=1"  # the longest prefix answers, with the query
    assert rig.post("/old/w", {"a": 1}) == (200, {"got": {"a": 1}})


def test_rewrite_only_rooted_attributes() -> None:
    page = b'<a href=\'/a\'><img SRC="/b"><a href="c"><a href="https://x/y"><script>fetch(\'/api\')</script>'
    assert rewrite_html(page, "/p") == (
        b'<a href=\'/p/a\'><img SRC="/p/b"><a href="c"><a href="https://x/y"><script>fetch(\'/api\')</script>'
    )


def test_studio_reads_the_inventory_tables() -> None:
    spec = importlib.util.spec_from_file_location("studio_under_test", REPO / "contrib/studio/studio.py")
    assert spec is not None and spec.loader is not None
    studio = importlib.util.module_from_spec(spec)
    sys.modules["studio_under_test"] = studio  # its dataclasses look their module up
    spec.loader.exec_module(studio)
    report = (
        "<h2>Current</h2><table><tr><th>Project</th><th>DAW</th><th>Maturity</th><th>Notes</th></tr>"
        "<tr><td><b>HW002 &amp; co</b></td><td>Live</td><td><span></span>100%</td><td>out</td></tr>"
        "<tr><td>HW004</td><td>Live</td><td>-</td><td></td></tr></table><h2>Voices</h2><table><tr><th>Name</th></tr>"
        "<tr><td>a</td></tr></table>"
    )
    [(heading, items)] = studio.projects(report)
    assert heading == "Current"
    assert [(p.name, p.maturity, p.note) for p in items] == [("HW002 & co", 100, "out"), ("HW004", None, "")]
