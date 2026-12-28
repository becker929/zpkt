"""The MiniLab link's own decisions, apart from Live: which control of Live's factory MiniLab script does what (a table),
loops and seeks, and a control's report. The rules that the app needs too (pages, pickup, compare options, the steps
layer) are in zpkt.ableton_live.inlive.minilab, which pager.py loads beside this file.

pager.py runs inside Live and loads this file by path; it imports nothing, so tests import it as it is
(tests/test_pagercore.py). Everything here takes plain values and returns plain values; the LOM stays in pager.py.
Live's Python is 3.11: keep this file free of newer syntax.
"""

# The desk's set's timeline, the default of every function that needs one; another set passes its own end and loops.
END_BEAT = 160.0  # the arrangement is 40 bars at 160 BPM
DROP_BEAT = 64.0  # the build is bars 1-16, the drop starts at bar 17
# mode -> (start, length) in beats: the whole song, its beginning (the build) and its peak (the drop)
LOOPS = {"whole": (0.0, END_BEAT), "build": (0.0, DROP_BEAT), "drop": (DROP_BEAT, END_BEAT - DROP_BEAT)}
SLOTS_V = 2  # slots A, B, W, C (v1 had B = the live mix); a reload maps a v1 "B" to "W"
PAGE_PADS = 8  # the pads of a bank, as minilab.PAGE_PADS (this file imports nothing; a test holds the two together)


# ---- the hardware: which MiniLab 3 control does what ---------------------------------------------------------------

# The faders as Live's factory MiniLab_3 script names them: CC 14, 15, 30, 31, left to right.
FADER_ELEMENTS = ("volume_fader", "send_a_fader", "send_b_fader", "pan_fader")

# One row per control the desk holds: (the factory script's element, the index in it or None for the element itself,
# its role, and what the role acts on). Roles: "knob" and "fader" drive the armed page's control on that slot (a
# fader picks up first), "toggle_pad" flips it, "page_pad" arms the page on that pad number (1-8), or, when the armed
# page has a compare option on that pad (minilab.compare_state), asks the app to switch to it; "page_encoder" steps through
# the pages. pager.py grabs the controls in this order. Another controller, or a layer, is another table.
HARDWARE = (
    tuple(("encoders_raw", k, "knob", f"k{k + 1}") for k in range(8))
    + tuple((name, None, "fader", f"f{k + 1}") for k, name in enumerate(FADER_ELEMENTS))
    + tuple(("pad_bank_a_raw", k, "page_pad", k + 1) for k in range(PAGE_PADS))
    + tuple(("pad_bank_b_raw", k, "page_pad", k + 1) for k in range(PAGE_PADS))
    + (("display_encoder", None, "page_encoder", None),)
)
ROLES = ("knob", "fader", "toggle_pad", "page_pad", "page_encoder")


def hardware_rows(role, table=HARDWARE):
    """The rows of `table` with that role, in order."""
    return [row for row in table if row[2] == role]


# ---- the steps layer on the factory script's pads ------------------------------------------------------------------

STEP_BANKS = {"pad_bank_a_raw": 0, "pad_bank_b_raw": PAGE_PADS}  # the factory script's bank -> its first step pad
STEP_KNOB_HOLD_S = 0.5  # after a hand turned a knob, the app's word about that value does not move the knob's ring
PAD_DARK = (0, 0, 0)  # the light of a step that is off; one that is on has minilab.PAD_LIT


def step_pad(element, index):
    """The step pad (0-15) a pad of the factory script is: bank A is 0-7, bank B is 8-15. None for another control."""
    first = STEP_BANKS.get(element)
    return None if first is None or index is None or not 0 <= index < PAGE_PADS else first + index


# ---- transport -----------------------------------------------------------------------------------------------------


