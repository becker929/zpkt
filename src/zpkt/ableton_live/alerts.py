"""What the watchdog says on Anthony's phone, in plain words.

`rigwatch` finds problems; this module words them. A problem's own text stays as it is: it goes to watch.json, and it
makes the key that stops the same alert from repeating within the hour. So the words here can change freely.

Each alert says three things and names no file, runbook or code name:

- the title: what happened;
- the body: what that breaks, and when it is safe to ignore;
- then the one thing to do, as a place to click or a command to paste.

One cause often shows up as several problems. Live waiting at "Audio is disabled" has a dialog open, no output device
and a silent Remote Script. Those get the same alert, so the phone says it once. Different alerts are numbered, in the
order to fix them: a question on the Mac's screen stops everything else, and a reset needs the Mac's menu control.

Some problems are normal for a moment, and `worth_a_push` keeps those off the phone (Anthony, 27 December 2026: "Cut
them"). A running zpkt job is never sent. A dialog in Live, or a Live that does not respond, is sent only when two
looks in a row find it, because an export or a set that loads looks the same.
"""

from __future__ import annotations

import re
import shlex
import sys
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from zpkt.ableton_live import rig

MAX_BODY = 3500  # ntfy turns a longer message (4096 bytes) into an attachment
NOTHING_TO_DO = 9
DEVICE_BACK = re.compile(r"puts back (.+)$")
PROMPT_TEXT = re.compile(r"foreign prompt: ([^:]*)(?:: (.*))?$", re.DOTALL)


class Found(Protocol):
    """A rigwatch.Problem."""

    kind: str
    text: str


@dataclass(frozen=True)
class Alert:
    order: int  # lower is fixed first; NOTHING_TO_DO is left out when something else needs him
    title: str
    body: str
    resets: bool = False  # its command is `rig reset`, which stops the job that is using Live
    waits: bool = False  # sent only when the look before found it too


@dataclass
class Look:
    """What else the same look saw: it decides which words are true."""

    health: rig.Health = field(default_factory=rig.Health)
    app_prompts: frozenset[str] = frozenset()  # owners of prompts an app raised (the rest are macOS's own)
    asking: bool = False  # a prompt is on the Mac's screen
    busy: bool = False  # a zpkt job holds Live
    repair: dict[str, Any] = field(default_factory=dict)  # rigwatch's try at the missing output device
    answered: bool = False  # the watchdog closed Live's dialog itself


def command(*args: str) -> str:
    """The exact line to paste in Terminal: this zpkt by its full path, so it works in any folder."""
    exe, home = str(Path(sys.prefix) / "bin" / "zpkt"), f"{Path.home()}/"
    shown = "~/" + shlex.quote(exe.removeprefix(home)) if exe.startswith(home) else shlex.quote(exe)
    return " ".join([shown, "ableton_live", "rig", *args])


def _paste(line: str) -> str:
    return f"Paste this in Terminal on the Mac:\n{line}"


def _check_live() -> str:
    return (
        "To test Live, paste this in Terminal on the Mac. It plays one second of your set.\n"
        f"{command('check')}\n"
        'If it says "ready", all is well. If not, paste this. It tries to save your set, then restarts Live.\n'
        f"{command('reset', '--level', 'restart')}"  # a plain reset looks without playing, so it misses a stall
    )


# ---------------------------------------------------------------- one alert per cause


def _prompt(text: str, look: Look) -> Alert:
    m = PROMPT_TEXT.match(text)
    owner, said = (m.group(1), (m.group(2) or "").strip()) if m else ("", "")
    who = owner if owner in look.app_prompts else "your Mac"
    asks = f'It says: "{said}"\n' if said else ""
    return Alert(
        0,
        f"zpkt: {who} is asking you a question",
        f"{asks}zpkt can't use Live until you answer. It won't answer for you.\n\nAnswer it on the Mac's screen.",
    )


