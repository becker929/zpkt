"""The architecture, checked on the source: which package may import which (LAYERS), and that nothing below the app
opens a connection.

Only zpkt.app opens connections, and hands them in. A static AST check, so a module that sneaks one in fails here.
Allowed: the fakes in testing/, transport.py (it is the LiveClient itself) and the audio command line. The `zpkt ableton_live`
command modules no longer construct a LiveClient: they ask cli_options.connect, which goes through the app (or, with
--direct, builds the client its caller passed in).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "zpkt"
# Every part of src/zpkt, top first, and the parts it may import. A new folder or file there needs a line here, so it
# cannot escape the rule. src/zpkt/app/README.md ("How it fits") has the same picture for a reader.
LAYERS: dict[str, frozenset[str]] = {
    "start": frozenset({"cli", "program"}),  # `zpkt`, in Rust or in Python
    "cli": frozenset({"app", "daw", "engine", "ableton_live", "audio", "terminal"}),  # the `zpkt` command
    "app": frozenset({"daw", "engine", "ableton_live", "audio", "program", "terminal"}),
    "daw": frozenset({"ableton_live", "audio", "program", "terminal"}),
    "engine": frozenset({"ableton_live", "audio", "terminal"}),
    "ableton_live": frozenset({"terminal"}),
    "audio": frozenset({"terminal"}),
    "program": frozenset(),  # where `zpkt` in Rust is
    "terminal": frozenset(),  # how help text is printed
}
# An import that goes up, with the reason. It can only shrink.
UPWARD = {
    ("ableton_live/app_transport.py", "app"): "finds the app's client by name, for the `zpkt ableton_live` commands",
}
LIBRARIES = ("ableton_live", "audio", "daw", "engine")  # what sits under the app

# Files in the libraries that may open a connection, with the reason.
ALLOWED = {
    "ableton_live/transport.py": "it is the LiveClient: the one place a connection to Live is made",
    "audio/cli.py": "the `zpkt audio` command line",
    "ableton_live/rig.py": "setup and doctor stay direct: the rig check and reset build a client when none is given",
    "ableton_live/rigwatch.py": "the watchdog's phone page (one ntfy POST); it runs with no app and never reaches Live",
    "daw/rust_host.py": "a pair of ends for a child process of its own, as a pipe is; nothing else can reach it",
    "daw/openrouter.py": "`zpkt daw chat` asks a model at OpenRouter, only while daw_chat is on; it never reaches Live",
    "daw/offline.py": "finds a free port for the small model's server on this machine, and asks whether it is ready",
    "daw/keep.py": "`zpkt daw render` asks `zpkt daw keep`, over a file of the user's own; it never reaches Live or a net",
}
# Known debt, listed so it cannot grow: file -> how many places still build a LiveClient. None now: the reload loop's
# probe in session.py uses the connection it is handed.
DEBT: dict[str, int] = {}
ALLOWED_PARTS = {"testing": "the fakes", "remote_scripts": "runs inside Live and is its server"}

SOCKET_CALLS = {"socket", "create_connection", "create_server", "socketpair", "fromfd"}
HTTP_CALLS = {"urlopen", "HTTPConnection", "HTTPSConnection"}


def allowed(path: Path) -> bool:
    rel = path.relative_to(SRC).as_posix()
    return (
        rel in ALLOWED
        or rel in DEBT
        or (path.name == "cli.py" and path.parent.name == "audio")
        or any(part in ALLOWED_PARTS for part in path.relative_to(SRC).parts)
    )


def violations(path: Path) -> list[str]:
    """Where a module constructs a LiveClient or opens a socket (or an HTTP connection)."""
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        base = fn.value.id if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else ""
        if name == "LiveClient" or (base == "socket" and name in SOCKET_CALLS) or name in HTTP_CALLS:
            found.append(f"{path.relative_to(SRC)}:{node.lineno} calls {base + '.' if base else ''}{name}")
    return found


def files_of(lib: str) -> list[Path]:
    """A library's modules. A folder that is missing or empty fails here: a check that reads no files proves nothing."""
    found = sorted((SRC / lib).rglob("*.py"))
    assert found, f"no Python files in src/zpkt/{lib}: was the folder renamed? Update LIBRARIES and ALLOWED"
    return found


