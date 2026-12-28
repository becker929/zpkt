"""The MiniLab's rules that the app and the MiniLab link share: pages and pads, fader pickup, compare options, and the steps
layer (the pads as the step sequencer's 16 steps).

The app uses them for the MiniLab over MIDI (zpkt.app.minilab), and the MiniLab link uses them for the MiniLab inside Live
(contrib/mixdesk/pager.py, which loads this file by path). So a pad or a knob does the same thing either way. Everything
here takes plain values and returns plain values.

Stdlib only, Python 3.11: this file also runs inside Live (zpkt.ableton_live.inlive).
"""

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any

Cfg = Mapping[str, Any]  # the desk's pages: {"pages": [{"name", "pad", "compare"}, ...]}
Focus = Mapping[str, Any]  # what the step sequencer has in hand (zpkt.app.steps_commands.focus)
Reading = tuple[Any, float, float, bool]  # a control now: its value, its range's ends, and is it a list or switch

PICKUP = 0.03  # a fader picks up within this distance of the value (0..1)
PAGE_PADS = 8  # the pads; bank A and bank B do the same (Anthony, 25 Nov 2026: pages, never pad banks)


# ---- pages ----------------------------------------------------------------------------------------------------------


def pad_of(cfg: Cfg, i: int) -> int | None:
    """The bank-A pad (1-8) that arms page i: its "pad", or its place among the first eight pages."""
    page = cfg["pages"][i]
    if "pad" in page:
        return int(page["pad"])
    return i + 1 if i < PAGE_PADS else None


def page_for_pad(cfg: Cfg, pad: int, armed: int) -> int | None:
    """The page pad `pad` (1-8) arms: the first page on it, or the next one when a page on it is armed (a layer).
    None when no page is on that pad."""
    on_pad = [i for i in range(len(cfg["pages"])) if pad_of(cfg, i) == pad]
    if not on_pad:
        return None
    if armed in on_pad:
        return on_pad[(on_pad.index(armed) + 1) % len(on_pad)]
    return on_pad[0]


def step_page(armed: int, step: int, pages: int) -> int | None:
    """The page `step` places after the armed one, wrapping; None for no step."""
    return (armed + step) % pages if step else None


def page_for_encoder(value: int, armed: int, pages: int) -> int | None:
    """The page the big encoder's relative value (above 64 right, below left) steps to; None for no step."""
    return step_page(armed, 1 if value > 64 else -1 if value < 64 else 0, pages)


def picks_up(n: float, last: float | None, value: float, tolerance: float = PICKUP) -> bool:
    """Does a fader at n (coming from `last`, None at first) pick up a control at `value`? Close enough, or it
    passed the value since the last report. So arming a page never makes a value jump."""
    return abs(n - value) <= tolerance or (last is not None and (last - value) * (n - value) <= 0)


# ---- compare options: a page's pads that switch between named settings of the same controls -------------------------

COMPARE_STEP = 0.001  # a continuous value holds a state's value within this much of its range; a switch exactly


def compare_state(cfg: Cfg, page: int, pad: int) -> int | None:
    """The compare option (its place in the page's list) on pad `pad` (1-8) of page `page`, or None: that pad then
    arms a page as always. A page's "compare" is {"name", "pads": {"b7": 0, "b8": 1}, "states": [{"name", "writes":
    [[key, raw], ...]}], "targets": {key: its track, device and param}} (zpkt.ableton_live.page_layout.to_surfaces)."""
    if not 0 <= page < len(cfg["pages"]):
        return None
    return ((cfg["pages"][page].get("compare") or {}).get("pads") or {}).get(f"b{pad}")


def holds(value: Any, want: Any, lo: float, hi: float, quantized: bool) -> bool:
    """Does a control at `value` hold a state's `want`? The page model (zpkt.ableton_live.page) uses it too."""
    if value is None or want is None:
        return False
    gap = abs(float(value) - float(want))
    return gap < 0.5 if quantized else gap <= (hi - lo) * COMPARE_STEP


def lit_state(states: Sequence[Mapping[str, Any]], read: Callable[[str], Reading | None]) -> int | None:
    """Which state is on: the first whose every write holds. `read(key)` gives (value, lo, hi, quantized) for a
    key, or None when the set lacks it. None when no state is on: the lit pad is derived, never stored."""
    for i, state in enumerate(states):
        writes = state.get("writes") or []
        if not writes:
            continue
        for key, want in writes:
            got = read(key)
            if got is None or not holds(got[0], want, got[1], got[2], got[3]):
                break
        else:
            return i
    return None


# ---- the steps layer: while the step sequencer has a pattern in hand, the pads are its steps -----------------------

