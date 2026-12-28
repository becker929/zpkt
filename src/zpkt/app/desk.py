"""The desk: what the app knows about Live's mix and the MiniLab, and the things it does with it.

`Desk` is the app's service for the mix desk. It owns the one mutable state (behind one lock), the page's event
queues, the history, the monitor and the bus. It reaches Live only through the app's connections, handed to every
zpkt.ableton_live call. deskstate.py holds the pure rules that change the state and protocol.py the messages.

Nothing here makes or plays sound: the page shows and arms controls; the mix itself is Live's.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import os
import queue
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zpkt.ableton_live import changes, config, desk_pager, loudness, meter, monitor_tracks, openset
from zpkt.ableton_live import collage as live_collage
from zpkt.ableton_live import state as live_state
from zpkt.ableton_live import steps as live_steps
from zpkt.ableton_live import writes as live_writes
from zpkt.ableton_live.describe import Description
from zpkt.ableton_live.transport import LiveError
from zpkt.app import (
    abilities,
    bounce_commands,
    change,
    clipview,
    collage_commands,
    daw_commands,
    deskstate,
    history,
    jobs,
    lane_commands,
    line_commands,
    loudrec,
    monkey,
    moves_commands,
    organize,
    pages,
    projects,
    propose,
    protocol,
    rounds,
    steps_commands,
    steps_minilab,
    surfaces,
    tidy_commands,
)
from zpkt.app.bus import Bus, Command, Gate, Reply, SetGuard
from zpkt.app.connections import BUSY_WAIT_S, WITHOUT_LIVE, LiveConnections, NoLive, bind_udp, open_connections
from zpkt.app.monitor import Monitor
from zpkt.app.mounts import Mounts
from zpkt.audio import audiolog
from zpkt.audio.levels import rms_to_db

START_CHECKPOINT_H = 12  # a start makes a "start-..." checkpoint unless the desk made one this recently
SUPERVISE_S = 5.0
STALE_RETRY_S = 30.0  # after a MiniLab link reload that did not help, wait this long before trying again
NO_MINILAB = "no MiniLab 3 in Live"
METER_KEY = "Main/zpkt desk meter"  # the history's key for the spectrum's device being on Main (no parameter of Live's)
DEFAULT_BPM = 120.0  # a set whose sources.json names no "bpm" (or ZPKT_DESK_BPM) is taken to play at this tempo


HOSTS_ENV = "ZPKT_APP_HOSTS"


log = logging.getLogger(__name__)


def hosts_from_env() -> tuple[str, ...]:
    """ZPKT_APP_HOSTS: more Host names the web server answers for, comma separated (a proxy's name that is not a
    tailnet's; see zpkt.app.web.host_allowed)."""
    return tuple(name.strip() for name in os.environ.get(HOSTS_ENV, "").split(",") if name.strip())


def mixdesk_dir() -> Path:
    """The folder with the desk's own files (desk.json, sources.json, pager.py and the old page). ZPKT_MIXDESK_DIR or
    the rig's `mixdesk_dir` names it; without either, contrib/mixdesk of a source checkout."""
    env = os.environ.get("ZPKT_MIXDESK_DIR")
    if env:
        return Path(env).expanduser()
    return config.rig().mixdesk_dir or Path(__file__).resolve().parents[3] / "contrib" / "mixdesk"


def read_sources() -> dict[str, Any]:
    """sources.json: the set the desk is for and the A, B and reference renders it plays."""
    sources: dict[str, Any] = json.loads((mixdesk_dir() / "sources.json").read_text())
    return sources


def default_ask_dir() -> Path:
    """Ask's data folder: ZPKT_ASK_DIR, else the rig's `ask_dir`."""
    env = os.environ.get("ZPKT_ASK_DIR")
    return Path(env).expanduser() if env else config.rig().ask_dir


def beats_per_s(sources: dict[str, Any] | None = None) -> float:
    """The set's tempo in beats per second: sources.json "bpm", else ZPKT_DESK_BPM, else DEFAULT_BPM."""
    bpm = (read_sources() if sources is None else sources).get("bpm") or os.environ.get("ZPKT_DESK_BPM") or DEFAULT_BPM
    return float(bpm) / 60.0


def default_align_beat() -> float:
    """Where the references start (the drop), in beats."""
    sources = read_sources()
    return float(sources["ref_align_s"]) * beats_per_s(sources)


def reference_ids() -> tuple[str, ...]:
    return tuple(str(r["id"]) for r in read_sources()["refs"])


def reference_grids() -> dict[str, tuple[float, float]]:
    """{reference: (its tempo in BPM, the whole bars of its own that its clip holds)}, for the references whose entry
    in sources.json says both ("bpm", "bars"). The clip starts on a downbeat. This is what lets the desk loop a
    reference over its own bars and switch to and from it on the beat when its tempo is not the set's."""
    grids = {}
    for r in read_sources()["refs"]:
        if r.get("bpm") and r.get("bars"):
            grids[str(r["id"])] = (float(r["bpm"]), float(r["bars"]))
    return grids


@dataclass(frozen=True)
class Settings:
    """Where the desk reads and writes, and its ports. `from_env` is the running desk's; tests make their own."""

    set_name: str
    viz_dir: Path  # analysis.json and the WAVs analyze.py wrote
    http_port: int
    udp_port: int  # the MiniLab link's datagrams
    meter_port: int  # the Max for Live meter's OSC
    live_port: int | None  # the Remote Script's port; None is the rig's
    history_dir: Path
    checkpoints_dir: Path  # zpkt.ableton_live states, <sets_dir>/state/<set>
    surfaces_dir: Path  # made surfaces, <sets_dir>/surfaces/<set>
    pages_dir: Path | None = None  # Pages (zpkt.ableton_live.page), <sets_dir>/pages/<set>; None is that default
    align_beat: float = field(default_factory=default_align_beat)  # where the references start (the drop)
    desk_file: Path = field(default_factory=lambda: mixdesk_dir() / "desk.json")  # the set's own pages
    pager_file: Path = field(default_factory=lambda: mixdesk_dir() / "pager.py")
    changes_file: Path | None = None  # the set's change stream (zpkt.ableton_live.changes); None writes none
    references: tuple[str, ...] = field(default_factory=reference_ids)
    reference_grids: dict[str, tuple[float, float]] = field(default_factory=reference_grids)  # tempo and bars of each
    ask_dir: Path = field(default_factory=default_ask_dir)  # Ask's sessions and files (ZPKT_ASK_DIR)
    # code you allowed an agent to run for good (zpkt.app.abilities): the rig's abilities_dir
    abilities_dir: Path = field(default_factory=lambda: config.rig().abilities_dir)
    hosts: tuple[str, ...] = ()  # more Host names the web server answers for (ZPKT_APP_HOSTS); see web.host_allowed
    # the secret the app's own pages carry as a cookie, so a write "as you" needs a page this server served (or a
    # Bearer token); None: an Origin of this site is enough (the tests). ZPKT_PAGE_SECRET_FILE moves it.
    page_secret_file: Path | None = None
    bus_log_file: Path | None = None  # every command the bus answered, one JSON line each; None keeps none
    home_set: str | None = None  # the set sources.json was written for (its pages, references); None: set_name
    # the desk's own references (viz_dir, align_beat, references, reference_grids) while on a song of its own
    home_refs: tuple[Path, float, tuple[str, ...], dict[str, tuple[float, float]]] | None = None
    loud_port: int | None = None  # the loudness meters' OSC (zpkt.app.loudrec); None records none
    live: bool = True  # false: this app never reaches Live (`zpkt app --without-live`, the rig's app_live)

    @classmethod
    def from_env(cls) -> Settings:
        http_port = int(os.environ.get("MIXDESK_PORT", "8985"))
        sources = read_sources()
        from zpkt.app import songs

        current = songs.read_index().get("current")  # the song the desk was last on (zpkt.app.songs)
        set_name = current if current and config.rig().set_path(current).exists() else sources["set"]
        home = cls(
            home_set=sources["set"],
            set_name=sources["set"],
            viz_dir=config.rig().scratch_path(sources["dir"]),
            http_port=http_port,
            udp_port=http_port + 1,
            meter_port=meter.METER_PORT,
            loud_port=loudness.LOUD_PORT,
            live_port=None,
            live=config.rig().app_live,
            history_dir=history.history_dir(),
            checkpoints_dir=live_state.folder(sources["set"]),
            surfaces_dir=config.rig().sets_dir / "surfaces" / sources["set"],
            pages_dir=config.rig().sets_dir / "pages" / sources["set"],
            changes_file=changes.path_for(sources["set"]),
            hosts=hosts_from_env(),
            page_secret_file=Path(
                os.environ.get("ZPKT_PAGE_SECRET_FILE", str(Path.home() / ".config" / "zpkt" / "page-secret"))
            ),
            bus_log_file=history.history_dir() / "bus-log.jsonl",
        )
        return home if set_name == home.set_name else home.for_song(set_name)

    def for_song(self, name: str) -> Settings:
        """The same desk, on another set: its History, checkpoints, surfaces, Pages and change stream are that set's.
        So are its references: the desk's own for HW002's sets, `<sets_dir>/refs/<song>` for a song of its own
        (zpkt.app.references)."""
        from zpkt.app import references, songs

        sets = config.rig().sets_dir
        home_set = self.home_set or self.set_name
        home = self.home_refs or (self.viz_dir, self.align_beat, self.references, self.reference_grids)
        if songs.is_desk_song(name, home_set):
            viz, align, refs, grids = home
        else:
            place = references.place_for(name)
            viz, align, refs, grids = place.viz_dir, place.align_beat, place.references, place.grids
        return dataclasses.replace(
            self,
            set_name=name,
            home_set=home_set,
            home_refs=home,
            viz_dir=viz,
            align_beat=align,
            references=refs,
            reference_grids=dict(grids),
            checkpoints_dir=live_state.folder(name),
            surfaces_dir=sets / "surfaces" / name,
            pages_dir=sets / "pages" / name,
            changes_file=changes.path_for(name) if self.changes_file else None,
        )


def meter_message(levels: list[float], hz: list[float]) -> dict[str, Any] | None:
    """The meter's RMS levels as the page's {"t": "meter"} message in dB; None if the band count is wrong."""
    if len(levels) != len(hz):
        return None
    return {"t": "meter", "hz": hz, "db": rms_to_db(levels)}


def _live_dialogs() -> int:
    """How many dialogs Live has open, for the bus's gate (raises when its windows cannot be read)."""
    from zpkt.ableton_live import ui

    return ui.dialogs()


class Desk:
    """The running desk: the state Live reported, the page's event queues, the history. One owner, one lock."""

    def __init__(
        self, settings: Settings, hist: history.History | None = None, connections: LiveConnections | None = None
    ) -> None:
        self.settings = settings
        # the app's own Live, on this Mac, at the rig's port: the gate may look at its windows. A test hands in fake
        # connections, or names the port of a fake Live it serves.
        self.real_live = connections is None and settings.live_port is None and settings.live
        if not settings.live:
            self.conn = LiveConnections(NoLive())
        else:
            self.conn = connections or open_connections(settings.live_port, settings.meter_port)
        self.lock = threading.Lock()
        self.state: deskstate.DeskState = deskstate.initial()
        self.clients: list[queue.Queue[dict[str, Any]]] = []  # the old page's event queues
        self.app_clients: list[queue.Queue[dict[str, Any]]] = []  # the /app/ shell's: they also get "hear" messages
        self._clients_lock = threading.Lock()
        self.labels: dict[str, str] = {}  # shared with the history, which names its moves by them
        self.descriptions: dict[str, Description] = {}  # what Live said of a control's range, by state key
        stream = changes.Stream(settings.changes_file) if settings.changes_file else None
        self.history = hist or history.History(
            settings.set_name, self.labels, settings.history_dir, checkpoints=settings.checkpoints_dir, changes=stream
        )
        self.history.place = self.place_of
        # every measurement of the sound, on disk (zpkt.audio.audiolog): what an agent knows without bouncing
        self.audio_log = audiolog.AudioLog(config.rig().data_dir / audiolog.FILE)
        self.loudness: loudrec.LoudRecorder | None = None  # the loudness meters, recorded into it (start_threads)
        self.history.quiet.add(METER_KEY)
        self.making = threading.Lock()  # one "Make a page" job at a time
        self.metering = threading.Lock()  # one "turn the spectrum on" job at a time
        self._arrangement: dict[str, Any] | None = None  # the song in Live as last read; None: read it again
        self.steps_kits: list[str] | None = None  # the drum kits Live's browser offers, once asked (steps.kits)
        # what the step sequencer is editing now (zpkt.app.steps_commands.focus); None: nothing
        self.steps_focus: dict[str, Any] | None = None
        self.steps_rev = 0  # counts the focus's changes
        self.steps_swing: dict[tuple[str, int, int], float] = {}  # (track, bar, bars) -> the swing it was written with
        self.steps_hand = steps_minilab.Hand(self)  # the MiniLab's pads as that focus's steps
        self.collage_files: set[str] = (
            set()
        )  # the files of the collage's clips, as last read (collage.peaks may draw them)
        self.collage_seen: tuple[float, Any] | None = None  # (when, the lanes as last read): collage_commands.seen
        self._meter_tool: Any = None
        self._ensured = self._started = False  # the supervisor's: monitor tracks made, start checkpoint taken
        self._stale_reload_at = 0.0  # when the supervisor last reloaded a MiniLab link Live raised from
        # when a person last used a page through the tailnet (the phone): a monkey test yields to it (contrib/monkey)
        self.person_at = 0.0
        self.monkey = monkey.Monkey()  # what a monkey test is doing, for the pages' strip (zpkt.app.monkey)
        self._analysis: tuple[tuple[Path, float] | None, dict[str, Any]] = (None, {"sources": {}})
        self.monitor = Monitor(self)
        self.abilities = abilities.Store(settings.abilities_dir)  # code you allowed an agent to run for good
        self.mounts = Mounts()  # the one seam for an adapter's pages: route sets under a path prefix (Ask, the Song)
        self.guard: SetGuard | None = None
        self.bus = self._make_bus()

    def _make_bus(self) -> Bus:
        from zpkt.app import references, songs
        from zpkt.app.commands import register_all

        def open_set() -> str:
            with self.conn.exclusive(wait_s=BUSY_WAIT_S):  # a render holds Live: say busy, do not hang the caller
                return openset.open_set_name(self.conn)

        guard = SetGuard(self.settings.set_name, open_set, refuse_untitled=self.real_live)
        self.guard = guard
        bus = Bus(
            guard=guard,
            lock=lambda: self.conn.exclusive(wait_s=5.0),
            version_before=self.version_before,
            gate=Gate(dialogs=_live_dialogs if self.real_live else None),
            log_file=self.settings.bus_log_file,
            owns=lambda cmd: songs.owns(self.set_name, cmd),
            without_live=None if self.settings.live else WITHOUT_LIVE,
        )
        register_all(bus, self)
        change.register(bus, self)
        propose.register(bus, self)
        steps_commands.register(bus, self)
        collage_commands.register(bus, self)
        moves_commands.register(bus, lambda: moves_commands.file_of(self.settings.set_name))
        projects.register(bus, self)
        bounce_commands.register(bus, self)
        daw_commands.register(bus, self)
        line_commands.register(bus, self)
        clipview.register(bus, clipview.ClipView(self.arrangement, self.conn))
        tidy_commands.register(bus, self)
        lane_commands.register(bus, self)
        rounds.register(bus, self)
        jobs.register(bus, self.conn, self.descriptions.clear)
        songs.register(bus, self)
        references.register(bus, self)
        monkey_say(bus, self)
        return bus

    # ---- reading the state -----------------------------------------------------------------------------------------
    def snapshot(self) -> deskstate.DeskState:
        """A deep copy of the state: the UDP thread keeps changing it after a copy is queued or sent."""
        with self.lock:
            copy: deskstate.DeskState = json.loads(json.dumps(self.state))
        return copy

    def page_state(self) -> dict[str, Any]:
        """The state as the page gets it: a copy, with the loudness match's gains for every reference."""
        state = self.snapshot()
        song = {"name": state.get("set") or self.settings.set_name, **deskstate.song_facts(state)}
        # the references (C) and their level match: the desk's own for HW002, the song's own (zpkt.app.references)
        sources = self.analysis()["sources"]
        gains = {r: g for r, g in deskstate.matched_gains(sources).items() if r in self.settings.references}
        # "open_set" is what Live has in front ("" for a set with no file); "desk_set" the set this desk is for
        return {
            **state,
            "gains": gains,
            "song": song,
            "open_set": state.get("set") or "",
            "person_at": self.person_at,
            "monkey": self.monkey.view(),
            "desk_set": self.settings.set_name,
            "steps": self.steps_now(),
        }

    def steps_now(self) -> dict[str, Any] | None:
        """What the step sequencer is editing (zpkt.app.steps_commands.focus), as a copy; None: nothing."""
        with self.lock:
            focus = self.steps_focus
            return None if focus is None else {**focus, "steps": list(focus["steps"])}

    def monitor_choice(self) -> deskstate.MonitorChoice:
        return self.snapshot()["monitor"]

    def _fit_monitor_ref(self) -> None:
        """C plays one of this song's references: the first, when the one chosen is not among them."""
        refs = self.settings.references
        with self.lock:
            mon = self.state["monitor"]
            if refs and mon["ref"] not in refs:
                self.state = {**self.state, "monitor": {"slot": mon["slot"], "ref": refs[0]}}

    def refresh_references(self) -> None:
        """A reference was added to or taken off a song of its own (zpkt.app.references): read its folder again."""
        if self.desk_song:
            return
        from zpkt.app import references

        place = references.place_for(self.settings.set_name)
        with self.lock:
            self.settings = dataclasses.replace(
                self.settings, viz_dir=place.viz_dir, references=place.references, reference_grids=dict(place.grids)
            )
        self._fit_monitor_ref()
        self.push_full()  # the page's C key follows the references
        self.push_app({"t": "refs"})  # and an open References sheet reads them again

    def ensure_monitor_tracks(self) -> None:
        """Make the monitor tracks this song wants that Live does not have (one call per step, short)."""
        want = self.monitor.wanted_tracks()
        if monitor_tracks.missing(self.conn, want):
            monitor_tracks.ensure(self.conn, want, log=lambda *a: print(*a, flush=True))

    # ---- Live ------------------------------------------------------------------------------------------------------
    def call(self, expr: str) -> Any:
        """An expression on the MiniLab link's desk in Live (None when no MiniLab link runs)."""
        return desk_pager.call(self.conn, expr)

    def raw_pages(self) -> list[dict[str, Any]]:
        """desk.json's pages, then the surfaces made for this set (surfaces.py), oldest first: every page there is,
        archived or not, before the person's order."""
        d = json.loads(self.settings.desk_file.read_text())
        made: list[dict[str, Any]] = surfaces.pages(self.settings.set_name, self.settings.surfaces_dir)
        own = d["pages"] if self.desk_song else []  # desk.json's pages name HW002's tracks: only for its sets
        return [*own, *made]

    @property
    def set_name(self) -> str:
        """The set the desk is on (`use_song` moves it to another)."""
        return self.settings.set_name

    @property
    def home_set(self) -> str:
        """The set sources.json was written for: desk.json's pages and the reference tracks are its."""
        return self.settings.home_set or self.settings.set_name

    @property
    def desk_song(self) -> bool:
        """Whether the desk's own pages and the monitor's reference tracks belong to the song the desk is on."""
        from zpkt.app import songs

        return songs.is_desk_song(self.settings.set_name, self.home_set)

    def use_song(self, name: str) -> None:
        """Move the desk onto another set Live has just opened or saved (zpkt.app.songs): that set's History,
        checkpoints, surfaces and Pages, the wrong-set guard held to it, the MiniLab link and the page loaded again."""
        settings = self.settings.for_song(name)
        stream = changes.Stream(settings.changes_file) if settings.changes_file else None
        hist = history.History(
            name, self.labels, settings.history_dir, checkpoints=settings.checkpoints_dir, changes=stream
        )
        hist.place = self.place_of
        hist.quiet.add(METER_KEY)
        with self.lock:
            self.settings = settings
            self.history = hist
            self._arrangement = None
            self.steps_focus = None
            self.steps_rev += 1
            self.state = deskstate.initial()
            self._ensured = self._started = False
        self.descriptions.clear()
        if self.guard is not None:
            self.guard.page_set = name
            self.guard.believe(name)
            self.guard.forget()
        self._fit_monitor_ref()
        try:
            self.restart_pager()
        except (LiveError, OSError) as exc:
            self.set_state(None, f"Live does not answer ({str(exc)[:80]})")
        self.push_app({"t": "song", "name": name})

    def pages_dir(self) -> Path:
        """Where the set's saved Pages are, and beside them the pages' order and archive (organize.py)."""
        from zpkt.ableton_live import page as live_page

        return self.settings.pages_dir or live_page.folder(self.settings.set_name)

    def cfg(self) -> dict[str, Any]:
        """The desk's pages as the page, the MiniLab link in Live and the MiniLab use them: the raw pages in the person's
        order, without the archived ones (organize.arrange)."""
        d = json.loads(self.settings.desk_file.read_text())
        d["pages"] = organize.arrange(self.raw_pages(), organize.read(self.pages_dir()))
        return d

    def page_names(self) -> list[str]:
        return [pg["name"] for pg in self.cfg()["pages"]]

    def start_pager(self) -> dict[str, Any]:
        snap: dict[str, Any] = desk_pager.start(self.conn, self.settings.pager_file, self.cfg(), self.settings.udp_port)
        self.steps_hand.restarted()  # a MiniLab link loaded afresh shows no steps: it is told the focus again
        return snap

    def arrangement(self, fresh: bool = False) -> dict[str, Any]:
        """The song as it lies in Live's Arrangement: tracks (each with whether it takes MIDI and plays a Drum
        Rack), their clips as regions, the locators (deskstate.arrangement_view). One short read through the MiniLab link
        and one of the MIDI tracks, kept until Live says it changed, the MiniLab link loads again, or `fresh` asks."""
        with self.lock:
            kept = None if fresh else self._arrangement
        if kept is not None:
            return kept
        text = self.call("m.DESK.arrangement()")
        state = self.snapshot()
        per_bar = deskstate.song_facts(state)["beats_per_bar"]
        # which tracks take MIDI, and which of those play a Drum Rack: one more short read (zpkt.ableton_live.steps)
        midi = {t["index"]: t["drum_rack"] for t in live_steps.midi_tracks(self.conn)} if text else {}
        lanes = set(live_collage.lane_indexes(self.conn)) if text else set()  # the tracks the lane editor can edit
        view = deskstate.arrangement_view(
            json.loads(text) if text else {}, state.get("set") or "", per_bar, midi, lanes
        )
        with self.lock:
            self._arrangement = view
        return view

    def forget_arrangement(self) -> None:
        """What was read of the song is stale (the app itself made a track): the next read asks Live."""
        with self.lock:
            self._arrangement = None

    def restart_pager(self) -> None:
        self.descriptions.clear()  # the MiniLab link loads again: the set may hold other devices now
        with self.lock:
            self._arrangement = None
        snap = self.start_pager()
        self.monitor.adopt(snap)
        self.set_state(snap, "attached")

    # ---- changing the state ----------------------------------------------------------------------------------------
    def push(self, msg: dict[str, Any]) -> None:
        """A message to every page connected, old page and shell."""
        with self._clients_lock:
            targets = [*self.clients, *self.app_clients]
        for q in targets:
            with contextlib.suppress(queue.Full):
                q.put_nowait(msg)

    def push_app(self, msg: dict[str, Any]) -> None:
        """A message only the /app/ shell understands."""
        with self._clients_lock:
            targets = list(self.app_clients)
        for q in targets:
            with contextlib.suppress(queue.Full):
                q.put_nowait(msg)

    def subscribe(self, app: bool = False) -> queue.Queue[dict[str, Any]]:
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=2000)
        with self._clients_lock:
            (self.app_clients if app else self.clients).append(q)
        return q

    def unsubscribe(self, q: queue.Queue[dict[str, Any]]) -> None:
        with self._clients_lock:
            for group in (self.clients, self.app_clients):
                if q in group:
                    group.remove(q)

    def push_full(self) -> None:
        self.push({"t": "full", "state": self.page_state()})
        self.push_app(self.monitor.message())

    def set_state(self, snap: dict[str, Any] | None, status: str) -> None:
        """A MiniLab link snapshot (or None) and Live's status: learn its keys, fold it in, send the page all of it."""
        if snap and snap.get("values"):
            self.learn(snap["values"])
        if snap:
            self.learn_extras(snap)
        with self.lock:
            self.state = deskstate.with_snapshot(self.state, snap, status)
        self.push_full()

    def learn(self, values: dict[str, Any]) -> None:
        """The snapshot's keys and labels, and its values as the history's starting point (not moves)."""
        self.history.add_labels(deskstate.labels(self.cfg()["pages"], values))
        self.history.baseline(values)

    def learn_extras(self, snap: dict[str, Any]) -> None:
        """What a snapshot says beside the pages' controls, as the history's starting point too: every track's solo
        and mute, and whether the spectrum's device is on Main."""
        flags = snap.get("flags")
        if isinstance(flags, dict):
            self.history.baseline_flags(flags.get("tracks", []), flags.get("solo", []), flags.get("mute", []))
        if isinstance(snap.get("meter"), bool):
            on = snap["meter"]
            self.history.add_labels({METER_KEY: "Spectrum"})
            self.history.baseline({"meter": {"key": METER_KEY, "s": "on" if on else "off", "r": on}})

    def place_of(self, key: str, raw: Any) -> float | None:
        """A raw value as a place from 0 to 1 on its control; None when the desk has not read the control's range."""
        if isinstance(raw, bool):
            return 1.0 if raw else 0.0
        with self.lock:
            d = self.descriptions.get(key)
        if d is None or raw is None or d["max"] == d["min"]:
            return None
        return max(0.0, min(1.0, (float(raw) - d["min"]) / (d["max"] - d["min"])))

    def ingest(self, msg: protocol.PagerMessage) -> None:
        """One message from the MiniLab link (or the app itself): into the state, out to the page, and into the history if
        it moved a value."""
        if msg["t"] in steps_minilab.KINDS:  # the MiniLab's pads as steps: commands, sent from the hand's own thread
            self.steps_hand.heard(msg)
            return
        if msg["t"] == "v":
            self.monitor.before_move(msg)
        if msg["t"] == "pad":  # a pad of the MiniLab that holds a compare option: the app writes it, as the minilab
            press = Command("page.compare", "minilab", {"page": msg["page"], "slot": msg["slot"]})
            threading.Thread(target=self.bus.submit, args=(press,), daemon=True, name="minilab-pad").start()
        with self.lock:
            before = self.state
            self.state = deskstate.reduce(self.state, msg, time.time())
            after = self.state
        self.push(dict(msg))
        if msg["t"] == "arr":  # a clip or a locator changed in Live: what was read is stale
            with self.lock:
                self._arrangement = None
        if msg["t"] == "flags":  # a track soloed or muted (in Live, or by the app): each flag is a control that moved
            who: protocol.Who = "sys" if msg.get("sys") else protocol.DEFAULT_WHO
            flagged = [
                self.history.seen(key, "on" if on else "off", on, who=who)
                for key, on in deskstate.flag_changes(before, after)
            ]
            if any(flagged) or self.history.take_named():
                self.push(self.history.view())
            self.push_app(self.monitor.message())
        if msg["t"] == "v":
            moved = self.history.seen(msg["key"], msg["s"], msg["r"], who=protocol.who_moved(msg))
            if moved or self.history.take_named():  # named: the echo of a write gave its row the shown text
                self.push(self.history.view())
            if moved:
                self.push_app(self.monitor.message())

    def receive(self, data: bytes) -> None:
        """One datagram from the MiniLab link. A datagram that is not one of the MiniLab link's messages is dropped and said so."""
        try:
            msg = protocol.parse_datagram(data)
        except protocol.BadMessage as exc:
            log.warning(f"app: dropped a datagram from the MiniLab link: {exc}")
            return
        self.ingest(msg)

    def set_tempo(self, bpm: float) -> None:
        """The tempo the app just set in Live: the page's identity line follows without asking Live again."""
        with self.lock:
            self.state = {**self.state, "tempo": float(bpm)}
        self.push_full()

    def set_match(self, match: bool) -> None:
        with self.lock:
            self.state = {**self.state, "match": match}

    # ---- the threads -----------------------------------------------------------------------------------------------
    def serve_udp(self, sock: socket.socket) -> None:
        """The MiniLab link's datagrams. One bad message, or one that fails inside (a full disk), never ends the thread."""
        while True:
            try:
                data, _ = sock.recvfrom(65536)
            except OSError:
                if sock.fileno() == -1:  # closed: the app is stopping
                    return
                log.warning("app: reading the MiniLab link's socket failed; trying again")
                time.sleep(0.1)
                continue
            try:
                self.receive(data)
            except Exception as exc:
                log.warning(f"app: a datagram from the MiniLab link failed ({type(exc).__name__}: {exc}); dropped")

    def serve_meter(self) -> None:
        """The live meter on Main (zpkt.ableton_live.meter), read from the app's socket: bands as dB to the page."""
        hz = [round(f, 2) for f in meter.centers()]
        while True:
            try:
                levels = self.conn.read_meter()
            except OSError:
                if getattr(self.conn.meter, "fileno", lambda: 0)() == -1:
                    return
                time.sleep(0.1)
                continue
            msg = meter_message(levels, hz) if levels else None
            if msg:
                self.push(msg)
                self.monitor.heard(msg)

    def supervise(self) -> None:
        """Keep the MiniLab link in Live and holding the MiniLab; write the settled changes to the stream."""
        while True:
            self.supervise_once()
            with contextlib.suppress(OSError):
                self.history.flush_changes()
            time.sleep(SUPERVISE_S)

    def supervise_once(self, now: Callable[[], float] = time.time) -> None:
        """One supervisor step. When Live answers but raises from the MiniLab link, the MiniLab link is stale: it outlives the set,
        and after another set is opened under it its parameters belong to a set that is gone ("Python argument types
        in None.None(DeviceParameter) did not match C++ signature", 25 Nov 2026). Then it is loaded again, at most
        once every STALE_RETRY_S. When Live cannot be reached at all, the state says so and nothing is reloaded."""
        try:
            if getattr(self, "real_live", False):  # a desk built without __init__ (a test) has no Live to follow
                self.follow_live_set()
            self._ensured = self._ensured or self._ensure_monitor_tracks()
            if (
                not self._started and self.history.cur
            ):  # the MiniLab link reports keys (one from before history has none)
                self.start_checkpoint()
                self._started = True
            self.check_pager()
            self.steps_hand.heal()  # the MiniLab's steps: nothing, unless the MiniLab link could not be told
        except LiveError as exc:
            if exc.result is None or now() - self._stale_reload_at < STALE_RETRY_S:
                self.set_state(None, f"Live does not answer ({str(exc)[:80]})")
                return
            self._stale_reload_at = now()
            self._ensured = False  # another set came in under the MiniLab link: its monitor tracks are checked again
            log.warning(f"app: Live raised from the MiniLab link ({str(exc)[:80]}); loading the MiniLab link again")
            try:
                self.restart_pager()
            except (LiveError, OSError) as again:
                self.set_state(None, f"Live does not answer ({str(again)[:80]})")
        except OSError as exc:
            self.set_state(None, f"Live does not answer ({str(exc)[:80]})")
        except Exception as exc:
            log.warning(f"app: supervising failed ({type(exc).__name__}: {exc})")

    def follow_live_set(self) -> str | None:
        """Move the desk onto the set Live has open when that is another of the app's songs: someone opened it in Live
        itself (the monkey test, 8 December 2026: the timeline showed one song's tracks under another's marks and
        History, and its Songs sheet would not open the song the desk was on). An unsaved set or one the app does not
        know is left alone: the wrong-set guard still refuses moves on it. The name it moved to, or None."""
        from zpkt.app import projects, songs

        if self.bus._holder is not None:  # a command is opening or saving a set: it moves the desk itself
            return None
        live_set = openset.open_set_name(self.conn)
        if not live_set or live_set == self.settings.set_name:
            return None
        if songs.entry(songs.read_index(), live_set) is None and projects.of_set(live_set) is None:
            return None
        log.warning(f"app: Live has {live_set} open, not {self.settings.set_name}; the desk follows it")
        songs.remember(live_set)
        self.use_song(live_set)
        return live_set

    def _ensure_monitor_tracks(self) -> bool:
        if self.snapshot()["live"] == "starting":
            return False
        self.ensure_monitor_tracks()
        return True

    def check_pager(self) -> None:
        """One supervisor step: start the MiniLab link if it is gone, reattach it if it lost the MiniLab."""
        status = self.snapshot()["live"]
        ok = self.call("m.DESK.attached()")
        if ok is None:
            snap = self.start_pager()
            self.monitor.adopt(snap)
            self.set_state(snap, "attached" if snap.get("attached") else NO_MINILAB)
        elif ok is False:
            attached = self.call("m.DESK.attach()")
            if attached or status != NO_MINILAB:
                self.set_state(self.call("m.DESK.snapshot()"), "attached" if attached else NO_MINILAB)
        elif status != "attached":
            self.set_state(self.call("m.DESK.snapshot()"), "attached")

    # ---- the analysis ----------------------------------------------------------------------------------------------
    def analysis(self) -> dict[str, Any]:
        """analyze.py's analysis.json (read again when it changes), or no sources before it has run."""
        f = self.settings.viz_dir / "analysis.json"
        try:
            mtime = f.stat().st_mtime
        except FileNotFoundError:
            return {"sources": {}}
        with self.lock:
            if self._analysis[0] != (f, mtime):  # the file and its time: another song's has another path
                try:
                    data = json.loads(f.read_text())
                except ValueError:
                    return {"sources": {}}
                if not isinstance(data, dict) or not isinstance(data.get("sources"), dict):
                    return {"sources": {}}
                data = {**data, "sources": deskstate.whole_sources(data["sources"])}
                self._analysis = ((f, mtime), data)
            analysis: dict[str, Any] = self._analysis[1]
            return analysis

    # ---- surfaces --------------------------------------------------------------------------------------------------
    def adopt_surface(self, path: Path, surface: dict[str, Any]) -> int:
        """A surface just saved: reload the MiniLab link with it, arm its page, tell the page. Returns the page's index.
        What the MiniLab link could not use of its macros is added to the surface's notes."""
        return self.adopt_surfaces([(path, surface)])[0]

    def adopt_surfaces(self, made: list[tuple[Path, dict[str, Any]]], arm: bool = True) -> list[int]:
        """Several surfaces just saved (a Page with more than one MiniLab page): one MiniLab link reload, the first armed.
        With `arm` false the desk stays on the page it was on (a page written over in place, by an agent: what the
        MiniLab's controls work does not change under the hand unless it is that page). Returns their pages'
        indexes."""
        before = None if arm else self.armed_page_name()
        self.restart_pager()
        pages = self.cfg()["pages"]
        found = [next(i for i, pg in enumerate(pages) if pg.get("surface") == path.name) for path, _ in made]
        shown = found[0]
        if not arm:
            stay = next((i for i, pg in enumerate(pages) if (pg.get("surface") or pg["name"]) == before), None)
            shown = min(self.snapshot()["page"], len(pages) - 1) if stay is None else stay
        self.call(f"m.DESK.arm({shown})")
        for idx, (_, surface) in zip(found, made, strict=True):
            for x in self.call(f"m.DESK.macro_skipped({idx})") or []:
                surface["notes"].append(f"{x} could not be used in Live; that part of the macro does nothing.")
        self.push({"t": "desk", "open": shown})
        return found

    def current_unit_id(self) -> str | None:
        """The unit id of the page currently armed on the desk (before a write to _organize.json)."""
        pages = self.cfg()["pages"]
        idx = self.snapshot()["page"]
        return organize.unit_id(pages[idx]) if 0 <= idx < len(pages) else None

    def apply_organize(self, before_unit: str | None = None) -> int:
        """Reload the MiniLab link after _organize.json changed, staying on `before_unit` if it is still on the desk."""
        self.restart_pager()
        pages = self.cfg()["pages"]
        shown = next((i for i, pg in enumerate(pages) if before_unit and organize.unit_id(pg) == before_unit), None)
        if shown is None:
            shown = max(0, min(self.snapshot()["page"], len(pages) - 1))
        self.call(f"m.DESK.arm({shown})")
        self.push({"t": "desk", "open": shown})
        return shown

    def armed_page_name(self) -> str | None:
        """What names the armed page across a reload: its surface file, or its name for one of desk.json's. The
        surfaces on disk may have changed already, so the MiniLab link's own list is asked."""
        with contextlib.suppress(LiveError, OSError, TypeError, ValueError):
            named = self.call(
                "(m.DESK.cfg['pages'][m.DESK.page].get('surface') or m.DESK.cfg['pages'][m.DESK.page]['name'])"
            )
            return str(named) if named else None
        return None

    def inventory(self) -> surfaces.Inventory:
        return surfaces.parse_inventory(self.call("m.DESK.inventory()") or "")

    def make_surface(self, text: str, ask: Callable[[str], str] | None = None) -> None:
        """The Make a page job (its own thread): what the set holds -> Claude -> checked -> saved -> on the
        MiniLab. `ask` stands in for Claude in tests."""

        def say(status: str, msg: str) -> None:
            self.push({"t": "surface", "status": status, "msg": msg})

        if not self.making.acquire(blocking=False):
            return say("error", "A page is already being made.")
        try:
            say("working", "Reading the set…")
            inv = self.inventory()
            if not inv:
                return say("error", "Live did not answer with the set's controls.")
            say("working", f"Asking Claude ({len(inv)} parameters in the set)…")
            answer = surfaces.extract_json((ask or surfaces.ask_claude)(pages.prompt_for(text, inv, self.page_names())))
            if "groups" in answer:  # a Page: the same door as `zpkt page make`
                code, reply = self.bus.submit(Command("page.make", "you", {"spec": answer, "prompt": text}))
                if code != 200:
                    return say("error", str(reply.get("error", "The page was not made.")))
                notes = " ".join(reply["notes"])
                done = f"Made “{reply['title']}” ({len(reply['pages'])} MiniLab page(s)), saved as {reply['file']}."
                return say("done", done + (f" {notes}" if notes else ""))
            surface = surfaces.validate(answer, inv, self.page_names())  # the old slot form is still taken
            path = surfaces.save(surface, self.settings.set_name, text, self.settings.surfaces_dir)
            say("working", "Putting it on the MiniLab…")
            self.adopt_surface(path, surface)
            notes = " ".join(surface["notes"])
            done = f"Made “{surface['name']}” ({len(surface['controls'])} controls), saved as {path.name}."
            say("done", done + (f" {notes}" if notes else ""))
        except surfaces.SurfaceError as exc:
            say("error", str(exc))
        except (LiveError, OSError) as exc:
            say("error", f"Live does not answer ({str(exc)[:120]})")
        finally:
            self.making.release()

    # ---- history ---------------------------------------------------------------------------------------------------
    def write(self, pairs: list[list[Any]]) -> list[str]:
        """[[key, raw], ...] into Live through the MiniLab link (one call); returns the keys it could not find. The
        spectrum's device is the one "control" that is no parameter: its value is whether it is on Main."""
        for _key, raw, *_ in (p for p in pairs if p[0] == METER_KEY):
            self.meter_set(bool(raw))
        rest = [p[:2] for p in pairs if p[0] != METER_KEY]
        missing: list[str] = self.call(f"m.DESK.set_raw({rest!r})") if rest else []
        return missing

    def write_anywhere(self, pairs: list[list[Any]]) -> list[str]:
        """`write`, and a key the MiniLab link does not know (it knows the controls on the desk's pages) is then written
        by its name in the set (zpkt.ableton_live.writes.set_keys): a batch and its undo reach values no page holds.
        Returns the keys the set does not have."""
        missing = self.write(pairs)
        if missing:
            missing = live_writes.set_keys(self.conn, [p[:2] for p in pairs if p[0] in missing])
        return missing

    # ---- the spectrum's device on Main -----------------------------------------------------------------------------
    def meter_tool(self) -> Any:
        """The desk's own meter tool (`meter.py` in the mixdesk folder: present, install, remove), loaded by path."""
        if self._meter_tool is None:
            import importlib.util

            path = mixdesk_dir() / "meter.py"
            spec = importlib.util.spec_from_file_location("zpkt_mixdesk_meter", path)
            if spec is None or spec.loader is None or not path.exists():
                raise OSError(f"there is no meter tool at {path}")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self._meter_tool = module
        return self._meter_tool

    def meter_set(self, on: bool) -> None:
        """Put the spectrum's device on Main, or take it off (undo and redo of turning it on)."""
        tool = self.meter_tool()
        if on:
            tool.install(self.conn, log=lambda *a: None)
        else:
            tool.remove(self.conn)
        self._meter_is(on)

    def _meter_is(self, on: bool) -> None:
        with self.lock:
            self.state = {**self.state, "meter": on}
        self.push_full()

    def meter_job(self, who: protocol.Who | str, group: str | None = None) -> None:
        """Turn the spectrum on (its own thread: Live's browser takes seconds to list a new device): the device goes
        last on Main, as one history entry, so undo takes it off again. The page is told how it goes."""

        def say(status: str, msg: str = "") -> None:
            self.push_app({"t": "meterjob", "status": status, "msg": msg})

        if not self.metering.acquire(blocking=False):
            return
        try:
            say("working")
            self.meter_tool().install(self.conn, log=lambda *a: None)
            self.history.record([[METER_KEY, True, "on"]], who, group)
            self._meter_is(True)
            self.push(self.history.view())
            say("done")
        except Exception as exc:  # the tool's own stop, Live, a missing template: all are "it did not turn on"
            log.warning(f"app: turning the spectrum on failed ({type(exc).__name__}: {str(exc)[:120]})")
            say("error", str(exc)[:200])
        finally:
            self.metering.release()

    def make_checkpoint(self, name: str, who: protocol.Who | str = protocol.DEFAULT_WHO) -> dict[str, Any]:
        """Checkpoint `name`: the whole mix as Live has it now. `who` made it: "sys" when the desk did on its own."""
        history.check_name(name)
        with self.conn.exclusive():  # one hold of Live for the whole read
            full = live_state.take(self.conn)
        saved = self.monitor.main_saved if self.monitor_choice()["slot"] != "W" else None
        entry = self.history.checkpoint(name, full, saved, who)  # type: ignore[arg-type]
        self.push_app(self.monitor.message())  # "changed" counts from this checkpoint now
        return entry

    def version_before(self, group: str) -> None:
        """The automatic version saved before an agent's first change of a group: one name per group."""
        slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in group)[:40].strip("-") or "group"
        self.make_checkpoint(f"before-{slug}-{time.strftime('%H%M%S')}", who="sys")
        self.push(self.history.view())

    def start_checkpoint(self) -> None:
        now = time.time()
        recent = [
            e for e in self.history.entries if e["k"] == "checkpoint" and now - e["at"] < START_CHECKPOINT_H * 3600
        ]
        if not recent:
            self.make_checkpoint(time.strftime("start-%Y%m%d-%H%M"), who="sys")
            self.push(self.history.view())


