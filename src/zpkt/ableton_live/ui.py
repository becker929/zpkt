"""Live's GUI through AppleScript: menus, windows, dialogs, and the pointer.

Only what the LOM cannot do goes through the GUI: Edit-menu time edits, saving, the Export dialog,
and reading which set is in front. Every call runs osascript against System Events, which needs
the Accessibility grant. That grant belongs to the program that runs osascript, and Claude Code's
path changes with each update, so direct calls can start failing (-1728, "not allowed assistive
access"). Hammerspoon holds a grant at a stable path, so `osa` then reruns the script as a child
of Hammerspoon (`hs -c`), as the skill's osa.sh did.
"""

from __future__ import annotations

import ctypes
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

PROCESS = "Live"  # System Events' name for Live's process, whatever the edition
REAP_SCRIPT = Path(__file__).with_name("reap_modals.applescript")

_NO_ACCESS = re.compile(r"-1728|-1719|-25211|not allowed assistive access")
_HS_FAIL = "__OSA_FAIL__"
_direct_works = False  # once a direct call succeeded, a -1728 is a real error, not a missing grant


class UiError(RuntimeError):
    """osascript failed: Live is not running, there is no Accessibility grant, or the script erred."""


def default_timeout() -> float:
    """ZPKT_UI_TIMEOUT seconds (read at each call), else 30."""
    return float(os.environ.get("ZPKT_UI_TIMEOUT", "30"))


def osa(script: str, *, timeout: float | None = None) -> str:
    """Run AppleScript source; return its output, stripped. Raise UiError if it fails."""
    t = default_timeout() if timeout is None else timeout
    return _osascript(["-e", script], t)


def osa_file(path: str | os.PathLike[str], *args: str, timeout: float = 900) -> str:
    """Run an AppleScript file with arguments; return its output, stripped. Raise UiError if it fails."""
    return _osascript([os.fspath(path), *args], timeout)


def _osascript(argv: list[str], timeout: float) -> str:
    global _direct_works
    try:
        run = subprocess.run(["osascript", *argv], capture_output=True, text=True, timeout=timeout)
        if run.returncode == 0:
            _direct_works = True
        elif not _direct_works and _NO_ACCESS.search(run.stderr) and shutil.which("hs"):
            run = _via_hammerspoon(argv, timeout)
    except subprocess.TimeoutExpired as exc:
        # A hung script (a modal Live raised, System Events stuck) is a failure like any other,
        # so the session guards stop cleanly instead of crashing on the exception.
        raise UiError(f"osascript did not finish in {timeout:g} s") from exc
    if run.returncode != 0:
        raise UiError((run.stderr or run.stdout).strip()[-400:] or f"osascript exited {run.returncode}")
    return run.stdout.strip()