# The app keeps what the sequencer has in hand (the focus: zpkt.app.steps_commands.focus). While there is one and
# nothing is in its way, both pad banks stop arming pages: bank A is steps 1-8 and bank B steps 9-16 of the bar in
# view, a lit pad is a step that is on, knobs 1-3 set what a new step gets, and the data knob walks the kit's
# sounds. The moment the focus clears, every control is the armed page's again (Anthony, 26 Nov 2026).
STEP_PADS = 16
STEP_KNOBS = {"k1": "velocity", "k2": "length", "k3": "swing"}  # the knobs the layer takes; the rest stay the page's
STEP_MIN_LENGTH = 0.25  # steps: the shortest note (zpkt.ableton_live.steps.MIN_LENGTH)
STEP_MAX_SWING = 0.75  # of a step (zpkt.ableton_live.steps.MAX_SWING)
STEP_TURN_MAX = 4  # sounds one report of the data knob steps at most (a fast spin)
# A pad's light, as red, green and blue (0-127 each): what Live's MiniLab_3 script sends a pad (its colors.py).
PAD_LIT = (127, 127, 127)


def steps_layer(focus: Focus | None) -> dict[str, Any] | None:
    """What the controller shows of the sequencer's focus, or None when the layer is off: no focus, or clips in
    the way of it (nothing can be written). {"lit": the 16 pads, "velocity", "length", "swing", "total": the
    pattern's steps, "track"}. Two focuses with the same answer look the same on the controller."""
    if not focus or focus.get("blocked"):
        return None
    steps = list(focus["steps"])
    first = int(focus.get("view", 0)) * int(focus["steps_per_bar"])
    return {
        "lit": [first + k < len(steps) and steps[first + k] > 0 for k in range(STEP_PADS)],
        "velocity": int(focus["velocity"]),
        "length": float(focus["length"]),
        "swing": float(focus["swing"]),
        "total": len(steps),
        "track": str(focus["track"]),
    }


def pad_step(focus: Focus, pad: int) -> int | None:
    """The step of the pattern (from 0) that step pad `pad` (0-15) flips: the bar in view starts at pad 0. None for
    a pad past the pattern's end."""
    step = int(focus.get("view", 0)) * int(focus["steps_per_bar"]) + int(pad)
    return step if 0 <= pad < STEP_PADS and step < len(focus["steps"]) else None


def length_ladder(total: int) -> list[float]:
    """The lengths knob 2 steps through, in steps: 0.25, 0.5, 1, 2, 4 ... and last the pattern's own length."""
    out, n = [], STEP_MIN_LENGTH
    while n < total:
        out.append(n)
        n *= 2
    return [*out, float(total)]


def step_knob_value(what: str, value: float, total: int) -> float | None:
    """What a knob at `value` (0..127) sets: a velocity 1-127, a length of the ladder, or a swing from 0 to 0.75 in
    hundredths. None for a name that is none of the three."""
    n = max(0, min(127, int(value)))
    if what == "velocity":
        return max(1, n)
    if what == "length":
        ladder = length_ladder(total)
        return ladder[min(len(ladder) - 1, n * len(ladder) // 128)]
    if what == "swing":
        return round(STEP_MAX_SWING * n / 127.0, 2)
    return None


def step_knob_place(what: str, value: float, total: int) -> int:
    """Where a knob stands (0..127) for a value, so knob and value agree when the layer starts: a length is at the
    middle of its part of the turn. step_knob_value of the place gives the value back."""
    if what == "length":
        ladder = length_ladder(total)
        nearest = min(range(len(ladder)), key=lambda k: abs(ladder[k] - float(value)))
        return min(127, (nearest * 128 + 64) // len(ladder))
    if what == "swing":
        return max(0, min(127, round(127.0 * float(value) / STEP_MAX_SWING)))
    return max(0, min(127, int(value)))


def relative_step(value: float) -> int:
    """A relative control's turn (64 is still, above is right, below is left) as a whole number of detents."""
    return int(value) - 64


def sound_turn(value: float) -> int:
    """How many sounds one report of the data knob steps (it is relative: 64 is still, above is right)."""
    return max(-STEP_TURN_MAX, min(STEP_TURN_MAX, relative_step(value)))


def step_sound(pitches: Iterable[int], pitch: int, step: int) -> int | None:
    """The sound `step` places on from `pitch` among a kit's sounds, lowest first and wrapping (as the pages do). A
    pitch that is no sound of the kit goes to the nearest one that way first. A track with no kit (no pitches) moves
    by semitones and stops at the ends. None for no step."""
    if not step:
        return None
    order = sorted(set(int(p) for p in pitches))
    if not order:
        return max(0, min(127, int(pitch) + step))
    if pitch in order:
        return order[(order.index(pitch) + step) % len(order)]
    if step > 0:
        start = next((i for i, p in enumerate(order) if p > pitch), 0)
        return order[(start + step - 1) % len(order)]
    start = next((i for i in range(len(order) - 1, -1, -1) if order[i] < pitch), len(order) - 1)
    return order[(start + step + 1) % len(order)]


def is_sound(pitches: Collection[int], pitch: object) -> bool:
    """May a played note choose the sound? One of the kit's sounds; any note on a track with no kit."""
    return isinstance(pitch, int) and 0 <= pitch <= 127 and (not pitches or pitch in pitches)