def _hammerspoon() -> Alert:
    return Alert(
        1,
        "zpkt: Hammerspoon isn't answering",
        "zpkt uses it to click in Live's menus. Exports and saves may fail.\n\n"
        "This restarts Hammerspoon. " + _paste("killall Hammerspoon; sleep 2; open -a Hammerspoon"),
    )


def _menu_control() -> Alert:
    return Alert(
        1,
        "zpkt: menu clicks are stuck on your Mac",
        "zpkt can't click in Live's menus. Exports and saves may fail.\n\n"
        "This restarts the part of macOS that clicks. "
        + _paste("killall osascript 'System Events'")
        + "\nIf this alert comes back, restart the Mac.",
    )


def _closed() -> Alert:
    return Alert(
        2,
        "zpkt: Live is closed",
        "Live quit or crashed. If you closed it yourself, ignore this.\n\n"
        "This opens Live again. It also recovers unsaved work if Live offers to. "
        + _paste(command("reset"))
        + "\nThen check that the right set is open.",
        resets=True,
    )


def _waiting(look: Look) -> Alert:
    if look.answered:
        return Alert(
            NOTHING_TO_DO,
            "zpkt: Live asked a question, and zpkt closed it",
            "Nothing to do. zpkt pressed the safe answer.",
        )
    last = look.health.last_message
    return Alert(
        3,
        "zpkt: Live is waiting for your answer",
        "Live has a message or window open. zpkt can't use Live until it's closed.\n"
        + (f'The last message Live showed was: "{last[:160]}"\n' if last else "")
        + "If zpkt is exporting right now, ignore this.\n\nIf not, answer it in Live on the Mac's screen.",
        waits=True,
    )


def _silent(look: Look, text: str = "") -> Alert:
    title = "zpkt: Live has no sound"
    affects = "Live isn't connected to any speakers or audio interface. Anything you export will be silent."
    if look.asking and "skipped" in look.repair:
        return Alert(4, title, f"{affects}\n\nzpkt will fix this itself once the question on your Mac is answered.")
    if look.busy and "skipped" in look.repair:
        return Alert(
            4,
            title,
            f"{affects}\n\nNothing to do yet. zpkt will fix this itself when its running job ends. "
            "That job's audio may be silent, so listen to it.",
        )
    tried = " zpkt tried to fix it and couldn't." if look.repair.get("asked") else ""
    was = DEVICE_BACK.search(text)
    return Alert(
        4,
        title,
        f"{affects}{tried}\n\n"
        + ("First close the message in Live. " if look.health.dialogs else "")
        + "In Live, open Settings > Audio. Pick a device under Audio Output Device."
        + (f" The last one that worked was {was.group(1)}." if was else ""),
    )


def _frozen() -> Alert:
    return Alert(
        5,
        "zpkt: Live isn't responding",
        "zpkt can't play, change or export anything. If Live is opening a set or exporting, ignore this.\n\n"
        "If not, this tries to save your set, then restarts Live. " + _paste(command("reset")),
        resets=True,
        waits=True,
    )


def _mac_sound() -> Alert:
    return Alert(
        6,
        "zpkt: the Mac couldn't play a test sound",
        "This is harmless if the Mac's sound goes to a TV that's off.\n\n" + _check_live(),
        resets=True,
    )


def _stalled() -> Alert:
    return Alert(
        6,
        "zpkt: Live's sound stalled",
        "Something you exported just before this may have gaps or silence.\n\n" + _check_live(),
        resets=True,
    )


def _sound_back() -> Alert:
    return Alert(
        8,
        "zpkt: Live lost its sound, but it's back",
        "Nothing to fix. If you exported something just before this, listen to it. It may be silent.",
    )


def _leftovers() -> Alert:
    return Alert(
        7,
        "zpkt: a zpkt job stopped halfway",
        "It may have left an extra track or changed settings in your set. "
        "Clean up before you change the mix. Otherwise zpkt may undo your changes later.\n\n"
        "This stops playback, deletes any track named Render and puts the settings back. " + _paste(command("reset")),
        resets=True,
    )