def loop_mode(loop_on, start, length, loops=LOOPS):
    """The loop as the desk names it: off, build, drop, or "on" for a loop the desk did not set."""
    if not loop_on:
        return "off"
    for mode, (a, n) in loops.items():
        if abs(start - a) < 0.5 and abs(length - n) < 0.5:
            return mode
    return "on"


def loop_jump(position, start, length):
    """Where the playhead goes when a loop is set: the loop's start if it is outside the loop, else None (it stays,
    so a loop set while Live plays inside it does not interrupt)."""
    return None if start <= position < start + length else float(start)


def stop_position(loop_on, loop_start):
    """Where Stop leaves the playhead: the start of what is played (the loop's start, or the song's)."""
    return float(loop_start) if loop_on else 0.0


def song_end(last_event, looping, loop_start, loop_length, least=END_BEAT):
    """Where the song ends for the transport: its last clip's end, or the loop's end when a loop past it is on (a
    piece being made far behind the song), and never before `least`."""
    end = max(float(least), float(last_event or 0.0))
    return max(end, float(loop_start) + float(loop_length)) if looping else end


def seek_position(beat, end=END_BEAT):
    """Where a seek lands: inside the arrangement."""
    return max(0.0, min(end - 0.01, float(beat)))


def play_from(position, end=END_BEAT):
    """Where play starts: where the playhead is, or the top once it has run past the end."""
    return 0.0 if position >= end else position


def ran_past_end(playing, looping, beat, end=END_BEAT):
    return bool(playing) and not looping and beat >= end


def carried_slot(carry):
    """The monitor slot a reloaded MiniLab link keeps (a v1 MiniLab link's "B" was the live mix, now "W")."""
    slot = carry.get("slot", "W")
    return "W" if slot == "B" and carry.get("v") != SLOTS_V else slot


# ---- controls ------------------------------------------------------------------------------------------------------


def norm(value, lo, hi):
    """A value's place in its range, 0..1."""
    return 0.0 if hi == lo else (value - lo) / (hi - lo)


def value_at(n, lo, hi, quantized):
    """The value at place n (0..1, clamped) of a range; whole for a list or switch."""
    n = max(0.0, min(1.0, float(n)))
    v = lo + (hi - lo) * n
    return float(round(v)) if quantized else v


def toggled(value, lo, hi, quantized):
    """A pad press: a list of more than two steps through it, anything else flips between its ends."""
    if quantized and hi - lo > 1:
        return lo if value >= hi else value + 1
    return lo if value > lo else hi


def macro_position(value, a, b):
    """A macro's place (0..1) from its first parameter's value, between that parameter's "from" a and "to" b."""
    return max(0.0, min(1.0, (value - a) / (b - a))) if b != a else 0.0


def macro_value(n, a, b, lo, hi, quantized):
    """A macro part's value at place n: from a to b, whole for a list, inside the parameter's range."""
    v = a + (b - a) * n
    return max(lo, min(hi, round(v) if quantized else v))


def value_report(control):
    """A control's entry in a snapshot: n, s, q, err, r, key. `control` has norm(), text(), quantized(), raw(),
    key and error, as pager.py's targets do."""
    ok = not control.error
    return {
        "n": control.norm() if ok else None,
        "s": control.text() if ok else "",
        "q": control.quantized() if ok else False,
        "err": control.error,
        "r": control.raw() if ok else None,
        "key": control.key,
    }


def value_message(page, slot, control, sys_move):
    """The {"t": "v"} datagram for a control that moved; sys_move: the desk itself moved it (a monitor switch)."""
    return {
        "t": "v",
        "page": page,
        "slot": slot,
        "n": control.norm(),
        "s": control.text(),
        "r": control.raw(),
        "key": control.key,
        "sys": bool(sys_move),
    }


def inventory_line(track, device, param, now, lowest, highest, quantized):
    """One line of the set's inventory (surfaces.parse_inventory reads it): tab-separated, Q for a switch or list."""
    return "\t".join([track, device, param, now, lowest, highest, "Q" if quantized else ""])
