"""Fuzzing each layer of the app with Hypothesis (28 November 2026: "fuzz test the system at each layer to expose edge
case bugs"). Each test feeds one layer what it may be handed from outside and holds it to its contract:

- the parsers and pure rules: they answer or raise their own documented error, never a TypeError or KeyError;
- the command bus, with every command and made-up arguments from every caller: an answer, never a 500 (a handler's
  own bug, see zpkt.app.bus) and never a hang;
- the HTTP server: any method, path, header and body gets an answer that is not a 500, and the server keeps serving.

Long runs: `make fuzz`. The bus fuzzer mutates real calls (tests/app/fuzz_corpus.jsonl, made by `make fuzz-corpus`
from what the other tests send), so a mutation gets past the first check. tests/app/test_fuzz_history.py holds the
history to a model; tests/app/test_fuzz_page.py is a monkey on the page.

The commands that drive Live's own windows (Save As, Open, Export) are left out: in a test they would reach the
Live on this Mac. FUZZ_EXAMPLES makes a run longer (default 60 per test).
"""

from __future__ import annotations

import http.client
import json
import math
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from zpkt.ableton_live import monitor_tracks, page, ui
from zpkt.app import change, deskstate, protocol, references, songs, web
from zpkt.app.bus import BadRequest, Command

EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "60"))
FUZZ = settings(
    max_examples=EXAMPLES,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow, HealthCheck.data_too_large],
)

# ---- what the outside can hand in ----------------------------------------------------------------------------------
NAMES = st.sampled_from(
    ["C1", "C2", "A", "W", "now", "pin", "ref", "Kick", "Bass", "Main", "mon C1", "drop", "build", "whole", "off"]
)
ODD_TEXT = st.sampled_from(
    ["", " ", "../../etc/passwd", "a/b", ".hidden", "\x00", "é", "🎛️", "x" * 300, "NaN", "-1", "1e309", "null"]
)
TEXT = st.one_of(st.text(max_size=40), NAMES, ODD_TEXT)
NUMBERS = st.one_of(
    st.integers(-(2**40), 2**40),
    st.floats(allow_nan=True, allow_infinity=True),
    st.sampled_from([0, -1, 1, 0.5, 1e-9, 2**31, 2**63, -0.0]),
)
SCALARS = st.one_of(st.none(), st.booleans(), NUMBERS, TEXT)
JSONISH = st.recursive(
    SCALARS,
    lambda inner: st.one_of(st.lists(inner, max_size=5), st.dictionaries(TEXT, inner, max_size=5)),
    max_leaves=12,
)
ARG_KEYS = st.sampled_from(
    [
        "action",
        "against",
        "all",
        "always",
        "apply",
        "args",
        "bars",
        "by",
        "clear",
        "controls",
        "detail",
        "entry",
        "file",
        "fresh",
        "hearing",
        "id",
        "keys",
        "kit",
        "length",
        "loop",
        "match",
        "name",
        "new",
        "order",
        "page",
        "pattern",
        "pitch",
        "prompt",
        "ref",
        "root",
        "scale",
        "slot",
        "spec",
        "src",
        "start",
        "state",
        "steps",
        "surface",
        "text",
        "title",
        "to",
        "track",
        "was",
        "what",
        "why",
        "x",
        "bpm",
        "beat",
        "value",
        "n",
        "device",
        "param",
        "index",
        "group",
        "expect_set",
    ]
)
ARGS = st.dictionaries(st.one_of(ARG_KEYS, TEXT), JSONISH, max_size=6)


def strict_json(value: Any, what: str) -> None:
    """What the page's JSON.parse takes: no NaN or Infinity anywhere."""
    try:
        json.dumps(value, allow_nan=False, default=str)
    except ValueError as exc:
        raise AssertionError(f"{what}: not strict JSON ({exc})") from None


def contract(fn: Callable[[], Any], *allowed: type[BaseException]) -> Any:
    """Run `fn`: an answer, or one of its documented errors. Anything else fails the test with what it was."""
    try:
        return fn()
    except allowed:
        return None


# ---- layer 1: parsers and pure rules -------------------------------------------------------------------------------
@FUZZ
@given(st.one_of(st.binary(max_size=300), JSONISH.map(lambda v: json.dumps(v).encode())))
def test_pager_datagrams_parse_or_are_refused(data: bytes) -> None:
    contract(lambda: protocol.parse_datagram(data), ValueError)