def _recording() -> Alert:
    return Alert(
        7,
        "zpkt: recording is on in Live",
        "If you or zpkt is recording, ignore this. If not, pressing play may record over your set.\n\n"
        "This stops playback and turns recording off. " + _paste(command("reset")),
        resets=True,
    )


def _unsure() -> Alert:
    return Alert(
        8,
        "zpkt: a check on Live didn't finish",
        "zpkt can't tell if Live is OK. You can ignore this once.\n\n"
        "If it comes back, run the check yourself and send Claude what it prints. " + _paste(command("watch")),
    )


# ---------------------------------------------------------------- from a problem to its alert


def _rig(text: str, look: Look) -> Alert | None:
    """One of rig.check's problems (rig._check). Problems with one cause get that cause's alert."""
    h = look.health
    if text == "Live is not running" or (not h.live_running and text.startswith("macOS cannot play a sound")):
        return _closed()  # its reset restarts the Mac's sound too
    if text.startswith("Live has no audio output device"):
        return _silent(look, text)
    if text.startswith("Live shows "):
        return _waiting(look)
    if text.startswith("Live is busy with"):
        return None
    if text.startswith("Live does not answer"):
        return _waiting(look) if h.dialogs else _frozen()  # an open dialog is why it does not answer
    if text.startswith("macOS cannot play a sound"):
        return _mac_sound()
    if text == "Live is recording":
        if look.busy:
            return None  # the job records
        return _leftovers() if h.render_tracks or h.undone else _recording()
    if "leftover Render track" in text:
        return None if look.busy else _leftovers()
    if text.startswith("an interrupted command left"):
        return _leftovers()
    return _unsure()


def _audio_log(look: Look, text: str) -> Alert:
    h = look.health
    if not h.live_running:
        return _closed()
    if h.device == rig.NO_DEVICE:
        return _silent(look, " ".join(p for p in h.problems if "audio output device" in p))
    if h.device and "Audio queue timeout" not in text:
        return _sound_back()
    return _stalled()


def alert_for(problem: Found, look: Look) -> Alert | None:
    """The problem's alert, or None for what a running zpkt job makes normal."""
    if problem.kind == "prompt":
        return _prompt(problem.text, look)
    if problem.kind == "supervisor":
        return _hammerspoon() if problem.text.startswith("hammerspoon") else _menu_control()
    if problem.kind == "audio-log":
        return _audio_log(look, problem.text)
    if problem.kind == "rig":
        return _rig(problem.text, look)
    return _unsure()


def waiting(problems: Iterable[Found], look: Look) -> set[str]:
    """The titles of the alerts that need a second look; the next look gets them as `before`."""
    return {a.title for p in problems if (a := alert_for(p, look)) and a.waits}


def worth_a_push(problem: Found, look: Look, before: Collection[str]) -> bool:
    """Not what a running job makes normal, nor what only this look has found (`before`: the last look's `waiting`)."""
    a = alert_for(problem, look)
    return a is not None and (not a.waits or a.title in before)


def message(problems: Iterable[Found], look: Look) -> tuple[str, str]:
    """(title, body) of the one push for these problems (each `worth_a_push`): each cause once, the one to fix first on
    top."""
    alerts = sorted({a for p in problems if (a := alert_for(p, look))}, key=lambda a: (a.order, a.title))
    alerts = [a for a in alerts if a.order != NOTHING_TO_DO] or alerts[:1]
    first = alerts[0]
    before = ""
    if look.asking and first.order > 0:  # it was sent earlier in the hour, and still stops every fix below
        before = "First answer the question on your Mac's screen.\n\n"
    elif look.busy and any(a.resets for a in alerts):
        before = "First let zpkt's running job end. A reset would stop it.\n\n"
    if len(alerts) == 1:
        return first.title, (before + first.body)[:MAX_BODY]
    parts = [f"{n}. {a.title.removeprefix('zpkt: ')}\n{a.body}" for n, a in enumerate(alerts, 1)]
    intro = "Fix these in order. The first may clear the rest.\n\n"
    return f"{first.title} (+{len(alerts) - 1} more)", (before + intro + "\n\n".join(parts))[:MAX_BODY]
