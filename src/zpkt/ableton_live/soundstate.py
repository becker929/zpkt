"""What each track's sound is made of, as a short fingerprint: the same fingerprint means the same sound.

`states` is one call to Live. For every track, group, return and the mix it hashes what Live renders from: the
tempo and the time signature, the mixer (volume, pan, mute), every device with its on switch and the value of each
parameter, racks' chains, and the Arrangement clips (where they sit, their loop and markers, a MIDI clip's notes,
an audio clip's file, gain, pitch and warp markers). A group's fingerprint holds its tracks', a return's holds every
track that sends to it, and the mix's holds everything but the monitor's tracks (a bounce always hears Now).

zpkt.audio.audiolog keeps each measurement with the fingerprint of what was measured, so a reading is current while
the fingerprint is the same and out of date once it differs.

The app's own devices ("zpkt ..." : the loudness meters, Listen, the desk meter) pass the sound through untouched
and are left out. What it cannot see, a change of which goes unnoticed: automation (an automated parameter counts
as "automated", not by its value), a plug-in's state beyond the parameters it shows Live (Serum 2 shows none), and
a sample file changed on disk under the same name.

It also says, for zpkt.app.loudrec, which loudness meter is on which track (`meters`, by slot), each fader as a
gain (`gains`: 0 when muted, None when automated), the tempo and the bar's length in beats. Solo is left out of a track's fingerprint (a track's bounce is the track alone) and kept in the mix's.

The answer also gives each track's clip span in beats (the first clip's start to the last clip's end; a group's
from its tracks), which is where a track's bounce needs to look.
"""

from __future__ import annotations

import json
from typing import TypedDict

from zpkt.ableton_live import loudness
from zpkt.ableton_live.transport import McpTransport

MONITOR_PREFIX = "mon "  # zpkt.ableton_live.steps.MONITOR_PREFIX (not imported: that module imports a lot)
OURS = "zpkt "  # the app's own devices (the meters, Listen) pass the sound through untouched: never in a fingerprint