def _via_hammerspoon(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run osascript as a child of Hammerspoon, which inherits its Accessibility grant."""
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
        f.write("#!/bin/bash\nexec osascript " + " ".join(map(shlex.quote, argv)) + " 2>&1\n")
    os.chmod(f.name, 0o700)
    try:
        lua = f"local out, ok = hs.execute([[{f.name}]]); return (out or '') .. (ok and '' or '\\n{_HS_FAIL}')"
        hs = subprocess.run(["hs", "-c", lua], capture_output=True, text=True, timeout=timeout)
    finally:
        os.unlink(f.name)
    lines = [line for line in hs.stdout.splitlines() if not line.startswith("-- Loading extension")]
    failed = hs.returncode != 0 or _HS_FAIL in lines
    out = "\n".join(line for line in lines if line != _HS_FAIL)
    return subprocess.CompletedProcess(hs.args, int(failed), "" if failed else out, out if failed else "")


def _q(text: str) -> str:
    """An AppleScript string literal."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def menu_enabled(menu: str, item: str) -> bool:
    return (
        osa(
            f'tell application "System Events" to tell process {_q(PROCESS)} to get enabled of '
            f"menu item {_q(item)} of menu {_q(menu)} of menu bar 1"
        )
        == "true"
    )


def menu(menu: str, item: str, tries: int = 6, wait_s: float = 0.4) -> bool:
    """Click Menu > Item once it is enabled. False if it stays disabled: Live greys items out while
    it is busy, and some (Delete Time) until a time selection exists."""
    for _ in range(tries):
        if menu_enabled(menu, item):
            osa(
                f'tell application "System Events" to tell process {_q(PROCESS)} to click '
                f"menu item {_q(item)} of menu {_q(menu)} of menu bar 1"
            )
            return True
        time.sleep(wait_s)
    return False


def to_front() -> None:
    """Put Live in front of the other apps, so its Arrangement can take the keyboard focus."""
    osa(f'tell application "System Events" to tell process {_q(PROCESS)} to set frontmost to true')


def front_app() -> str:
    """The name of the app in front, or "" when it cannot be read. For a failure's message only."""
    try:
        return osa('tell application "System Events" to get name of first process whose frontmost is true')
    except (UiError, OSError):
        return ""


def front_title() -> str:
    """The front window's title, which is the open set's name. UiError if Live shows no window.

    A floating plug-in window in front is not the set: it has no title, or its plug-in's ("Serum 2/Bass", which
    song.save took for the set's name on 6 Dec 2026). Nor is a leftover popup (`popup`): Live leaves an empty
    66 x 20 "Window" after loading a set, and on 7-8 Dec 2026 the app took "Window" for the set, skipped saving
    the real one before an open, and Live's "Save changes?" prompt then held Live for hours. Then the set's own
    window is read instead, unless a dialog is open (callers treat "" as "not a set in front").
    """
    found = _listing()
    if not found:
        raise UiError("Live shows no window")
    real = [w for w in found if not popup(w)]
    if real:
        title, subrole = real[0][0], real[0][1]
        if title and subrole != "AXFloatingWindow":
            return title
    if any(w[1] == "AXDialog" for w in real):
        return ""
    return next((w[0] for w in real if w[1] == "AXStandardWindow"), "")


_WINDOWS = f"""tell application "System Events" to tell process {_q(PROCESS)}
  set out to {{}}
  repeat with w in every window
    try
      set m to "?"
      try
        set m to (value of attribute "AXModal" of w) as text
      end try
      set z to size of w
      set end of out to ((name of w) as text) & "|" & ((subrole of w) as text) & "|" & m & "|" & ((item 1 of z) as text) & "|" & ((item 2 of z) as text)
    end try
  end repeat
  set AppleScript's text item delimiters to linefeed
  return out as text
end tell"""


# A window Live calls a dialog that is neither modal nor this big is a leftover popup, not a question: Live left a
# 66 x 20 "Window" with nothing in it on 8 December 2026 after a real dialog was answered, and every move was refused.
DIALOG_MIN = (120, 60)


def _listing() -> list[tuple[str, str, str, int, int]]:
    """(name, subrole, modal "true"/"false"/"?", width, height) of every Live window."""
    out = []
    for line in osa(_WINDOWS).splitlines():
        if "|" not in line:
            continue
        parts = line.rsplit("|", 4)
        if len(parts) == 5 and parts[3].isdigit() and parts[4].isdigit():
            out.append((parts[0], parts[1], parts[2], int(parts[3]), int(parts[4])))
        else:  # an answer without sizes: taken as a full window
            name, subrole = line.rsplit("|", 1)
            out.append((name, subrole, "?", 9999, 9999))
    return out


def windows() -> list[tuple[str, str]]:
    """(name, subrole) of every Live window; dialogs have the subrole "AXDialog"."""
    return [(name, subrole) for name, subrole, *_ in _listing()]


def popup(w: tuple[str, str, str, int, int]) -> bool:
    """A window of `_listing` that Live calls a dialog but that asks nothing: not modal, smaller than DIALOG_MIN."""
    _, subrole, modal, width, height = w
    return subrole == "AXDialog" and modal == "false" and (width < DIALOG_MIN[0] or height < DIALOG_MIN[1])


def dialogs() -> int:
    """How many dialogs Live has open (an Export dialog, a Save panel, a prompt): windows with the subrole
    "AXDialog", except a leftover popup that asks nothing (`popup`)."""
    return sum(w[1] == "AXDialog" and not popup(w) for w in _listing())


_CLOSE_DIALOGS = f"""tell application "System Events" to tell process {_q(PROCESS)}
  try
    perform action "AXPress" of (first button of splitter group 1 of window "Save" whose title is "Cancel")
  end try
  delay 0.5
  try
    perform action "AXPress" of (first button of group 1 of window "Export Audio/Video" whose description is "Cancel")
  end try
end tell"""


def close_dialogs() -> None:
    """Cancel a leftover Save panel and Export dialog (an interrupted export leaves both open)."""
    osa(_CLOSE_DIALOGS)
    time.sleep(0.5)


def reap_modals(reap: bool = False) -> str:
    """Report Live's modal dialogs ("CLEAN" if none); with reap, press their safe button.

    Only Cancel, Don't Save, No, Close or OK (or Escape on a Save/Open/Export panel); never Save,
    Replace, Yes or Delete. A modal with only destructive buttons is reported as "ABORT | ...".
    """
    return osa_file(REAP_SCRIPT, "reap" if reap else "check", timeout=30)


class _Point(ctypes.Structure):
    _fields_ = (("x", ctypes.c_double), ("y", ctypes.c_double))


class _Rect(ctypes.Structure):
    _fields_ = (("origin", _Point), ("size", _Point))


def park_cursor() -> None:
    """Put the pointer in the middle of the main display (the one with the menu bar).

    The export script clicks the Save panel's name field with cliclick, which moves the real
    pointer; parking it afterwards hands it back where the person at the Mac expects it. Best effort: a failure
    here must not hide the export's own result.
    """
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayBounds.argtypes = [ctypes.c_uint32]
        cg.CGDisplayBounds.restype = _Rect
        cg.CGWarpMouseCursorPosition.argtypes = [_Point]
        b = cg.CGDisplayBounds(cg.CGMainDisplayID())
        cg.CGWarpMouseCursorPosition(_Point(b.origin.x + b.size.x / 2, b.origin.y + b.size.y / 2))
    except (OSError, AttributeError):
        pass