@FUZZ
@given(JSONISH)
def test_pager_messages_parse_or_are_refused(obj: Any) -> None:
    contract(lambda: protocol.parse_message(obj), ValueError)


@FUZZ
@given(
    st.dictionaries(
        st.sampled_from(["t", "page", "slot", "n", "s", "key", "r", "b", "p", "loop", "slot", "ref"]),
        JSONISH,
        max_size=8,
    )
)
def test_the_state_takes_any_message_that_parses(msg: dict[str, Any]) -> None:
    for t in ("v", "pos", "mon", "loop", "flags", "page", "hw", "pad"):
        try:
            parsed = protocol.parse_message({**msg, "t": t})
        except ValueError:
            continue
        deskstate.reduce(deskstate.initial(), parsed, 1.0)


@FUZZ
@given(st.binary(max_size=200))
def test_post_bodies(raw: bytes) -> None:
    out = contract(lambda: web.parse_body(raw), BadRequest)
    assert out is None or isinstance(out, dict)


@FUZZ
@given(st.one_of(st.none(), TEXT))
def test_content_lengths(header: str | None) -> None:
    n = contract(lambda: web.body_length(header), BadRequest, web.TooBig)
    assert n is None or 0 <= n <= web.MAX_BODY


@FUZZ
@given(
    st.one_of(st.none(), TEXT, st.from_regex(r"[a-z0-9.\-\[\]:@ ]{0,30}", fullmatch=True)),
    st.one_of(st.none(), TEXT, st.from_regex(r"(https?|null|ftp)://[a-z0-9.\-\[\]:@]{0,30}", fullmatch=True)),
    st.one_of(st.none(), TEXT),
    st.one_of(st.none(), st.sampled_from(["http", "https", "https,http", "", "x"])),
)
def test_host_and_origin_checks(host: str | None, origin: str | None, fwd: str | None, proto: str | None) -> None:
    assert isinstance(web.host_allowed(host), bool)
    assert isinstance(web.cross_site(origin, host, fwd, proto), bool)
    if origin:
        assert web.cross_site(origin, host) in (True, False)


@FUZZ
@given(JSONISH)
def test_song_titles(raw: Any) -> None:
    title = contract(lambda: songs.clean_title(raw), BadRequest)
    if title is not None:
        name = contract(lambda: songs.file_name(title), BadRequest)
        assert name is None or (name.startswith("song_") and "/" not in name and len(name) < 200)


@FUZZ
@given(TEXT)
def test_reference_upload_names(raw: str) -> None:
    name = contract(lambda: references.upload_name(raw), BadRequest)
    if name is not None:
        assert "/" not in name and "\\" not in name and not name.startswith(".")
        assert name.lower().endswith(references.AUDIO_SUFFIXES)


@FUZZ
@given(JSONISH)
def test_reference_library_names(raw: Any) -> None:
    contract(lambda: references.library_file(raw), BadRequest)


@FUZZ
@given(
    st.one_of(ARGS, st.fixed_dictionaries({"why": JSONISH, "steps": st.lists(st.one_of(ARGS, JSONISH), max_size=4)}))
)
def test_live_change_batches_are_read_or_refused(args: Any) -> None:
    out = contract(lambda: change.read(args), BadRequest)
    if out is not None:
        _, steps, problems = out
        for s in steps:
            change.railed(s)
            change.railed(s, main_free=True)
        assert all(isinstance(p, str) for p in problems)


@FUZZ
@given(JSONISH)
def test_pages_parse_or_are_refused(data: Any) -> None:
    contract(lambda: page.parse(data), ValueError, BadRequest)


@FUZZ
@given(st.dictionaries(NAMES, JSONISH, max_size=4), NAMES, NAMES, st.booleans())
def test_the_level_match_with_any_analysis(sources: dict[str, Any], slot: str, ref: str, match: bool) -> None:
    g = deskstate.matched_gain_db(sources, slot, ref, match)
    assert isinstance(g, float)