def library_files() -> list[Path]:
    return [p for lib in LIBRARIES for p in files_of(lib)]


def test_a_library_folder_that_is_not_there_fails_the_check():
    with pytest.raises(AssertionError, match="was the folder renamed"):
        files_of("no_such_library")


def test_no_library_module_constructs_a_liveclient_or_opens_a_socket():
    bad = [v for p in library_files() if not allowed(p) for v in violations(p)]
    assert bad == [], "a library opened a connection; the app hands one in instead:\n" + "\n".join(bad)


def test_known_debt_does_not_grow_and_is_removed_when_paid():
    for rel, count in DEBT.items():
        found = len(violations(SRC / rel))
        assert found <= count, f"{rel} opens {found} connections; the list says {count}: do not add more"
        assert found == count, f"{rel} now opens {found}: update DEBT (remove it when it is 0)"


def test_the_check_sees_what_it_looks_for(tmp_path):
    f = tmp_path / "x.py"
    f.write_text(
        "import socket\nfrom zpkt.ableton_live.transport import LiveClient\ns = socket.socket()\nc = LiveClient()\n"
    )
    got = violations_in(f)
    assert len(got) == 2 and "socket.socket" in got[0] and "LiveClient" in got[1]


def violations_in(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            base = fn.value.id if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else ""
            if name == "LiveClient" or (base == "socket" and name in SOCKET_CALLS):
                out.append(f"{base + '.' if base else ''}{name}")
    return out


def test_the_allowed_list_is_short_and_every_entry_exists():
    for rel in ALLOWED:
        assert (SRC / rel).exists(), f"{rel} is allowed but not there: drop it from ALLOWED"
    assert len(ALLOWED) <= 8


def test_the_app_owns_the_connections():
    """Outside the libraries, only the app's connections build a LiveClient or bind a socket. The other places are the
    HTTP clients of the app (client.py; page_cli.py goes through it): they open HTTP to the app and never reach Live."""
    owners = {p.relative_to(SRC).as_posix() for p in (SRC / "app").rglob("*.py") if violations(p)}
    # ask/mcp.py is the agents' tool server: a client of the app over HTTP (urlopen to the app), never of Live.
    assert owners == {"app/connections.py", "app/client.py", "app/ask/mcp.py"}
    assert violations(SRC / "app" / "ask" / "mcp.py") and all(
        "urlopen" in v for v in violations(SRC / "app" / "ask" / "mcp.py")
    )


def test_adapters_do_not_import_zpkt_live_to_change_it():
    """An adapter reaches Live only through the bus: it imports no module that talks to Live."""
    for p in (SRC / "app" / "adapters").glob("*.py"):
        imported = {n.module for n in ast.walk(ast.parse(p.read_text())) if isinstance(n, ast.ImportFrom) and n.module}
        assert not [m for m in imported if m.startswith("zpkt.ableton_live")], f"{p.name} imports {imported}"


ROOT = SRC.parents[1]
# contrib's direct LiveClient() calls, file -> how many. It can only shrink: a new one goes through the app
# (LiveClient.via_app / AppClient). meter.py stays: its levels read wants a plain connection with its own timeout.
CONTRIB_DIRECT: dict[str, int] = {"contrib/mixdesk/meter.py": 1}


def imported_modules(path: Path, top_level_only: bool = False) -> set[str]:
    """Every module a file imports, by its full name: `from zpkt.app import bus` is zpkt.app and zpkt.app.bus, `from .
    import bus` is counted from the file's own package, and so is a name given to import_module. With
    `top_level_only`, only imports that run at import time (not in a def)."""
    package = path.relative_to(SRC.parent).parent.parts if path.is_relative_to(SRC) else ()

    def of(n: ast.AST) -> set[str]:
        if isinstance(n, ast.Import):
            return {a.name for a in n.names}
        if isinstance(n, ast.ImportFrom):
            base = package[: len(package) - n.level + 1] if n.level else ()
            module = ".".join([*base, *([n.module] if n.module else [])])
            return {module} | {f"{module}.{a.name}" for a in n.names}
        if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant):
            fn, name = n.func, n.args[0].value
            called = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if called in ("import_module", "__import__") and isinstance(name, str):
                return {name}
        return set()

    def walk(node: ast.AST) -> set[str]:
        found = of(node)
        for child in ast.iter_child_nodes(node):
            if not (top_level_only and isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda)):
                found |= walk(child)
        return found

    return walk(ast.parse(path.read_text()))


