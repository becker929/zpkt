"""The app's test rig: the app started in this process on FakeLive, a fake meter and free ports.

Live is a FakeLive handed straight to the app's connections (no TCP port), the MiniLab is zpkt.ableton_live.testing's fake, the
meter is a queue of made-up datagrams, and every file lives in tmp_path. Nothing here reaches the running desk
(:8985-8987), Anthony's files, a MiniLab or the real Live.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from zpkt.ableton_live import config, desk_pager
from zpkt.ableton_live.testing import FakeLive, MiniLab_3, hw002_like
from zpkt.app import desk as desk_module
from zpkt.app import web
from zpkt.app.connections import LiveConnections


def made_up_analysis() -> dict:
    """An analysis.json in the shape analyze.py writes (every key the page draws), with made-up numbers."""
    centers = [round(20.0 * 2 ** (k / 6), 2) for k in range(61)]

    def section(a: float, b: float, lufs: float) -> dict:
        return {
            "from_s": a,
            "to_s": b,
            "lufs": lufs,
            "spec": [-30.0 - k * 0.3 for k in range(61)],
            "side_spec": [-40.0 - k * 0.3 for k in range(61)],
            "peak_db": -0.5,
            "crest_db": 9.0,
            "width_db": -12.0,
            "bass_corr": 0.98,
        }

    sources = {}
    for sid, label, lufs in (
        ("A", "Original", -9.0),
        ("B", "Recipe", -10.0),
        ("C1", "KSMS", -12.0),
        ("C2", "BSLS", -11.0),
        ("C3", "Hedon", -11.5),
        ("C4", "Patriotic", -13.0),
    ):
        ref = sid.startswith("C")
        dur = 30.0 if ref else 60.0
        secs = (
            {"drop": section(0.0, dur, lufs)}
            if ref
            else {"build": section(0.0, 24.0, lufs - 3), "drop": section(24.0, dur, lufs)}
        )
        ts = [t + 1.5 for t in range(int(dur) - 1)]
        sources[sid] = {
            "duration_s": dur,
            "sr": 44100,
            "sections": secs,
            "timeline": {
                "t": ts,
                "lufs": [lufs] * len(ts),
                "crest": [9.0] * len(ts),
                "width": [-12.0] * len(ts),
                "bass_corr": [0.98] * len(ts),
            },
            "bands": {k: [-6.0] * len(ts) for k in ("low", "mid", "high")},
            "env": [0.3] * int(dur * 20),
            "peak_db": -0.5,
            "id": sid,
            "label": label,
            "what": label,
            "kind": "ref" if ref else "mix",
            "file": f"/made/up/{sid}.flac",
            "wav": f"/media/{sid}.wav",
        }
    return {"build_end_s": 24.0, "ref_align_s": 24.0, "centers": centers, "sources": sources}


ANALYSIS = made_up_analysis()


@pytest.fixture(scope="module")
def webkit() -> Iterator[Any]:
    """One headless WebKit for a file's tests. Not for the whole run: two of Playwright's loops cannot live in one
    process, and a few tests start one of their own (zpkt.app.audiocheck, zpkt.app.movescheck)."""
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as p:
        try:
            made = p.webkit.launch()
        except Exception as exc:  # not installed on this machine; CI fails instead (tests/conftest.py)
            pytest.skip(f"WebKit is not available: {str(exc)[:80]}")
        yield made
        made.close()


@pytest.fixture()
def browser(webkit: Any) -> Iterator[Any]:
    """The browser for one test. What the test opened is closed after it, so the next starts with nothing."""
    yield webkit
    for context in list(webkit.contexts):
        context.close()


@pytest.fixture(autouse=True)
def throwaway_rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Every test gets its own folders and a Live port nothing listens on (the discard port), so a test that forgets
    its fake gets "Cannot reach Ableton" and never the real Live."""
    for key in ("sets", "data", "renders", "prefs"):
        (tmp_path / key).mkdir()
    monkeypatch.setenv("ZPKT_RIG_CONFIG", str(tmp_path / "no-rig.toml"))
    monkeypatch.setenv("ZPKT_SETS_DIR", str(tmp_path / "sets"))
    monkeypatch.setenv("ZPKT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ZPKT_RENDERS_DIR", str(tmp_path / "renders"))
    monkeypatch.setenv("ZPKT_LIVE_PREFS_DIR", str(tmp_path / "prefs"))
    monkeypatch.setenv("ZPKT_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("ZPKT_LIVE_PORT", "9")
    # A Listen adapter made without a source would ask the real "zpkt listen" device on its real ports: never here.
    monkeypatch.setenv("ZPKT_LISTEN_SOURCE", "screen")
    monkeypatch.setenv("ARRANGER_DATA", str(tmp_path / "arranger"))  # the Song reads the arranger's folders
    config.rig.cache_clear()
    yield
    config.rig.cache_clear()


def free_port(kind: int = socket.SOCK_STREAM) -> int:
    s = socket.socket(socket.AF_INET, kind)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def wait_for(check: Callable[[], Any], seconds: float = 10.0) -> Any:  # long: tests run in parallel (make quick)
    end = time.time() + seconds
    while time.time() < end:
        got = check()
        if got:
            return got
        time.sleep(0.01)
    return check()


def box_of(key: Any) -> dict[str, float]:
    """Where a page's element is. A page that is still loading may draw the part again between finding the element and
    measuring it, and Playwright then answers None: ask again."""
    return wait_for(key.bounding_box)


class FakeMeter:
    """The meter's socket: `send` queues a datagram, `recvfrom` hands it over (blocking like a socket)."""

    def __init__(self) -> None:
        self.q: queue.Queue[bytes] = queue.Queue()
        self.closed = False

    def send(self, data: bytes) -> None:
        self.q.put(data)

    def recvfrom(self, size: int, /) -> tuple[bytes, Any]:
        while not self.closed:
            try:
                return self.q.get(timeout=0.05), ("127.0.0.1", 0)
            except queue.Empty:
                continue
        raise OSError("closed")

    def fileno(self) -> int:
        return -1 if self.closed else 0

    def close(self) -> None:
        self.closed = True


def osc_spec(levels: list[float]) -> bytes:
    """An OSC "/spec f f ..." datagram, as the Max for Live meter sends it."""
    import struct

    tags = ("," + "f" * len(levels)).encode() + b"\x00"
    tags += b"\x00" * (-len(tags) % 4)
    return b"/spec\x00\x00\x00" + tags + b"".join(struct.pack(">f", v) for v in levels)


@dataclass
class Rig:
    """A running app: its base URL, the fake Live and MiniLab, the Desk and the meter."""

    url: str
    live: FakeLive
    minilab: MiniLab_3
    desk: Any
    tmp: Path
    meter: FakeMeter
    conn: LiveConnections

    def request(
        self, method: str, path: str, body: Any = None, raw: bytes | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any]:
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        headers = {"Origin": self.url, **(headers or {})}  # a write comes from the desk's own page, or has a token
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                code, payload, ctype = r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            code, payload, ctype = exc.code, exc.read(), exc.headers.get("Content-Type", "")
        return code, json.loads(payload) if ctype.startswith("application/json") else payload

    def get(self, path: str) -> tuple[int, Any]:
        return self.request("GET", path)

    def post(self, path: str, body: Any = None) -> tuple[int, Any]:
        return self.request("POST", path, body=body if body is not None else {})

    def command(self, kind: str, args: dict | None = None, **extra: Any) -> tuple[int, Any]:
        return self.post("/api/command", {"kind": kind, "args": args or {}, **extra})

    def send(self, data: bytes | dict) -> None:
        """One datagram to the app's UDP port, as the MiniLab link sends them."""
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        out.sendto(
            data if isinstance(data, bytes) else json.dumps(data).encode(), ("127.0.0.1", self.desk.settings.udp_port)
        )
        out.close()

    def state(self) -> dict:
        return self.get("/api/state")[1]

    def track(self, name: str) -> Any:
        song = self.live.song
        return next(t for t in [*song.tracks, *song.return_tracks, song.master_track] if t.name == name)


def make_settings(tmp: Path) -> Any:
    viz = tmp / "viz"
    viz.mkdir(exist_ok=True)
    (viz / "analysis.json").write_text(json.dumps(ANALYSIS))
    (viz / "A.wav").write_bytes(b"RIFF" + bytes(range(256)) * 4)
    return desk_module.Settings(
        set_name="HW002_121_pp_finish",
        viz_dir=viz,
        http_port=0,
        udp_port=free_port(socket.SOCK_DGRAM),
        meter_port=free_port(socket.SOCK_DGRAM),
        live_port=None,
        history_dir=tmp / "hist",
        checkpoints_dir=tmp / "state",
        surfaces_dir=tmp / "surfaces",
        changes_file=tmp / "changes" / "set.jsonl",
    )


@pytest.fixture()
def rig(tmp_path: Path) -> Iterator[Rig]:
    minilab = MiniLab_3()
    live = FakeLive(hw002_like(), surfaces=[minilab])
    meter = FakeMeter()
    conn = LiveConnections(live, meter)
    desk = desk_module.Desk(make_settings(tmp_path), connections=conn)
    http = web.start(desk, supervise=False)
    web.serve_in_thread(http)
    desk.restart_pager()
    try:
        yield Rig(f"http://127.0.0.1:{http.server_address[1]}", live, minilab, desk, tmp_path, meter, conn)
    finally:
        http.shutdown()
        http.server_close()
        meter.close()
        try:
            live.run(
                f"import sys\nm = sys.modules.get({desk_pager.MODULE!r})\n"
                "if m is not None and m.DESK is not None:\n    m.DESK.stop()\nresult = 'ok'"
            )
        finally:
            live.close()


@dataclass
class Api:
    """The API adapter started on the rig's bus: its URL, the cli's token, the config folder, and every caller's
    token. A request that says who it is goes with that caller's token, as a real client's would."""

    url: str
    token: str
    config_dir: Path
    adapter: Any
    tokens: dict[str, str]

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        token: str | None = "default",
        headers: dict[str, str] | None = None,
    ) -> tuple[int, Any]:
        sent = {"Content-Type": "application/json", **(headers or {})}
        if token == "default":
            who = body.get("who") if isinstance(body, dict) else None
            token = self.tokens.get(who, self.token) if isinstance(who, str) else self.token
        if token:
            sent["Authorization"] = f"Bearer {token}"
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=sent)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def post(self, path: str, body: Any = None, **kw: Any) -> tuple[int, Any]:
        return self.call("POST", "/api/v1" + path, body if body is not None else {}, **kw)

    def get(self, path: str, **kw: Any) -> tuple[int, Any]:
        return self.call("GET", "/api/v1" + path, **kw)

    def run(self, code: str, who: str = "booth", **extra: Any) -> tuple[int, Any]:
        return self.post("/live/run", {"who": who, "args": {"code": code}, **extra})