@FUZZ
@given(
    st.floats(0, 1e6),
    st.floats(0.5, 16),
    st.floats(20, 999),
    st.fixed_dictionaries(
        {"origin": st.floats(0, 1e4), "bpm": st.one_of(st.none(), st.floats(20, 999))},
        optional={"bars": st.one_of(st.none(), st.floats(0, 512)), "span": st.one_of(st.none(), st.floats(0, 1e4))},
    ),
    st.fixed_dictionaries(
        {"origin": st.floats(0, 1e4), "bpm": st.one_of(st.none(), st.floats(20, 999))},
        optional={"bars": st.one_of(st.none(), st.floats(0, 512)), "span": st.one_of(st.none(), st.floats(0, 1e4))},
    ),
)
def test_a_switch_lands_inside_the_target(position: Any, own_bar: float, tempo: float, src: Any, dst: Any) -> None:
    if not isinstance(position, float | int) or not math.isfinite(position):
        return
    to, span = monitor_tracks.placed_beat(float(position), own_bar, tempo, {"src": src, "dst": dst})
    assert math.isfinite(to)
    assert to >= dst["origin"] - 1e-6
    if span:
        assert to <= dst["origin"] + span + 1e-6


# ---- layer 2: the command bus ---------------------------------------------------------------------------------------
UI_KINDS = {
    "project.open",
    "project.advance",
    "song.new",
    "song.save",
    "song.save_as",
    "song.open",
    "render.bounce",
    "live.render_loop",
    "live.open_set",
    "live.save_set",
}
WHO = st.sampled_from(["you", "agent", "minilab", "booth", "cli", "demo", "sys"])


@pytest.fixture()
def no_live_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing here may script the real Live's windows: every ui call says it cannot."""

    def refuse(*a: Any, **k: Any) -> Any:
        raise ui.UiError("no Live windows in a fuzz test")

    for name in dir(ui):
        if not name.startswith("_") and callable(getattr(ui, name)) and name != "UiError":
            obj = getattr(ui, name)
            if getattr(obj, "__module__", "") == ui.__name__ and not isinstance(obj, type):
                monkeypatch.setattr(ui, name, refuse)


def submit(rig: Any, cmd: Command, seconds: float = 30.0) -> tuple[int, Any]:
    box: list[Any] = []
    t = threading.Thread(target=lambda: box.append(rig.desk.bus.submit(cmd)), daemon=True)
    t.start()
    t.join(seconds)
    assert box, f"{cmd.kind} {dict(cmd.args)!r} from {cmd.who} did not answer in {seconds:g} s"
    return box[0]


@FUZZ
@given(data=st.data())
def test_every_command_answers_any_arguments(rig: Any, no_live_windows: None, data: st.DataObject) -> None:
    kinds = [k for k in rig.desk.bus.kinds() if k not in UI_KINDS]
    kind = data.draw(st.sampled_from(kinds), label="kind")
    who = data.draw(WHO, label="who")
    args = data.draw(ARGS, label="args")
    code, reply = submit(rig, Command(kind, who, args, group=data.draw(st.one_of(st.none(), TEXT))))  # type: ignore[arg-type]
    assert code != 500, f"{kind} {args!r} from {who}: {reply}"
    assert isinstance(reply, dict)
    strict_json(reply, f"{kind} {args!r}")


@FUZZ
@given(data=st.data())
def test_commands_in_a_row_leave_the_desk_serving(rig: Any, no_live_windows: None, data: st.DataObject) -> None:
    kinds = [k for k in rig.desk.bus.kinds("you") if k not in UI_KINDS]
    for _ in range(data.draw(st.integers(2, 6))):
        kind = data.draw(st.sampled_from(kinds))
        args = data.draw(ARGS)
        code, reply = submit(rig, Command(kind, "you", args))
        assert code != 500, f"{kind} {args!r}: {reply}"
    strict_json(rig.desk.page_state(), "the state")
    assert rig.desk.bus.submit(Command("history.view", "you", {}))[0] in (200, 404)


CORPUS = [json.loads(line) for line in (Path(__file__).parent / "fuzz_corpus.jsonl").read_text().splitlines()]
SEEDS = [c for c in CORPUS if c["kind"] not in UI_KINDS]


