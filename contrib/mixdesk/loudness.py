"""Loudness meters in Live: a small Max for Live audio effect, last on every track, return and Main, that tells the
app how loud each is while Live plays, so the audio log knows every track's loudness bar by bar without a bounce.

    .venv/bin/python contrib/mixdesk/loudness.py make       # write the device into Live's User Library
    .venv/bin/python contrib/mixdesk/loudness.py install    # ... and put it last on every track, return and Main
    .venv/bin/python contrib/mixdesk/loudness.py remove     # take every one off
    .venv/bin/python contrib/mixdesk/loudness.py listen     # print what they send (a check)

The device ("zpkt loudness") passes the audio through untouched. Beside it, each channel goes through BS.1770's two
K-weighting biquads (coefficients for Live's sample rate, from zpkt.audio.meters.loudness) and a 100 ms RMS
(average~); ten times a second it sends one OSC message to 127.0.0.1:LOUD_PORT, "/loud" with its slot (an int
parameter the installer sets: which track it is on), the song time in beats, whether Live plays, the two
K-weighted RMS values and the peak since the last message. The app (zpkt.app.loudrec) turns them into the bar by
bar loudness of zpkt.audio.audiolog. Measuring only: no sound is made or changed (contrib/docs/sound.md).

It is written from Live's own "Max Audio Effect" template (the .amxd header and its plugin~ -> plugout~ pair), as
meter.py is, with the meter's objects added. Install it on a set the way meter.py does: through Live's browser.
"""

from __future__ import annotations

import socket
import sys
import time
from pathlib import Path
from typing import Any

from meter import TEMPLATE, USER_LIB, _read, _write
from zpkt.ableton_live.inlive.tracks import MONITOR_PREFIX
from zpkt.ableton_live.loudness import LOUD_PORT, NAME, SLOT, parse
from zpkt.audio.meters.loudness import k_weighting

RATES = (44100, 48000, 88200, 96000)
INTERVAL_MS = 100
RMS_SAMPLES = 4800  # average~'s window: 100 ms at 48 kHz (about 109 ms at 44.1 kHz)


def coefficients(sr: int) -> list[str]:
    """The two K-weighting stages as biquad~'s five numbers each: a0 a1 a2 (feedforward) b1 b2 (feedback)."""
    out = []
    for b, a in k_weighting(sr):
        out.append(" ".join(f"{v:.12g}" for v in [*b, a[1], a[2]]))
    return out