_STATES = r"""
import json
try:
    import hashlib
    def _h(x):
        return hashlib.sha1(repr(x).encode("utf-8")).hexdigest()[:12]
except Exception:
    import zlib
    def _h(x):
        return "%08x" % (zlib.crc32(repr(x).encode("utf-8")) & 0xffffffff)

def _r(v):
    try:
        return round(float(v), 4)
    except Exception:
        return str(v)

def _p(p):
    if getattr(p, "automation_state", 0):
        return (str(p.name), "automated")
    return (str(p.name), _r(p.value))

def _chain(ch):
    mx = ch.mixer_device
    mix = [_p(x) for x in (getattr(mx, "volume", None), getattr(mx, "panning", None)) if x is not None]
    return [str(ch.name), bool(getattr(ch, "mute", False)), mix, _devs(ch.devices)]

def _devs(ds):
    return [_dev(d) for d in ds if not str(d.name).startswith(OURS)]

def _dev(d):
    one = [str(d.class_name), bool(getattr(d, "is_active", True)), [_p(p) for p in d.parameters]]
    if getattr(d, "can_have_chains", False):
        one.append([_chain(c) for c in list(d.chains) + list(getattr(d, "return_chains", ()))])
    return one

def _clip(c):
    one = [_r(c.start_time), _r(c.end_time), bool(c.muted), _r(c.loop_start), _r(c.loop_end),
           _r(c.start_marker), _r(c.end_marker), bool(c.looping)]
    if c.is_midi_clip:
        notes = c.get_notes_extended(0, 128, -10000.0, 10000000.0)
        one.append(sorted((n.pitch, _r(n.start_time), _r(n.duration), _r(n.velocity), bool(n.mute),
                           _r(getattr(n, "probability", 1.0))) for n in notes))
    else:
        one.append([str(getattr(c, "file_path", "")), _r(getattr(c, "gain", 0)), _r(getattr(c, "pitch_coarse", 0)),
                    _r(getattr(c, "pitch_fine", 0)), bool(getattr(c, "warping", False)),
                    _r(getattr(c, "warp_mode", 0)),
                    [(_r(m.sample_time), _r(m.beat_time)) for m in getattr(c, "warp_markers", ())]])
    return one

def _clips(t):
    try:
        return list(t.arrangement_clips)
    except Exception:
        return []

_song = [_r(song.tempo), int(song.signature_numerator), int(song.signature_denominator)]
_own, _span, _parent, _sends, _order = {}, {}, {}, {}, []
for _t in song.tracks:
    _n = str(_t.name)
    _order.append(_n)
    _cl = _clips(_t)
    _mx = _t.mixer_device
    _own[_n] = _h([_song, bool(_t.mute), _p(_mx.volume), _p(_mx.panning), _devs(_t.devices),
                   [_clip(c) for c in _cl]])
    _span[_n] = [min(c.start_time for c in _cl), max(c.end_time for c in _cl)] if _cl else None
    _g = _t.group_track if getattr(_t, "is_grouped", False) else None
    _parent[_n] = str(_g.name) if _g is not None else None
    _sends[_n] = [_r(s.value) for s in _mx.sends]

_kids = {}
for _n in _order:
    if _parent[_n] is not None:
        _kids.setdefault(_parent[_n], []).append(_n)

_tracks, _spans = {}, {}
def _whole(n):
    if n not in _tracks:
        ks = _kids.get(n, [])
        _tracks[n] = _h([_own[n], [_whole(k) for k in ks]]) if ks else _own[n]
        sp = [s for s in [_span[n]] + [_spans_of(k) for k in ks] if s]
        _spans[n] = [min(s[0] for s in sp), max(s[1] for s in sp)] if sp else None
    return _tracks[n]
def _spans_of(n):
    _whole(n)
    return _spans[n]
for _n in _order:
    _whole(_n)

_ours = [n for n in _order if not n.startswith(MONITOR)]
_returns = {}
for _i, _rt in enumerate(song.return_tracks):
    _mx = _rt.mixer_device
    _feed = [(_tracks[n], _sends[n][_i] if _i < len(_sends[n]) else 0.0) for n in _ours if _parent[n] is None]
    _returns[str(_rt.name)] = _h([_song, bool(_rt.mute), _p(_mx.volume), _p(_mx.panning),
                                  _devs(_rt.devices), [f for f in _feed if f[1]]])
_main = song.master_track
_mix = _h([_song, _p(_main.mixer_device.volume), _devs(_main.devices),
           [(n, _tracks[n], bool(_t.solo)) for n, _t in zip(_order, song.tracks) if not n.startswith(MONITOR)],
           sorted(_returns.items())])
def _gain(t, muted):
    v = t.mixer_device.volume
    if muted:
        return 0.0
    if getattr(v, "automation_state", 0):
        return None
    try:
        db = str(v.str_for_value(v.value)).split()[0]
        return 0.0 if db.startswith("-inf") else 10.0 ** (float(db) / 20.0)
    except Exception:
        return None

_meters, _gains = {}, {}
_named = [(n, t, bool(t.mute)) for n, t in zip(_order, song.tracks) if not n.startswith(MONITOR)]
_named += [(str(t.name), t, bool(t.mute)) for t in song.return_tracks] + [("mix", _main, False)]
for _n, _t, _m in _named:
    _gains[_n] = _gain(_t, _m)
    for _d in _t.devices:
        if str(_d.name) == METER:
            for _q in _d.parameters:
                if str(_q.name) == "slot":
                    _meters[_n] = int(_q.value)

result = json.dumps({"tracks": dict(_tracks, **_returns), "mix": _mix,
                     "spans": {n: _spans[n] for n in _ours}, "meters": _meters, "gains": _gains,
                     "tempo": float(song.tempo),
                     "beats_per_bar": 4.0 * song.signature_numerator / song.signature_denominator})
"""


class States(TypedDict):
    tracks: dict[str, str]  # a track's, group's or return's name -> its fingerprint
    mix: str
    spans: dict[str, list[float] | None]  # a track's or group's clips, [first start, last end] in beats; None: none
    meters: dict[str, int]  # a track's, return's or the mix's loudness meter (zpkt.ableton_live.loudness) by its slot
    gains: dict[str, float | None]  # each one's fader as a gain (0 when muted); None when the fader is automated
    tempo: float
    beats_per_bar: float


def states(live: McpTransport) -> States:
    """Every track's fingerprint and the mix's, in one call to Live."""
    head = f"MONITOR = {MONITOR_PREFIX!r}\nOURS = {OURS!r}\nMETER = {loudness.NAME!r}\n"
    found: States = json.loads(live.run(head + _STATES))
    return found


def of(found: States, what: str) -> str | None:
    """The fingerprint of a track, group or return by its name, or the mix's ("mix"); None if there is none."""
    return found["mix"] if what == "mix" else found["tracks"].get(what)


__all__ = ["MONITOR_PREFIX", "States", "of", "states"]
