"""Agent conveniences on top of LiveClient, learned the hard way driving Live headless (Nov 2026).

- PRELUDE: helpers prepended to `zpkt ableton_live exec` code (opt out with --raw):
    param(dev, name)       the DeviceParameter called name (KeyError lists the names)
    set_norm(p, frac)      p.value at frac of its range (native params are often 0..1, not dB)
    set_clamped(p, value)  p.value clamped to [p.min, p.max] (avoids "Invalid value")
    select_track(t)        select t and put the arm states back (selecting auto-arms)
- friendly() and writes(): what `zpkt ableton_live exec` forgives in an agent's code, and whether code changes Live (the
  Zpkt agent may only read Live through exec).
- audition(): arrangement-only listen test. A call that sleeps blocks Live's main thread, so a
  clip fired inside it never starts: set up in one call, read meters in later calls, clean up.
"""

from __future__ import annotations

import ast
import re
import time
from typing import Any

from zpkt.ableton_live.transport import McpTransport

READ_PRELUDE = """
def param(dev, name):
    for _p in dev.parameters:
        if _p.name == name:
            return _p
    raise KeyError("%s has no %r; it has %s" % (dev.name, name, [p.name for p in dev.parameters]))
"""
PRELUDE = (
    READ_PRELUDE
    + """
def set_norm(p, frac):
    p.value = p.min + max(0.0, min(1.0, float(frac))) * (p.max - p.min)

def set_clamped(p, value):
    p.value = max(p.min, min(p.max, float(value)))

def select_track(t):
    _armed = [x for x in song.tracks if x.can_be_armed and x.arm]
    song.view.selected_track = t
    for x in song.tracks:
        if x.can_be_armed and x.arm != (x in _armed):
            x.arm = x in _armed
"""
)


_IMPORT_SONG = re.compile(r"^\s*(import\s+song\b.*|from\s+song\s+import\b.*)$")
_PRINT_SHIM = """_printed = []
def print(*_a, sep=" ", end="\\n", **_k):
    _printed.append(sep.join(str(_x) for _x in _a))
result = None
"""
_PRINT_TAIL = """

if _printed and result is None:
    result = "\\n".join(_printed)
"""


_WRITES = re.compile(
    r"^(insert_|delete_|create_|duplicate_|set_|start_|stop_|continue_|fire|jump|tap_|undo|redo|"
    r"load|move|add_|remove_|record|capture|quantize|clear|store|crop|paste|duplicate|append|"
    r"re_enable|trigger|scrub|play|select|apply_|replace_|press_|nudge_|force_|swap_|save|copy_pad|ungroove|"
    r"begin_|end_(undo|gesture)|warp_(as|double|half)|(show|hide|focus|scroll|zoom)_view|toggle_browse|reverse$)"
)
AGENT_ENV = "ZPKT_AGENT"  # set in an agent's shell (the app's Ask sets it for the agents it starts)
# What every command that would change Live says to an agent's shell (zpkt.ableton_live.cli_options.agent_stop). It is a
# guard against accidents, not a wall: a program with a shell can unset a variable.
AGENT_NOT_FROM_SHELL = (
    "An agent changes Live only through the zpkt app, never from the shell, so this changed nothing. To set "
    "values, or add, bypass, enable or reorder devices, use the app's `change_live` tool (the app's command "
    "live.change): all the steps of the request in one call. To remove a device, make a track, or change routing "
    "or clips with code in Live, use the app's `propose_live` tool (live.propose): the user sees the steps in the "
    "chat and taps Do it, and then the app runs them. Code the user allowed for good there (Always) is an "
    "ability, a tool named ability_<name> that runs with no question. Anything else (saving, opening a set, a "
    "reset, a render) is the user's to do: say so in one sentence. Commands that only read Live still work."
)


_FRESH = (ast.List, ast.ListComp, ast.Dict, ast.DictComp, ast.Set, ast.SetComp)


def _own_containers(tree: ast.AST) -> set[str]:
    """The names that only ever hold a list, dict or set this code made itself (filling one changes nothing in Live),
    and `json`, which is in the scope. A name that is also bound any other way (a loop, an argument, another value) is
    not one."""
    made = {"json"}
    fresh: set[int] = set()  # the name nodes that such an assignment binds
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or not isinstance(node.value, _FRESH):
            continue
        for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(t, ast.Name):
                made.add(t.id)
                fresh.add(id(t))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and id(node) not in fresh:
            made.discard(node.id)
        if isinstance(node, ast.arg):
            made.discard(node.arg)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            made.discard(node.name)
        if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            made.discard(node.name)
        if isinstance(node, ast.MatchMapping) and node.rest:
            made.discard(node.rest)
        if isinstance(node, ast.alias) and (node.asname or node.name) != node.name:
            made.discard(node.asname or node.name)
    return made


def _held_by(node: ast.Attribute | ast.Subscript, names: set[str]) -> bool:
    return isinstance(node.value, ast.Name) and node.value.id in names