def build() -> dict[str, Any]:
    patch = _read(TEMPLATE)
    p = patch["patcher"]
    boxes, lines = p["boxes"], p["lines"]
    ids = {b["box"].get("text"): b["box"]["id"] for b in boxes if b["box"].get("maxclass") == "newobj"}
    pin = ids["plugin~"]
    n = [0]

    def add(box: dict[str, Any]) -> str:
        n[0] += 1
        oid = f"loud-{n[0]}"
        box["id"] = oid
        boxes.append({"box": box})
        return oid

    def obj(text: str, ins: int, outs: list[str], x: float, y: float, w: float = 90.0) -> str:
        return add(
            {
                "maxclass": "newobj",
                "text": text,
                "numinlets": ins,
                "numoutlets": len(outs),
                "outlettype": outs,
                "patching_rect": [x, y, w, 22.0],
            }
        )

    def msg(text: str, x: float, y: float, w: float = 120.0) -> str:
        return add(
            {
                "maxclass": "message",
                "text": text,
                "numinlets": 2,
                "numoutlets": 1,
                "outlettype": [""],
                "patching_rect": [x, y, w, 22.0],
            }
        )

    def wire(a: str, ao: int, b: str, bi: int) -> None:
        lines.append({"patchline": {"source": [a, ao], "destination": [b, bi]}})

    x0, y0 = 420.0, 40.0
    shelf48, hp48 = coefficients(48000)
    # the K-weighted RMS of each channel, and the peak of both
    snaps = []
    shelves, highpasses = [], []
    for ch in (0, 1):
        x = x0 + ch * 130
        shelf = obj(f"biquad~ {shelf48}", 6, ["signal"], x, y0, 120)
        hp = obj(f"biquad~ {hp48}", 6, ["signal"], x, y0 + 30, 120)
        avg = obj(f"average~ {RMS_SAMPLES} rms", 1, ["signal"], x, y0 + 60, 120)
        snap = obj("snapshot~", 2, ["float"], x, y0 + 90, 70)
        wire(pin, ch, shelf, 0)
        wire(shelf, 0, hp, 0)
        wire(hp, 0, avg, 0)
        wire(avg, 0, snap, 0)
        snaps.append(snap)
        shelves.append(shelf)
        highpasses.append(hp)
    abs_l = obj("abs~", 1, ["signal"], x0 + 270, y0)
    abs_r = obj("abs~", 1, ["signal"], x0 + 330, y0)
    louder = obj("maximum~", 2, ["signal"], x0 + 270, y0 + 30)
    peak = obj("peakamp~", 2, ["float"], x0 + 270, y0 + 60)
    wire(pin, 0, abs_l, 0)
    wire(pin, 1, abs_r, 0)
    wire(abs_l, 0, louder, 0)
    wire(abs_r, 0, louder, 1)
    wire(louder, 0, peak, 0)

    # the coefficients for Live's sample rate, when DSP starts
    dsp = obj("dspstate~", 1, ["int", "float", "int", "int"], x0, y0 + 150)
    as_int = obj("i", 2, ["int"], x0, y0 + 180, 40)
    pick = obj("sel " + " ".join(str(r) for r in RATES), len(RATES) + 1, ["bang"] * (len(RATES) + 1), x0, y0 + 210)
    wire(dsp, 1, as_int, 0)
    wire(as_int, 0, pick, 0)
    for k, sr in enumerate(RATES):
        shelf_c, hp_c = coefficients(sr)
        m_shelf = msg(shelf_c, x0 + k * 140, y0 + 240, 130)
        m_hp = msg(hp_c, x0 + k * 140, y0 + 270, 130)
        wire(pick, k, m_shelf, 0)
        wire(pick, k, m_hp, 0)
        for s in shelves:
            wire(m_shelf, 0, s, 0)
        for h in highpasses:
            wire(m_hp, 0, h, 0)

    # the song's time and whether it plays, from the Live API
    ready = obj("live.thisdevice", 1, ["bang", "int", "int"], x0 + 600, y0)
    start = obj("t b b b b", 1, ["bang", "bang", "bang", "bang"], x0 + 600, y0 + 30, 120)
    path = msg("path live_set", x0 + 600, y0 + 60, 90)
    lpath = obj("live.path", 1, ["", "", ""], x0 + 600, y0 + 90)
    p_time = msg("property current_song_time", x0 + 720, y0 + 60, 160)
    p_play = msg("property is_playing", x0 + 900, y0 + 60, 120)
    o_time = obj("live.observer", 2, ["", ""], x0 + 720, y0 + 120)
    o_play = obj("live.observer", 2, ["", ""], x0 + 900, y0 + 120)
    now = obj("f", 2, ["float"], x0 + 720, y0 + 150, 40)
    plays = obj("i", 2, ["int"], x0 + 900, y0 + 150, 40)
    metro = obj(f"metro {INTERVAL_MS}", 2, ["bang"], x0 + 600, y0 + 180)
    wire(ready, 0, start, 0)
    wire(start, 3, dsp, 0)  # t fires right to left: the sample rate first
    wire(start, 2, p_time, 0)
    wire(start, 2, p_play, 0)
    wire(start, 1, path, 0)
    wire(start, 0, metro, 0)
    wire(path, 0, lpath, 0)
    wire(p_time, 0, o_time, 0)
    wire(p_play, 0, o_play, 0)
    wire(lpath, 0, o_time, 1)
    wire(lpath, 0, o_play, 1)
    wire(o_time, 0, now, 1)
    wire(o_play, 0, plays, 1)

    # the slot: which track the device is on, set by the installer through the Live API
    slot = add(
        {
            "maxclass": "live.numbox",
            "numinlets": 1,
            "numoutlets": 2,
            "outlettype": ["", "float"],
            "parameter_enable": 1,
            "patching_rect": [x0 + 1040, y0 + 120, 44.0, 15.0],
            "presentation": 1,
            "presentation_rect": [8.0, 8.0, 44.0, 15.0],
            "saved_attribute_attributes": {
                "valueof": {
                    "parameter_longname": SLOT,
                    "parameter_shortname": SLOT,
                    "parameter_type": 1,
                    "parameter_mmax": 255.0,
                    "parameter_initial_enable": 1,
                    "parameter_initial": [0],
                    "parameter_unitstyle": 0,
                }
            },
            "varname": SLOT,
        }
    )
    which = obj("i", 2, ["int"], x0 + 1040, y0 + 150, 40)
    wire(slot, 0, which, 1)
    p["parameters"] = {slot: [SLOT, SLOT, 0], "inherited_shortname": 1}

    # ten times a second: one message
    fire = obj("t b b b b b b", 1, ["bang"] * 6, x0 + 600, y0 + 210, 160)
    pack = obj("pack 0 0. 0 0. 0. 0.", 6, [""], x0 + 600, y0 + 270, 160)
    addr = obj("prepend /loud", 1, [""], x0 + 600, y0 + 300)
    send = obj(f"udpsend 127.0.0.1 {LOUD_PORT}", 1, [], x0 + 600, y0 + 330, 160)
    wire(metro, 0, fire, 0)
    wire(fire, 5, snaps[0], 0)  # right to left: the numbers into the cold inlets, the slot (hot) last
    wire(fire, 4, snaps[1], 0)
    wire(fire, 3, peak, 0)
    wire(fire, 2, now, 0)
    wire(fire, 1, plays, 0)
    wire(fire, 0, which, 0)
    wire(snaps[0], 0, pack, 3)
    wire(snaps[1], 0, pack, 4)
    wire(peak, 0, pack, 5)
    wire(now, 0, pack, 1)
    wire(plays, 0, pack, 2)
    wire(which, 0, pack, 0)
    wire(pack, 0, addr, 0)
    wire(addr, 0, send, 0)
    p["openinpresentation"] = 1
    p["devicewidth"] = 60.0
    p["description"] = (
        "zpkt: measures the track's loudness (BS.1770 K-weighted, 100 ms) for the app's audio log. Audio passes through."
    )
    return patch