def mutate(data: st.DataObject, value: Any, depth: int = 0) -> Any:
    """`value` with one change somewhere inside: a value swapped, a key dropped or added, a list item changed."""
    if isinstance(value, dict) and value and depth < 4 and data.draw(st.booleans()):
        key = data.draw(st.sampled_from(sorted(value, key=str)))
        how = data.draw(st.sampled_from(["into", "swap", "drop", "add"]))
        out = dict(value)
        if how == "into":
            out[key] = mutate(data, value[key], depth + 1)
        elif how == "swap":
            out[key] = data.draw(JSONISH)
        elif how == "drop":
            del out[key]
        else:
            out[data.draw(st.one_of(ARG_KEYS, TEXT))] = data.draw(JSONISH)
        return out
    if isinstance(value, list) and value and depth < 4 and data.draw(st.booleans()):
        i = data.draw(st.integers(0, len(value) - 1))
        how = data.draw(st.sampled_from(["into", "swap", "drop", "dup", "empty"]))
        out_l = list(value)
        if how == "into":
            out_l[i] = mutate(data, value[i], depth + 1)
        elif how == "swap":
            out_l[i] = data.draw(JSONISH)
        elif how == "drop":
            del out_l[i]
        elif how == "dup":
            out_l = out_l + out_l[:3] * 30
        else:
            out_l = []
        return out_l
    if isinstance(value, bool) or value is None:
        return data.draw(JSONISH)
    if isinstance(value, int | float):
        return data.draw(st.one_of(NUMBERS, st.just(value * -1), st.just(value * 1000), st.just(str(value)), SCALARS))
    if isinstance(value, str):
        return data.draw(st.one_of(TEXT, st.just(value.upper()), st.just(value + " "), st.just(value * 50), SCALARS))
    return data.draw(JSONISH)


@FUZZ
@given(data=st.data())
def test_working_calls_with_one_thing_changed_still_answer(
    rig: Any, no_live_windows: None, data: st.DataObject
) -> None:
    seed = data.draw(st.sampled_from(SEEDS), label="seed")
    args = mutate(data, seed["args"])
    if not isinstance(args, dict):
        args = {"args": args}
    who = data.draw(st.one_of(st.just(seed["who"]), WHO), label="who")
    code, reply = submit(rig, Command(seed["kind"], who, args, group=seed.get("group") or "fuzz"))  # type: ignore[arg-type]
    assert code != 500, f"{seed['kind']} {args!r} from {who}: {reply}"
    strict_json(reply, f"{seed['kind']} {args!r}")
    strict_json(rig.desk.page_state(), f"the state after {seed['kind']} {args!r}")


# ---- layer 3: HTTP -------------------------------------------------------------------------------------------------
PATHS = st.one_of(
    st.sampled_from(
        [
            "/",
            "/app/",
            "/desk/",
            "/api/state",
            "/api/command",
            "/api/agent/command",
            "/api/songs",
            "/api/hear",
            "/api/references/upload",
            "/api/references/upload?name=a.wav",
            "/api/references/upload?name=../x.wav",
            "/media/C1.wav",
            "/media/../analysis.json",
            "/media/%2e%2e%2fanalysis.json",
            "/shared/",
            "/api/history",
            "/api/checkpoint?name=x",
            "/api/changes?since=abc",
            "/api/changes?since=-1",
            "/events?app=1",
            "/app/ask/",
            "/app/listen/",
            "/api/v1/commands",
            "//",
            "/api/command?kind=x",
            "/%00",
            "/api/pages",
        ]
    ),
    st.from_regex(r"/[A-Za-z0-9_./%?=&-]{0,40}", fullmatch=True),
)
STATUSES: dict[int, int] = {}
METHODS = st.sampled_from(["GET", "POST", "HEAD", "PUT", "DELETE", "OPTIONS", "PATCH"])


@FUZZ
@given(
    method=METHODS,
    path=PATHS,
    body=st.one_of(st.binary(max_size=200), JSONISH.map(lambda v: json.dumps(v).encode())),
    origin=st.sampled_from([None, "own", "https://evil.example", "null", "http://localhost"]),
    length=st.sampled_from(["right", "none", "-1", "abc", "huge"]),
)
def test_the_server_answers_anything(
    rig: Any, no_live_windows: None, method: str, path: str, body: bytes, origin: str | None, length: str
) -> None:
    if path.startswith("/events"):
        return  # a stream: it answers by staying open
    host, port = rig.url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=30)
    headers: dict[str, str] = {}
    if origin:
        headers["Origin"] = rig.url if origin == "own" else origin
    if length == "right":
        headers["Content-Length"] = str(len(body))
    elif length != "none":
        headers["Content-Length"] = {"-1": "-1", "abc": "abc", "huge": str(2**40)}[length]
        body = b""
    try:
        conn.putrequest(method, path, skip_accept_encoding=True)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.endheaders(body if method not in ("GET", "HEAD") or length == "right" else None)
        r = conn.getresponse()
        r.read()
        STATUSES[r.status] = STATUSES.get(r.status, 0) + 1
        assert r.status != 500, f"{method} {path} {headers}: 500"
    except (ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected):
        pass  # the server may close a connection it will not read from
    finally:
        conn.close()
    # the server still serves
    c2 = http.client.HTTPConnection(host, int(port), timeout=10)
    c2.request("GET", "/api/state")
    assert c2.getresponse().status == 200
    c2.close()