def writes(source: str) -> bool:
    """Does this Live code change anything? Anything put into an attribute or an item (by `=`, a loop, a `with`, a
    comprehension), a `del`, or a call of a method whose name changes Live (insert_device, delete_track,
    start_playing, ...). Filling a list or a dict the code made itself is no change. Code that does not parse is let
    through: Live reports the syntax error."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    own = _own_containers(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            return True
        if isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load) and not _held_by(node, own):
            return True
        if isinstance(node, ast.Delete):
            return True
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute) and _held_by(f, own):
                continue
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            if _WRITES.match(name) and name not in ("select_track",):
                return True
    return False


# Names that run or change code by a route `writes` cannot follow.
_OPAQUE_CALLS = frozenset(
    {"setattr", "delattr", "getattr", "exec", "eval", "compile", "__import__", "open", "vars", "globals", "locals"}
)


_READ_PROPERTIES = ("playing_", "selected_", "record_mode")  # properties whose names look like write methods


def _is_write_method(name: str) -> bool:
    return bool(_WRITES.match(name)) and name != "select_track" and not name.startswith(_READ_PROPERTIES)


def only_reads(source: str) -> bool:
    """Is this code certainly read-only? Stricter than `not writes(source)`, for a caller that must not be fooled
    (the app's live.read): code that does not parse, runs code by name (exec, setattr, getattr, ...), touches a
    dunder, or mentions a write method without calling it (`f = song.stop_playing; f()`) is not."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False
    if writes(source):
        return False
    own = _own_containers(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            return False
        if isinstance(node, ast.Attribute) and _is_write_method(node.attr) and not _held_by(node, own):
            return False
        if isinstance(node, ast.Name) and (node.id in _OPAQUE_CALLS or node.id.startswith("__")):
            return False
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return False
    return True


def friendly(source: str) -> tuple[str, list[str]]:
    """Forgive the two mistakes agents make most in Live code (2026-11-20, a 32-call loop): `import song`
    (song is already defined) and `print` (it shows nothing in Live; here it becomes the result)."""
    notes: list[str] = []
    lines = source.splitlines()
    kept = [line for line in lines if not _IMPORT_SONG.match(line)]
    if len(kept) != len(lines):
        notes.append("`song` is already defined in Live; `import song` was removed (never import it)")
    source = "\n".join(kept)
    if re.search(r"\bprint\s*\(", source):
        source = _PRINT_SHIM + source + _PRINT_TAIL
    return source, notes


def with_prelude(code: str, helpers: str = PRELUDE) -> str:
    """Prepend the helpers; an expression becomes `result = (...)` so its value still comes back."""
    try:
        ast.parse(code.strip(), mode="eval")
        code = f"result = ({code.strip()})"
    except SyntaxError:
        pass
    return helpers + "\n" + code


def for_exec(source: str) -> str:
    """The code `zpkt ableton_live exec` sends. Code that only reads gets only the helper that reads: the others change
    Live, and the app judges what it is sent whole, so an agent's read was refused for helpers it never called."""
    return with_prelude(source, READ_PRELUDE if only_reads(source) and "select_track" not in source else PRELUDE)


def audition(
    live: McpTransport, track: str, notes: list[int], beats: float = 2.0, listen_s: float = 2.0, force: bool = False
) -> dict[str, Any]:
    """Play a chord on TRACK from a temporary arrangement clip past the end; return meter peaks."""
    setup = f"""
_t = next(x for x in song.tracks if x.name == {track!r})
if song.is_playing and not {force!r}:
    raise RuntimeError("Live is playing (maybe the user): not auditioning; pass --force")
_end = max([c.end_time for x in song.tracks if not x.is_foldable for c in x.arrangement_clips] + [0.0])
_start = (int(_end / 4) + 4) * 4.0
_c = _t.create_midi_clip(_start, {beats!r})
_c.name = "agent audition"
_c.add_new_notes(tuple(Live.Clip.MidiNoteSpecification(pitch=n, start_time=0.0, duration={beats!r} * 0.75, velocity=110) for n in {notes!r}))
result = {{"pos": song.current_song_time, "mute": _t.mute, "start": _start, "loop": song.loop,
          "start_time": song.start_time}}
_t.mute = False
song.loop = False
# start_playing() plays from song.start_time (the start marker), not current_song_time
song.start_time = _start
song.current_song_time = _start
song.start_playing()
"""
    before = live.run(setup)
    peaks: list[float] = []
    t0 = time.time()
    while time.time() - t0 < listen_s:
        time.sleep(0.25)
        peaks.append(
            live.run(
                f"_t = next(x for x in song.tracks if x.name == {track!r}); "
                "result = max(_t.output_meter_left, _t.output_meter_right)"
            )
        )
    live.run(f"""
song.stop_playing()
_t = next(x for x in song.tracks if x.name == {track!r})
for _c in list(_t.arrangement_clips):
    if _c.name == "agent audition" and abs(_c.start_time - {before["start"]!r}) < 1e-6:
        _t.delete_clip(_c)
_t.mute = {before["mute"]!r}
song.loop = {before["loop"]!r}
song.start_time = {before["start_time"]!r}
song.current_song_time = {before["pos"]!r}
result = "ok"
""")
    return {
        "peak": round(max(peaks, default=0.0), 3),
        "series": [round(p, 2) for p in peaks],
        "sound": max(peaks, default=0.0) > 0.05,
    }
