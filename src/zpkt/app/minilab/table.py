"""What every MiniLab control does, in each layer (DESIGN 3b): a table, and the small decisions it needs. Pure.

Only the app reads this table. The rules that the MiniLab link in Live needs too are in zpkt.ableton_live.inlive.minilab.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from zpkt.ableton_live.inlive.minilab import PAGE_PADS, STEP_KNOBS

Row = tuple[str, str, str, Any]  # (control, layer, role, argument)
Table = tuple[Row, ...]

# The controls by the names the controller profile (lib/contracts/minilab3-profile.json) uses: k1-k8 knobs, f1-f4
# faders, a1-a8 and b1-b8 the two pad banks, the data knob (turn, push), the octave buttons, Hold, the mod strip, pitch
# bend, the keys, Shift and the transport buttons.
#
# One row per (control, layer): (control, layer, role, argument). The layers: "base"; "shift" (while Shift is held; a
# control with no row in it does what it does in base); "tempo" (ZpktMiniLabTempo's job: used instead of base when
# the desk is not driving the MiniLab; see tempo_layer_on); "steps" (while the step sequencer has a pattern in hand,
# see minilab.steps_layer: it comes first, so a control it names is the sequencer's whatever else is held). The roles and
# their arguments:
#   knob, fader, toggle_pad, page_pad    what they say: the argument is the slot (or the pad number 1-8)
#   knob_fine                            the knob moves its control in small steps
#   page_step                            +1 or -1: the next or previous page
#   window_step                          +1 or -1: the next or previous loop window (off, build, drop)
#   focus_step, focus_reset, focus_set, focus_select, latch_compare, latch_focus, group_next, scrub, hear_hold
#   action                               a named action (ACTIONS): the argument is its name
#   tempo_fader, tempo_scale             tempo on a fader (whole BPM), or tempo times the argument
#   step_pad                             flips a step of the bar in view: the argument is the step pad, 0-15
#   step_knob                            sets what a new step gets: the argument is velocity, length or swing
#   sound_step, sound_key                the data knob walks the kit's sounds; a key that is a sound chooses it
LAYERS = ("base", "shift", "tempo", "steps")
KEYS = 25  # the keys: a 25-step selector
KEYS_BASE_NOTE = 48  # the lowest key at the controller's default octave (C3), unverified (the profile says so)
SCRUB_BEATS = 4.0  # one detent of the data knob with Shift moves the playhead by a bar
BEND_ENGAGE = 0.30  # pitch bend past this (0..1 of its throw) holds Pin (up) or Ref (down) ...
BEND_RELEASE = 0.15  # ... and back inside this lets go (so a trembling strip does not flicker)
FINE_SCALE = 0.1  # a knob with Shift moves its control a tenth as far as the knob moved
TEMPO_MIN, TEMPO_MAX = 60.0, 200.0  # fader 4 as tempo (ZpktMiniLabTempo's range)

# Both pad banks do the same thing, with and without Shift: the desk uses pages, never the MiniLab's pad banks
# (Anthony, 25 Nov 2026). Switches are flipped on the screen. Pin, drop and mark have no pad: they are on the screen.
PAD_SHIFT_ACTIONS = (
    "transport.toggle",
    "hear.now",
    "hear.pin",
    "hear.ref",
    "history.undo",
    "history.redo",
    "history.checkpoint",
    "monitor.match",
)


def step_pad_slot(slot: str) -> int | None:
    """The step pad (0-15) of a pad by its name in the full map ("a1" is 0, "b8" is 15); None for another control."""
    bank, number = slot[:1], slot[1:]
    if bank not in ("a", "b") or not number.isdigit() or not 1 <= int(number) <= PAGE_PADS:
        return None
    return (0 if bank == "a" else PAGE_PADS) + int(number) - 1


MINILAB_MAP: Table = (
    tuple((f"k{k}", "base", "knob", f"k{k}") for k in range(1, 9))
    + tuple((f"k{k}", "shift", "knob_fine", f"k{k}") for k in range(1, 9))
    + tuple((f"f{k}", "base", "fader", f"f{k}") for k in range(1, 5))
    + tuple((f"a{k}", "base", "page_pad", k) for k in range(1, 9))
    + tuple((f"b{k}", "base", "page_pad", k) for k in range(1, 9))
    + tuple(
        (f"{bank}{k}", "shift", "action", name) for bank in "ab" for k, name in enumerate(PAD_SHIFT_ACTIONS, start=1)
    )
    + (
        ("data_turn", "base", "focus_step", None),
        ("data_turn", "shift", "scrub", SCRUB_BEATS),
        ("data_push", "base", "focus_reset", None),
        ("data_push", "shift", "group_next", None),
        ("octave_down", "base", "page_step", -1),
        ("octave_up", "base", "page_step", 1),
        ("octave_down", "shift", "window_step", -1),
        ("octave_up", "shift", "window_step", 1),
        ("mod", "base", "focus_set", None),
        ("bend", "base", "hear_hold", ("pin", "ref")),  # up holds the first, down the second
        ("hold", "base", "latch_compare", None),
        ("hold", "shift", "latch_focus", None),
        ("keys", "base", "focus_select", KEYS),
        ("play", "base", "action", "transport.toggle"),
        ("stop", "base", "action", "transport.stop"),
        ("loop", "base", "action", "loop.cycle"),
        ("f4", "tempo", "tempo_fader", None),
        ("a7", "tempo", "tempo_scale", 0.5),
        ("a8", "tempo", "tempo_scale", 2.0),
        ("data_turn", "steps", "sound_step", None),
        ("keys", "steps", "sound_key", None),
    )
    + tuple((f"{bank}{k}", "steps", "step_pad", step_pad_slot(f"{bank}{k}")) for bank in "ab" for k in range(1, 9))
    + tuple((slot, "steps", "step_knob", what) for slot, what in STEP_KNOBS.items())
)

# Named actions the map may use, and whether the app can do them yet. "later" ones are not built; the adapter says
# so on the display and does nothing.
ACTIONS = {
    "transport.toggle": "now",
    "transport.stop": "now",
    "loop.cycle": "now",
    "hear.now": "now",
    "hear.pin": "now",
    "hear.ref": "now",
    "history.undo": "now",
    "history.redo": "now",
    "history.checkpoint": "now",
    "monitor.match": "now",
    "pin.set": "now",
    "pin.drop": "later",
    "choice.mark": "later",
}


def map_rows(control: str, layer: str, table: Table = MINILAB_MAP) -> list[Row]:
    """The rows of `table` for a control in a layer, in order."""
    return [row for row in table if row[0] == control and row[1] == layer]


def row_for(control: str, shift: bool, tempo: bool, table: Table = MINILAB_MAP, steps: bool = False) -> Row | None:
    """The row that decides what a control does now: the steps layer first (when on), then the tempo layer (when
    on), then Shift's, then base."""
    layers = (["steps"] if steps else []) + (["tempo"] if tempo else []) + (["shift"] if shift else []) + ["base"]
    for layer in layers:
        rows = map_rows(control, layer, table)
        if rows:
            return rows[0]
    return None


