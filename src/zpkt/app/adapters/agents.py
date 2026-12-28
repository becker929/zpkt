"""The Agents adapter: Ask, the chat with Claude and Gemini, and the tools they may use.

It makes the Ask service (zpkt.app.ask), puts the agent commands on the bus (zpkt.app.agent_commands) and gives
the web server the /app/ask/ routes, as a mount (zpkt.app.mounts). Agents reach the app only through those commands, tagged `agent` by the
bus. This module changes nothing in Live and imports nothing from zpkt.ableton_live.

Data lives in ZPKT_ASK_DIR (or the rig's ask_dir; Settings.ask_dir), in Zpkt web's file forms: point it at a copy of
Zpkt web's data folder to carry its sessions over. Keys come only from the secret lookup (HARNESS_<NAME>, then the Keychain), or the `secret` given.
"""

from __future__ import annotations

import getpass
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zpkt.app import agent_commands
from zpkt.app.adapters import AdapterSpec, AppContext
from zpkt.app.ask.claude import ClaudeProvider
from zpkt.app.ask.gemini import GeminiProvider
from zpkt.app.ask.gist import LINE_RULE, Gists, Haiku
from zpkt.app.ask.provider import Provider
from zpkt.app.ask.routes import PREFIX, AskRoutes
from zpkt.app.ask.service import Ask
from zpkt.app.ask.tools import ToolGate

GUIDE = Path(__file__).resolve().parents[1] / "static" / "ask" / "agent-guide.md"
GUIDE_WITHOUT_LIVE = GUIDE.with_name("agent-guide-daw.md")  # in an app that runs without Live
LINE_GUIDE = Path(__file__).resolve().parents[1] / "static" / "line" / "agent-line.md"  # the timeline's conversation

LINE_WITHOUT_LIVE = (
    "This conversation is on the timeline page. It shows a song that is open in Ableton Live, and this app runs without "
    "Live, so it is empty. Say that in one line, and do what is asked with your other tools."
)

Secret = Callable[[str], str | None]


# The Keychain items, by key name. ZPKT_KEYCHAIN_<NAME> names another item (a different login on another Mac).
KEYCHAIN = {"oauth": "zpkt-claude-oauth", "gemini": "zpkt-gemini-api-key"}


def keychain_secret(name: str, run: Callable[..., Any] = subprocess.run) -> str | None:
    """HARNESS_<NAME> from the environment, then the Keychain item for `name`; None when neither has it."""
    if value := os.environ.get(f"HARNESS_{name.upper()}"):
        return value
    service = os.environ.get(f"ZPKT_KEYCHAIN_{name.upper()}") or KEYCHAIN.get(name)
    if not service:
        return None
    try:
        out = run(
            ["security", "find-generic-password", "-s", service, "-a", getpass.getuser(), "-w"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = out.stdout.strip()
    return value if out.returncode == 0 and value else None


def default_secret() -> Secret:
    """The secret lookup: HARNESS_<NAME> from the environment, then the Keychain. A caller with another source (a
    secret manager) passes its own `secret` to AgentsAdapter."""
    return keychain_secret


class AgentsAdapter:
    name = "agents"

    def __init__(
        self,
        context: AppContext,
        data_dir: Path | None = None,
        secret: Secret | None = None,
        providers: dict[str, Provider] | None = None,
        home: Path | None = None,
    ) -> None:
        self.context = context
        self.data_dir = data_dir or context.settings.ask_dir
        self.secret = secret or default_secret()
        self.providers = providers
        self.home = home
        self.ask: Ask | None = None
        self.routes: AskRoutes | None = None

    def start(self) -> None:
        bus = self.context.bus
        agent_commands.register(bus, self.context.desk)
        providers = self.providers or self.default_providers()
        live = self.context.settings.live
        guide = (GUIDE if live else GUIDE_WITHOUT_LIVE).read_text()
        self.ask = Ask(
            self.data_dir, providers, ToolGate(bus), guide, home=self.home, now=self.song_now, song=self.song_key
        )
        if not live:
            self.ask.kind_guides["line"] = LINE_WITHOUT_LIVE
        elif LINE_GUIDE.exists():
            self.ask.kind_guides["line"] = LINE_GUIDE.read_text().replace("{line rule}", LINE_RULE)
        self.ask.trusted_kinds.add("line")  # the timeline's proposals run without a card ("Bypass the ask for line")
        claude = providers.get("claude")
        if isinstance(claude, ClaudeProvider):  # the timeline's activity line in plain words, by Haiku (ask/gist.py)
            haiku = Haiku(claude.bin, claude.environ, claude.home, lambda: claude.secret("oauth") or "")
            store = self.ask.store
            gists = Gists(
                store.emit, lambda sid: str(store.get(sid).get("kind") or "normal"), haiku.ask, haiku.warm, haiku.idle
            )
            store.taps.append(gists.tap)
        self.routes = AskRoutes(self.ask, self.home)
        self.context.desk.mounts.add(PREFIX, self.routes)

    def song_key(self) -> str:
        """Each song has its own Ask conversation; the desk's own sets (HW002) keep the one from before songs."""
        desk = self.context.desk
        return "" if desk.desk_song else desk.settings.set_name

    def song_now(self) -> str:
        """The song Live has open, as the app sees it now: sent with every turn, so an older chat about another song
        (the songs are changed in the app, zpkt.app.songs) does not tell the agent what is open."""
        from zpkt.app import songs

        desk = self.context.desk
        if not desk.settings.live:
            from zpkt.daw import runs

            names = ", ".join(sorted(runs.projects())) or "none yet"
            return f"[The app, now: it runs without Ableton Live. The `zpkt daw` projects: {names}.]"
        name = desk.settings.set_name
        title = next((s["title"] for s in songs.read_index()["songs"] if s["name"] == name), name)
        state = desk.snapshot()
        tempo = state.get("tempo")
        bpm = f", {float(tempo):g} BPM" if isinstance(tempo, (int, float)) else ""
        return (
            f'[The app, now: the song open in Live is "{title}" (set {name}{bpm}). Earlier turns of this chat may be '
            "about another song; what is open now is this one. Read Live before you change it.]"
        )

    def default_providers(self) -> dict[str, Provider]:
        return {
            "claude": ClaudeProvider(self.secret),
            "gemini": GeminiProvider(self.secret, usage_file=self.data_dir / "usage.jsonl"),
        }

    def stop(self) -> None:
        if self.routes is not None:
            self.context.desk.mounts.remove(PREFIX)
        for p in self.ask.providers.values() if self.ask else ():
            close = getattr(p, "close", None)
            if close is not None:
                close()


def make(context: AppContext) -> AgentsAdapter:
    return AgentsAdapter(context)


ADAPTER = AdapterSpec("agents", make)