def post_raw(rig: Any, path: str, body: bytes, origin: bool = True) -> int | None:
    """POST `body` as it is; the status, or None when the server closed the connection without an answer."""
    host, port = rig.url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=60)
    headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    if origin:
        headers["Origin"] = rig.url
    try:
        conn.request("POST", path, body=body, headers=headers)
        r = conn.getresponse()
        r.read()
        return r.status
    except (ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected):
        return None
    finally:
        conn.close()


JSON_QUIRKS = st.sampled_from(
    [
        b'{"kind": "tempo.set", "args": {"bpm": NaN}}',
        b'{"kind": "tempo.set", "args": {"bpm": Infinity}}',
        b'{"kind": "tempo.set", "args": {"bpm": -Infinity}}',
        b'{"kind": "tempo.set", "args": {"bpm": 1e999}}',
        b'{"kind": "tempo.set", "kind": "transport", "args": {"action": "play"}}',
        b'{"kind": "mix.set", "args": {"key": "x", "n": 123456789012345678901234567890}}',
        b"[" * 100000 + b"]" * 100000,
        b'{"a":' * 50000 + b"1" + b"}" * 50000,
        b'{"kind": "transport", "args": "play"}',
        b'{"kind": 5}',
        b'{"kind": null, "args": null}',
        b'{"kind": "transport", "args": {"action": "\\ud800"}}',
        b'\xef\xbb\xbf{"kind": "transport", "args": {"action": "play"}}',
        b'{"kind": "transport", "who": "agent", "approval": "user", "args": {"action": "play"}}',
        b"\xff\xfe\x00{",
    ]
)


@FUZZ
@given(data=st.data())
def test_commands_over_http(rig: Any, no_live_windows: None, data: st.DataObject) -> None:
    if data.draw(st.booleans()):
        seed = data.draw(st.sampled_from(SEEDS))
        body = json.dumps({"kind": seed["kind"], "args": mutate(data, seed["args"]), "group": "fuzz"}).encode()
    else:
        body = data.draw(JSON_QUIRKS)
    path = data.draw(st.sampled_from(["/api/command", "/api/agent/command"]))
    status = post_raw(rig, path, body)
    assert status is not None, f"POST {path} {body[:200]!r}: the server closed the connection without an answer"
    assert status != 500, f"POST {path} {body[:200]!r}: 500"
    assert post_raw(rig, "/api/command", b'{"kind": "history.view"}') is not None  # still serving


# ---- layer 4: the files on disk -------------------------------------------------------------------------------------
FILE_TEXT = st.one_of(
    st.sampled_from(
        [
            "",
            "{",
            "[]",
            "null",
            "0",
            '"x"',
            "{}",
            '{"entries": {}}',
            '{"entries": [1], "pos": "a"}',
            '{"songs": "x", "current": 5}',
            '{"songs": [1, null, {"name": 5}], "current": []}',
            '{"sources": {"C1": 5}}',
            '{"sources": {"C1": {"sections": {"drop": {"lufs": "loud"}}}}}',
            '{"order": 5, "archived": [1], "names": []}',
            "\x00\xff",
            "NaN",
        ]
    ),
    JSONISH.map(json.dumps),
    st.binary(max_size=60).map(lambda b: b.decode("latin-1")),
)
READS = ["song.list", "reference.list", "page.list", "ability.list", "history.view", "render.measure", "steps.tracks"]


def broken_files(rig: Any) -> dict[str, Path]:
    s = rig.desk.settings
    return {
        "songs": songs.index_file(),
        "history": rig.desk.history.file,
        "analysis": s.viz_dir / "analysis.json",
        "organize": s.surfaces_dir / "_organize.json",
        "surface": s.surfaces_dir / "fuzz.json",
        "page": (s.pages_dir or s.surfaces_dir) / "fuzz.json",
        "ability": s.abilities_dir / "fuzz_ability.json",
        "song refs": references.song_dir("song_fuzz") / "analysis.json",
    }


