"""Foreign prompts on the rig's screen: macOS permission prompts and app alerts that are not Live's.

A prompt macOS draws (UserNotificationCenter, CoreServicesUIAgent, SecurityAgent, universalAccessAuthWarn) or an
alert another app raises in front of Live (a Calendar location prompt) takes the key focus: keystrokes meant for Live
go to it, and Return or Escape would answer a question that is Anthony's to answer. Some freeze Live until answered.
Until 2026-11 only the learn-tutorial skill looked for them (`live_step.py system_prompts`); this module is that check
in zpkt's core, read-only, so `session.check`, `rig.check` and the watchdog (`zpkt.ableton_live.rigwatch`) all see them.

One System Events query lists the windows of each prompt agent and the dialogs of the front app when it is not Live.
Nothing here presses, closes or focuses anything.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from zpkt.ableton_live import ui

PROMPT_AGENTS = (
    "UserNotificationCenter",
    "CoreServicesUIAgent",
    "SecurityAgent",
    "universalAccessAuthWarn",
    "CoreLocationAgent",
)
ALERT_SUBROLES = ("AXDialog", "AXSystemDialog")
TIMEOUT_S = 20.0


@dataclass(frozen=True)
class Prompt:
    owner: str  # the process that drew it
    text: str  # its title and static texts, as accessibility reads them ("" when it reads nothing)
    kind: str  # "system" (a macOS prompt agent) or "app" (an alert of the front app, which is not Live)

    def __str__(self) -> str:
        return f"{self.owner}: {self.text[:120]}" if self.text else self.owner

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def _script() -> str:
    agents = "{" + ", ".join(ui._q(n) for n in PROMPT_AGENTS) + "}"
    subroles = "{" + ", ".join(ui._q(s) for s in ALERT_SUBROLES) + "}"
    return f"""tell application "System Events"
  set AppleScript's text item delimiters to " "
  set fp to first process whose frontmost is true
  set out to {{"front=" & (name of fp)}}
  repeat with nm in {agents}
    if exists process (nm as text) then
      repeat with w in (windows of process (nm as text))
        set t to ""
        try
          set t to (name of w) as text
        end try
        try
          set t to t & " " & ((value of static texts of w) as text)
        end try
        set end of out to "system|" & (nm as text) & "|" & t
      end repeat
    end if
  end repeat
  if name of fp is not {ui._q(ui.PROCESS)} and {agents} does not contain (name of fp) then
    repeat with w in (windows of fp)
      set sr to ""
      try
        set sr to (subrole of w) as text
      end try
      if {subroles} contains sr then
        set t to ""
        try
          set t to (name of w) as text
        end try
        try
          set t to t & " " & ((value of static texts of w) as text)
        end try
        set end of out to "app|" & (name of fp) & "|" & t
      end if
    end repeat
  end if
  set AppleScript's text item delimiters to linefeed
  return out as text
end tell"""


def _read() -> str:
    """The raw listing (tests replace this; tests/conftest.py makes it an empty screen for every test)."""
    return ui.osa(_script(), timeout=TIMEOUT_S)


def parse(out: str) -> tuple[str, list[Prompt]]:
    """(front app, prompts) from the listing. A static text with a line break continues the entry above it."""
    front = ""
    entries: list[list[str]] = []
    for line in out.splitlines():
        if line.startswith("front="):
            front = line.removeprefix("front=").strip()
        elif line.startswith(("system|", "app|")):
            parts = line.split("|", 2)
            entries.append(parts + [""] * (3 - len(parts)))
        elif entries and line.strip():
            entries[-1][2] += " " + line.strip()
    prompts = [Prompt(owner=o.strip(), text=" ".join(t.split()), kind=k) for k, o, t in entries if o.strip()]
    return front, prompts


def scan() -> tuple[str, list[Prompt]]:
    """(front app, open foreign prompts). Raises ui.UiError when System Events cannot be read (hung, no grant)."""
    return parse(_read())


def open_prompts() -> list[Prompt]:
    """The open foreign prompts, or [] when they cannot be read (the caller's own GUI reads report that)."""
    try:
        return scan()[1]
    except ui.UiError:
        return []


def describe(prompts: list[Prompt]) -> str:
    return f"{len(prompts)} foreign prompt(s) on screen: " + "; ".join(str(p) for p in prompts)


HINT = (
    "leave it for Anthony (it is his to answer; keys sent now could answer it), "
    "or answer it by computer use after reading it (src/zpkt/ableton_live/README.md, 'When the watchdog pages you')"
)