def start_threads(desk: Desk, supervise: bool = True) -> None:
    """The desk's threads: the MiniLab link's datagrams, the meter and (unless told not to) the supervisor. All of them
    are about Live, so an app that runs without it has none."""
    if not desk.settings.live:
        desk.set_state(None, WITHOUT_LIVE)
        return
    sock = bind_udp(desk.settings.udp_port)
    threading.Thread(target=desk.serve_udp, args=(sock,), daemon=True, name="pager-udp").start()
    if desk.conn.meter is not None:
        threading.Thread(target=desk.serve_meter, daemon=True, name="meter").start()
    if desk.settings.loud_port is not None:
        desk.loudness = loudrec.start(desk, desk.settings.loud_port)
    if supervise:
        threading.Thread(target=desk.supervise, daemon=True, name="supervisor").start()


def monkey_say(bus: Bus, desk: Desk) -> None:
    """`monkey.say` {"state", "what", "run", "page_port"}: a monkey test says how it is going (zpkt.app.monkey).
    For the API's own callers only (cli): a page or an agent cannot say a monkey runs."""
    from zpkt.app import effects
    from zpkt.app.bus import BadRequest

    def run(cmd: Command) -> Reply:
        a = cmd.args
        try:
            port = a.get("page_port")
            seen = desk.monkey.say(
                str(a.get("state", "")), str(a.get("what", ""))[:200], str(a.get("run", "")),
                int(port) if port is not None else None,
            )  # fmt: skip
        except (TypeError, ValueError) as exc:
            raise BadRequest(str(exc)) from None
        return 200, {"ok": True, "monkey": seen}

    effects.register(bus, "monkey.say", run, callers=("cli",))