def imports_of(modules: set[str], prefix: str) -> list[str]:
    return sorted(m for m in modules if m == prefix or m.startswith(prefix + "."))


def parts_of(src: Path) -> dict[str, list[Path]]:
    """Each part of the package (a folder, or a file by its name) and its modules."""
    parts = {d.name: sorted(d.rglob("*.py")) for d in src.iterdir() if d.is_dir() and any(d.rglob("*.py"))}
    return parts | {f.stem: [f] for f in src.glob("*.py") if f.stem != "__init__"}


def parts_imported(path: Path, own: str) -> set[str]:
    """The other parts of zpkt a module imports, at the top or inside a function."""
    names = {m.split(".")[1] for m in imports_of(imported_modules(path), "zpkt") if "." in m}
    return names - {own}


def test_every_part_of_the_package_has_a_place_in_the_layers():
    assert set(parts_of(SRC)) == set(LAYERS), "say in LAYERS (and the README's picture) what the new part may import"


def test_the_layers_have_no_circle():
    order = list(LAYERS)
    for part, below in LAYERS.items():
        assert all(order.index(b) > order.index(part) for b in below), f"{part} may import only what is listed under it"


@pytest.mark.parametrize("part", list(LAYERS))
def test_a_part_imports_only_the_layers_below_it(part):
    """An import inside a function counts too: it hides the circle, it does not remove it."""
    bad = [
        f"{rel} imports zpkt.{other}"
        for p in parts_of(SRC)[part]
        for rel in [p.relative_to(SRC).as_posix()]
        for other in sorted(parts_imported(p, part) - LAYERS[part])
        if (rel, other) not in UPWARD
    ]
    assert bad == [], "move what is shared below, or hand it in from above:\n" + "\n".join(bad)


def test_the_upward_list_is_removed_when_paid():
    for rel, other in UPWARD:
        assert other in parts_imported(SRC / rel, rel.split("/")[0]), f"{rel} no longer imports {other}: drop its line"


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("from zpkt.app import bus", {"app"}),
        ("from zpkt import app", {"app"}),
        ("import zpkt.app.bus as b", {"app"}),
        ("from ..app import bus", {"app"}),
        ("from .. import app", {"app"}),
        ("def f():\n    from zpkt.app.bus import Bus", {"app"}),
        ("import importlib\nx = importlib.import_module('zpkt.app.client')", {"app"}),
        ("from zpkt.daw import runs\nfrom . import plan\nfrom .plan import x\nimport json", set()),
    ],
)
def test_the_layer_check_sees_every_way_to_import(tmp_path, monkeypatch, line, found):
    src = tmp_path / "zpkt"
    (src / "daw").mkdir(parents=True)
    f = src / "daw" / "x.py"
    f.write_text(line + "\n")
    monkeypatch.setitem(globals(), "SRC", src)
    assert parts_imported(f, "daw") == found


def test_src_never_imports_contrib_or_harness_at_module_top_level():
    bad = []
    for p in SRC.rglob("*.py"):
        mods = imported_modules(p, top_level_only=True)
        bad += [f"{p.relative_to(SRC)} imports {m}" for top in ("contrib", "harness") for m in imports_of(mods, top)]
    assert bad == []


def test_contrib_direct_liveclients_only_shrink():
    found = {}
    for p in (ROOT / "contrib").rglob("*.py"):
        if "tests" in p.parts or ".venv" in p.parts:
            continue
        n = sum(
            1
            for node in ast.walk(ast.parse(p.read_text()))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "LiveClient"
        )
        if n:
            found[p.relative_to(ROOT).as_posix()] = n
    for rel, n in found.items():
        assert rel in CONTRIB_DIRECT, f"{rel} builds a LiveClient: go through the app (LiveClient.via_app)"
        assert n <= CONTRIB_DIRECT[rel], f"{rel} builds {n} LiveClients; the list says {CONTRIB_DIRECT[rel]}"
    for rel, n in CONTRIB_DIRECT.items():
        assert found.get(rel, 0) == n, f"{rel} now builds {found.get(rel, 0)}: update CONTRIB_DIRECT (drop it at 0)"