def make() -> Path:
    USER_LIB.mkdir(parents=True, exist_ok=True)
    out = USER_LIB / f"{NAME}.amxd"
    _write(build(), out)
    return out


class LoudnessError(RuntimeError):
    """The devices could not be put on the set; the message says what stopped it."""


_WHERE = f"""
MON = {MONITOR_PREFIX!r}
def _all():
    out = [t for t in song.tracks if not str(t.name).startswith(MON)]
    return out + list(song.return_tracks) + [song.master_track]
"""


def install(live: Any = None, log: Any = print) -> int:
    """Put the device last on every track, return and Main that has none (through Live's browser), then number
    them all: slot 0 is Main, 1 on the tracks and returns in order. Returns how many it added."""
    if live is None:
        from zpkt.ableton_live.transport import LiveClient

        live = LiveClient.via_app("cli")
    if not TEMPLATE.exists():
        raise LoudnessError(f"Live's Max Audio Effect template is not at {TEMPLATE}")
    log("wrote", make())
    missing = live.run(
        _WHERE + f"result = [i for i, t in enumerate(_all()) if {NAME!r} not in [d.name for d in t.devices]]"
    )
    load = (
        _WHERE
        + f"""
def find(item, depth=0):
    if item.name in ({NAME!r}, {NAME + ".amxd"!r}) and item.is_loadable:
        return item
    if depth < 6 and item.is_folder:
        for c in item.children:
            hit = find(c, depth + 1)
            if hit is not None:
                return hit
    return None
b = Live.Application.get_application().browser
hit = find(b.user_library)
t = _all()[AT]
opened = []
g = t.group_track if getattr(t, "is_grouped", False) else None
while g is not None:  # a track in a folded group cannot be selected: open its groups (folded again at the end)
    if g.fold_state:
        g.fold_state = 0
        opened.append(str(g.name))
    g = g.group_track if getattr(g, "is_grouped", False) else None
if hit is not None:
    song.view.selected_track = t
    devs = list(t.devices)
    if devs:
        song.view.select_device(devs[-1])
    b.load_item(hit)
result = [hit is not None, opened]"""
    )
    opened: list[str] = []
    for at in missing:
        for _ in range(20):  # Live indexes a new file in the User Library within a few seconds
            found, groups = live.run(f"AT = {at}\n" + load)
            opened += groups
            if found:
                break
            time.sleep(1.5)
        else:
            raise LoudnessError("Live's browser does not show the device in the User Library yet; try again")
        time.sleep(0.3)
    number = (
        _WHERE
        + f"""
got = []
for i, t in enumerate(_all()):
    slot = 0 if t == song.master_track else i + 1
    for d in t.devices:
        if d.name == {NAME!r}:
            for p in d.parameters:
                if p.name == {SLOT!r}:
                    p.value = slot
            got.append(slot)
result = got"""
    )
    for _ in range(10):  # the browser loads a device a moment after the call returns
        got = live.run(number)
        if len(got) >= len(live.run(_WHERE + "result = [0 for t in _all()]")):
            break
        time.sleep(0.5)
    if opened:
        time.sleep(0.5)
        live.run(f"for t in song.tracks:\n    if str(t.name) in {opened!r}:\n        t.fold_state = 1\nresult = 1")
    log(f"added {len(missing)}; numbered {len(got)}")
    return len(missing)


def remove(live: Any = None) -> int:
    """Take every one off. Returns how many."""
    if live is None:
        from zpkt.ableton_live.transport import LiveClient

        live = LiveClient.via_app("cli")
    code = (
        _WHERE
        + f"""
n = 0
for t in _all():
    for i in reversed([i for i, d in enumerate(t.devices) if d.name == {NAME!r}]):
        t.delete_device(i)
        n += 1
result = n"""
    )
    return int(live.run(code))


def listen(seconds: float = 3.0) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", LOUD_PORT))
    s.settimeout(seconds)
    end = time.time() + seconds
    seen: dict[int, Any] = {}
    while time.time() < end:
        try:
            data, _ = s.recvfrom(4096)
        except TimeoutError:
            break
        got = parse(data)
        if got is not None:
            seen[got.slot] = got
    if not seen:
        sys.exit(f"nothing on {LOUD_PORT} in {seconds} s")
    for slot in sorted(seen):
        print(slot, seen[slot])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "make":
        print(make())
    elif cmd == "install":
        install()
    elif cmd == "remove":
        print(remove())
    elif cmd == "listen":
        listen()
    else:
        sys.exit(__doc__)