@FUZZ
@given(data=st.data())
def test_broken_files_on_disk_are_read_as_nothing(rig: Any, no_live_windows: None, data: st.DataObject) -> None:
    files = broken_files(rig)
    which = data.draw(st.sampled_from(sorted(files)), label="file")
    text = data.draw(FILE_TEXT, label="text")
    files[which].parent.mkdir(parents=True, exist_ok=True)
    before = files[which].read_bytes() if files[which].exists() else None
    files[which].write_text(text, encoding="utf-8", errors="surrogateescape")
    try:
        for kind in READS:
            code, reply = submit(rig, Command(kind, "you", {}))
            assert code != 500, f"{which} = {text[:80]!r}: {kind} -> {reply}"
        strict_json(rig.desk.page_state(), f"the state with {which} = {text[:80]!r}")
        from zpkt.app import history as H
        from zpkt.app.desk import Settings

        H.History(rig.desk.settings.set_name, {}, rig.desk.settings.history_dir)  # a desk starting on it
        songs.read_index()
        songs.remember("song_fuzz", "Fuzz", desk=False)
        Settings.for_song(rig.desk.settings, "song_fuzz")
    finally:
        if before is None:
            files[which].unlink(missing_ok=True)
        else:
            files[which].write_bytes(before)


# ---- layer 5: the audio a reference is made from --------------------------------------------------------------------
@FUZZ
@given(
    channels=st.integers(1, 6),
    sr=st.sampled_from([8000, 22050, 44100, 48000, 96000]),
    seconds=st.sampled_from([0.2, 0.99, 1.0, 1.5, 7.0, 31.0, 45.0]),
    content=st.sampled_from(["tone", "noise", "silence", "dc", "clipped", "nan", "click", "quiet"]),
    subtype=st.sampled_from(["PCM_16", "PCM_24", "FLOAT", "PCM_U8", "DOUBLE"]),
    container=st.sampled_from(["WAV", "FLAC", "AIFF"]),
)
def test_any_audio_becomes_a_reference_or_is_refused(
    tmp_path_factory: Any, channels: int, sr: int, seconds: float, content: str, subtype: str, container: str
) -> None:
    import numpy as np
    import soundfile as sf

    if container == "FLAC" and subtype in ("FLOAT", "DOUBLE", "PCM_U8"):
        return
    if container == "AIFF" and subtype == "PCM_U8":
        return
    n = int(sr * seconds)
    rng = np.random.default_rng(n + channels)
    t = np.arange(n) / sr
    base = {
        "tone": 0.3 * np.sin(2 * np.pi * 110 * t),
        "noise": rng.uniform(-0.5, 0.5, n),
        "silence": np.zeros(n),
        "dc": np.full(n, 0.4),
        "clipped": np.clip(3 * np.sin(2 * np.pi * 55 * t), -1, 1),
        "nan": np.where(np.arange(n) % 1000 == 0, np.nan, 0.2 * np.sin(2 * np.pi * 440 * t)),
        "click": np.where(np.arange(n) % sr == 0, 1.0, 0.0),
        "quiet": 1e-5 * np.sin(2 * np.pi * 220 * t),
    }[content]
    x = np.stack([base] * channels, axis=1).astype(np.float64)
    folder = tmp_path_factory.mktemp("a")
    src = folder / f"in.{ {'WAV': 'wav', 'FLAC': 'flac', 'AIFF': 'aiff'}[container] }"
    try:
        sf.write(str(src), x, sr, subtype=subtype, format=container)
    except Exception:
        return  # soundfile will not write that combination: nothing to test
    info = contract(lambda: references.prepare(src, folder / "out", "C1"), BadRequest)
    if info is None:
        return
    strict_json(info, f"{content} {channels}ch {sr} Hz {subtype}")
    out, out_sr = sf.read(str(folder / "out" / "C1.wav"), always_2d=True)
    assert out.shape[1] == 2 and out_sr == sr
    assert np.isfinite(out).all()
    assert references.peak_db(out) <= references.PEAK_CEILING_DB + 0.01
    lufs = info["sections"]["drop"]["lufs"]
    assert lufs is None or lufs <= references.TARGET_LUFS + 0.2