@pytest.fixture()
def api(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    from zpkt.app.adapters import AppContext
    from zpkt.app.adapters.api import ApiAdapter

    config_dir = tmp_path / "config"
    monkeypatch.setenv("ZPKT_CONFIG_DIR", str(config_dir))
    adapter = ApiAdapter(AppContext(rig.desk.bus, rig.desk, rig.desk.settings), port=0)
    adapter.start()
    try:
        assert adapter.server is not None
        by_who = dict(adapter.server.tokens)
        yield Api(f"http://127.0.0.1:{adapter.port}", by_who["cli"], config_dir, adapter, by_who)

    finally:
        adapter.stop()


# ---- Ask ---------------------------------------------------------------------------------------------------------


@dataclass
class Asked:
    """The app with the Agents adapter on it: the same Rig plus the Ask service and its scripted providers."""

    rig: Rig
    ask: Any
    adapter: Any
    providers: dict[str, Any]

    def stream(self, sid: str, until: Callable[[dict], bool], start: int = 0, seconds: float = 10.0) -> list[dict]:
        """Read the session's server-sent stream until `until(event)` is true; returns the events seen."""
        out: list[dict] = []
        req = urllib.request.Request(f"{self.rig.url}/app/ask/api/sessions/{sid}/stream?from={start}")
        end = time.time() + seconds
        with urllib.request.urlopen(req, timeout=seconds) as r:
            event = ""
            while time.time() < end:
                line = r.readline().decode().rstrip("\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data = json.loads(line[5:])
                    if event == "state":
                        out.append({"type": "__state", **data})
                    else:
                        out.append(data)
                    if until(out[-1]):
                        return out
                    event = ""
        return out


@pytest.fixture()
def asked(rig: Rig, tmp_path: Path) -> Iterator[Asked]:
    from zpkt.app.adapters import AppContext
    from zpkt.app.adapters.agents import AgentsAdapter
    from zpkt.app.ask.testing import ScriptedProvider

    providers = {"claude": ScriptedProvider("claude", []), "gemini": ScriptedProvider("gemini", [])}
    context = AppContext(rig.desk.bus, rig.desk, rig.desk.settings)
    adapter = AgentsAdapter(
        context, data_dir=tmp_path / "ask", secret=lambda name: None, providers=providers, home=tmp_path
    )
    adapter.start()
    assert adapter.ask is not None
    for p in providers.values():
        p.gate = adapter.ask.gate
    (tmp_path / "work").mkdir()
    adapter.ask.workspaces.list.append({"id": "work", "name": "Work", "path": str(tmp_path / "work")})
    try:
        yield Asked(rig, adapter.ask, adapter, providers)
    finally:
        adapter.stop()


# FUZZ_CORPUS=<file>: every command the tests send through a bus is written there, one JSON line each, as the seeds
# tests/app/test_fuzz.py mutates (the calls that work, so a mutation reaches past the first check).
if os.environ.get("FUZZ_CORPUS"):
    from zpkt.app import bus as _bus

    _real_submit = _bus.Bus.submit

    def _recording_submit(self: Any, cmd: Any) -> Any:
        reply = _real_submit(self, cmd)
        try:
            line = json.dumps({"kind": cmd.kind, "who": cmd.who, "args": dict(cmd.args), "status": reply[0]})
        except (TypeError, ValueError):
            return reply
        with open(os.environ["FUZZ_CORPUS"], "a") as f:
            f.write(line + "\n")
        return reply

    _bus.Bus.submit = _recording_submit  # type: ignore[method-assign]