def tempo_layer_on(mode: str, driving: bool) -> bool:
    """Is the tempo layer used? mode "on", "off", or "auto" (when the desk is not driving the MiniLab)."""
    return mode == "on" or (mode == "auto" and not driving)


def tempo_from_fader(value: float) -> int:
    """The tempo (whole BPM) of a fader at 0..127."""
    return round(TEMPO_MIN + (TEMPO_MAX - TEMPO_MIN) * value / 127.0)


def tempo_scaled(bpm: float, factor: float) -> float:
    """The tempo after a pad that doubles or halves it, kept inside what Live takes."""
    return max(20.0, min(999.0, bpm * factor))


def fine_value(n: float, last: int | None, value: int, scale: float = FINE_SCALE) -> float:
    """A control's place (0..1) after a knob moved from `last` to `value` (0..127) with Shift: a fraction of the move.
    The first report of a knob (last None) moves nothing."""
    if last is None:
        return n
    return max(0.0, min(1.0, n + (value - last) / 127.0 * scale))


def focus_order(slots: Iterable[str]) -> list[str]:
    """The slots the data knob walks through: knobs, then faders, then bank-B pads, each in number order."""
    rank = {"k": 0, "f": 1, "b": 2}
    return sorted(slots, key=lambda s: (rank.get(s[:1], 3), int(s[1:]) if s[1:].isdigit() else 0))


def step_focus(order: Sequence[str], focus: str | None, step: int) -> str | None:
    """The slot `step` places on from `focus` in `order` (wrapping); the first (or last) when nothing is focused."""
    if not order:
        return None
    if focus not in order:
        return order[0] if step > 0 else order[-1]
    return order[(order.index(focus) + step) % len(order)]


def focus_groups(order: Iterable[str]) -> list[list[str]]:
    """The data knob's groups: knobs, faders and bank-B pads, each as the slots of `order` it holds."""
    return [[s for s in order if s[:1] == kind] for kind in ("k", "f", "b") if any(s[:1] == kind for s in order)]


def next_group_focus(order: Sequence[str], focus: str | None) -> str | None:
    """The first slot of the group after the focused one's (wrapping); the first group's first with no focus."""
    groups = focus_groups(order)
    if not groups:
        return None
    here = next((i for i, g in enumerate(groups) if focus in g), -1)
    return groups[(here + 1) % len(groups)][0]


def bend_amount(value: float) -> float:
    """Pitch bend (0..16383, 8192 at rest) as -1..1."""
    return max(-1.0, min(1.0, (int(value) - 8192) / 8192.0))


def bend_hold(amount: float, holding: str | None, up: str = "pin", down: str = "ref") -> str | None:
    """What pitch bend holds now: `up`, `down` or None. Past BEND_ENGAGE it holds; once holding, only inside
    BEND_RELEASE of the middle lets go."""
    if amount >= BEND_ENGAGE:
        return up
    if amount <= -BEND_ENGAGE:
        return down
    if holding is not None and abs(amount) > BEND_RELEASE:
        return holding
    return None


def key_position(note: float, base: int = KEYS_BASE_NOTE, count: int = KEYS) -> float:
    """The place (0..1) a key selects: the lowest key is 0, the highest is 1; outside the keys, the nearest end."""
    step = max(0, min(count - 1, int(note) - base))
    return step / (count - 1)


def loop_window(mode: str, step: int, windows: Sequence[str] = ("off", "build", "drop")) -> str:
    """The loop window `step` places on from `mode` (a mode the desk did not set, "on", counts as the first)."""
    here = windows.index(mode) if mode in windows else 0
    return windows[(here + step) % len(windows)]
