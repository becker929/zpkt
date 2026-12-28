"""The `warp` step of live.propose: put a clip that was played live onto the song's grid with Live's warp markers,
and check by ear-free measurement that it is still the same music.

    {"warp": "Fills 1", "bar": 9}                       the clip on lane "Fills 1" that plays at bar 9
    {"warp": "Fills 1", "mode": "tempo"}                its beats on the song's beats, the feel inside a beat kept
    {"warp": "Synths", "take_bpm": 153}                 the producer's word for the take's tempo

"quantize" (the default) puts each note start on the song's nearest sixteenth; "tempo" puts each of the take's
beats on a beat. The clip stays where it is; only what plays inside it moves (zpkt.audio.takes has the plan).

The take's tempo needs two sources that agree (the humming design's rule): its beats, and its length when it is a
whole number of bars at the song's tempo. When they disagree, or the beats are all there is and they do not agree
with themselves, the check refuses with both readings and nobody is asked: the agent asks the producer, who taps or
says the tempo, and the step comes back with "take_bpm".

Running it costs two bounces of the lane over the clip (about 15 s each, through Live's Export dialog): one before,
one after. The two are compared (zpkt.audio.takes.judge): the note starts must land where the plan put them, and
the notes, the key and the timbre must be what they were. When notes or timbre changed, the clip's warp is put back
as it was and the step fails, saying why. "check": false skips both bounces. Undo in History does not take a warp
back (Live's own undo does).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from zpkt.ableton_live import collage as live_collage
from zpkt.app import change
from zpkt.app.change import Batch, Step, StepFailed
from zpkt.audio import takes

if TYPE_CHECKING:
    from zpkt.ableton_live.transport import McpTransport
    from zpkt.app.desk import Desk

MODES = ("quantize", "tempo")
WARP_MODES = {"complex": 4, "complex_pro": 6, "beats": 0, "tones": 1, "texture": 2}
MAX_TAKE_S = 120.0


# ---- reading the step ----------------------------------------------------------------------------------------------


def read_step(n: int, step: dict[str, Any]) -> Step | str:
    lane = step.get("warp")
    if not isinstance(lane, str) or not lane.strip():
        return '"warp" is the name of the lane (track) the clip is on'
    lane = lane.strip()
    bar = step.get("bar")
    if bar is not None and (isinstance(bar, bool) or not isinstance(bar, int) or bar < 1):
        return f'warp "{lane}": "bar" is a whole bar number the clip plays at, 1 or more'
    mode = step.get("mode", "quantize")
    if mode not in MODES:
        return f'warp "{lane}": "mode" is "quantize" (note starts on sixteenths) or "tempo" (beats on beats)'
    engine = step.get("engine", "complex")
    if engine not in WARP_MODES:
        return f'warp "{lane}": "engine" is one of {", ".join(WARP_MODES)}'
    said = step.get("take_bpm")
    if said is not None and (isinstance(said, bool) or not isinstance(said, int | float) or not 40 <= said <= 300):
        return f'warp "{lane}": "take_bpm" is the take\'s own tempo, 40 to 300'
    check = step.get("check", True)
    if not isinstance(check, bool):
        return f'warp "{lane}": "check" is true or false'
    tune = step.get("tune", False)
    if not isinstance(tune, bool):
        return f'warp "{lane}": "tune" is true or false'
    where = f" at bar {bar}" if bar else ""
    words = f'warp the clip on "{lane}"{where} onto the grid ({mode})'
    args = {"bar": bar, "mode": mode, "engine": engine, "take_bpm": said, "check": check, "tune": tune}
    return Step(n, "warp", lane, words, args=args)


def card_line(s: Step) -> str:
    a = s.args
    where = f" at bar {a['bar']}" if a["bar"] else ""
    how = "note starts onto sixteenths" if a["mode"] == "quantize" else "its beats onto the song's beats"
    said = f", at your {a['take_bpm']:g} BPM" if a["take_bpm"] else ""
    why = f" ({a['_why']})" if a.get("_why") and not a["take_bpm"] else ""
    tune = f", and tune it ({a['_tune']})" if a.get("_tune") else ", and tune it" if a.get("tune") else ""
    return f"Warp the clip on {s.track}{where}: {how}{said}{why}{tune}"


# ---- Live ----------------------------------------------------------------------------------------------------------

_FIND = """_lane = {lane!r}
_bar = {bar!r}
_t = next((t for t in tracks if t.name == _lane and not t.is_foldable), None)
_bpb = song.signature_numerator * 4.0 / song.signature_denominator
_cs = list(_t.arrangement_clips) if _t is not None and _t.has_audio_input else []
if _bar is not None:
    _at = (_bar - 1) * _bpb
    _cs = [c for c in _cs if c.start_time <= _at + 1e-6 < c.end_time]
"""

READ = (
    _FIND
    + """
def _one(c):
    w = bool(c.warping)
    sr = float(c.sample_rate)
    return {{"file": c.file_path, "start": c.start_time, "end": c.end_time, "sm": c.start_marker,
      "em": c.end_marker, "fine": float(c.pitch_fine), "warping": w, "mode": int(c.warp_mode), "sr": sr, "samples": int(c.sample_length),
      "src": [c.beat_to_sample_time(c.start_marker) / sr, c.beat_to_sample_time(c.end_marker) / sr] if w
        else [float(c.loop_start), float(c.loop_end)],
      "markers": [[m.sample_time, m.beat_time] for m in c.warp_markers] if w else []}}
result = {{"found": _t is not None, "index": list(song.tracks).index(_t) if _t is not None else -1, "audio": bool(_t is not None and _t.has_audio_input), "tempo": song.tempo,
  "bpb": _bpb, "clips": [_one(c) for c in _cs]}}"""
)

# the beats (clip time) the old warp gave some source seconds: where they played before the warp
BEATS_AT = (
    _FIND
    + """
_c = _cs[0]
result = [_c.sample_to_beat_time(s * _c.sample_rate) for s in {seconds!r}]"""
)


def _first(live: McpTransport, s: Step) -> dict[str, Any]:
    got = live.run(READ.format(lane=s.track, bar=s.args["bar"]))
    if not got["found"]:
        raise StepFailed(f'the set has no track named "{s.track}"')
    if not got["audio"]:
        raise StepFailed(f'"{s.track}" is not an audio track: only audio clips are warped')
    clips = got["clips"]
    where = f" at bar {s.args['bar']}" if s.args["bar"] else ""
    if not clips:
        raise StepFailed(f'"{s.track}" has no clip{where}')
    if len(clips) > 1:
        bars = ", ".join(str(round(c["start"] / got["bpb"]) + 1) for c in clips)
        raise StepFailed(f'"{s.track}" has {len(clips)} clips (at bars {bars}): say which with "bar"')
    one = clips[0]
    one["markers"] = [[float(t), float(b)] for t, b in one["markers"]]  # the transport hands floats back as text
    for k in ("start", "end", "sm", "em", "fine", "sr"):
        one[k] = float(one[k])
    one["src"] = [float(v) for v in one["src"]]
    one["samples"] = int(float(one["samples"]))
    found: dict[str, Any] = {**clips[0], "tempo": float(got["tempo"]), "bpb": float(got["bpb"]), "index": got["index"]}
    return found


def source_span(c: dict[str, Any]) -> tuple[float, float]:
    """The source seconds the clip plays: through its warp markers, or (unwarped) its loop, in seconds of the
    file (Live 12, measured: an unwarped clip's loop_start and loop_end are seconds)."""
    a, b = c["src"]
    return max(0.0, float(a)), min(float(b), c["samples"] / c["sr"])


def warped_bpm(c: dict[str, Any]) -> float | None:
    """The tempo a warped clip takes its sound to have: beats over seconds from its first marker to the one at
    the end of its file (or the next one), as zpkt.ableton_live.inlive.collage.clip_bpm reads it. None: unwarped."""
    m = c["markers"]
    if not c["warping"] or len(m) < 2:
        return None
    seconds = c["samples"] / c["sr"]
    last = next((x for x in m[1:] if abs(x[0] - seconds) < 1e-3), m[1])
    if last[0] <= m[0][0]:
        return None
    return (last[1] - m[0][1]) / (last[0] - m[0][0]) * 60.0


def prepare(live: McpTransport, s: Step) -> dict[str, Any]:
    """Read the clip, its audio and the take's tempo; the plan and the markers. StepFailed says what is in the way."""
    c = _first(live, s)
    a, b = source_span(c)
    if b - a > MAX_TAKE_S:
        raise StepFailed(f"the clip plays {b - a:.0f} s of audio: at most {MAX_TAKE_S:g} s are warped at once")
    try:
        y = takes.load(c["file"], offset=a, duration=b - a)
    except Exception as exc:  # a missing or unreadable file: Live may still have it in memory
        raise StepFailed(f"the clip's file could not be read ({type(exc).__name__})") from None
    tempo = takes.tempo_of(y, takes.SR, c["tempo"], c["bpb"], s.args["take_bpm"], warped_bpm(c))
    if tempo.bpm is None:
        raise StepFailed(
            f"the take's tempo is unclear: {tempo.why}. Ask the producer for its tempo (tap it, or say it) and "
            'propose the step again with "take_bpm"'
        )
    beats = [(a + t, k) for t, k in takes.take_beats(y, takes.SR, tempo)]  # source seconds
    starts = [a + t for t in takes.note_starts(y, takes.SR).tolist()]
    anchors = takes.plan(starts, beats, c["tempo"], c["start"], a, s.args["mode"])
    if not c["warping"] and a > 0.01:
        raise StepFailed(
            "the clip is unwarped and plays only part of its file: warping makes it anew from the whole file, so "
            "warp it in Live first (or play the whole file)"
        )
    # an unwarped clip is made anew warped at the song's tempo: its first marker is the file's start, on beat 0
    first = c["markers"][0][0] if c["markers"] else 0.0
    markers = takes.warp_markers(anchors, c["start"], c["sm"] if c["warping"] else 0.0, a, first)
    if len(markers) < 3:
        raise StepFailed("the take has too few clear note starts to warp")
    fine = None
    tuning = None
    if s.args.get("tune"):
        tuning = takes.tuning_of(y, takes.SR)
        if tuning.cents is None:
            raise StepFailed(f'the take\'s tuning is unclear: {tuning.why}. Propose it again without "tune"')
        if abs(tuning.cents) >= takes.TUNE_MIN_CENTS:
            fine = max(-50.0, min(49.0, round(c["fine"] - tuning.cents)))
    return {
        "clip": c,
        "span": (a, b),
        "tempo": tempo,
        "anchors": anchors,
        "markers": markers,
        "fine": fine,
        "tuning": tuning,
    }


def check(live: McpTransport, s: Step) -> str | None:
    """At check time: what would stop the step, or None. The card's line then says the take's tempo."""
    try:
        made = prepare(live, s)
    except StepFailed as exc:
        return str(exc)
    s.args["_why"] = made["tempo"].why
    if made["tuning"] is not None:
        s.args["_tune"] = made["tuning"].why if made["fine"] is not None else "it is in tune already: left as it is"
    return None


def _bounce(desk: Desk, track: str, start: float, length: float, label: str) -> Any:
    from zpkt.ableton_live import bounce as live_bounce
    from zpkt.app import bounce_commands

    was = str(desk.monitor.message()["hearing"])
    found = live_bounce.facts(desk.conn, stop_playing=True)
    try:
        if was != "now":
            desk.monitor.hear("now")
        out = bounce_commands.folder() / f"{time.strftime('%Y%m%d-%H%M%S')} warp {label}.wav"
        live_bounce.bounce(desk.conn, out, start, length, track=track)
        return out
    finally:
        bounce_commands.put_back(desk, found["loop"], was)


def run(desk: Desk, batch: Batch, s: Step) -> None:
    made = prepare(desk.conn, s)
    c, anchors, markers = made["clip"], made["anchors"], made["markers"]
    spb = 60.0 / c["tempo"]
    length = c["end"] - c["start"]
    words = f"Warped the clip on {s.track} ({s.args['mode']}, {made['tempo'].why})"
    report: dict[str, Any] = {"step": s.n, "track": s.track, "tempo": made["tempo"].why, "anchors": len(anchors)}
    before_file = None
    from_s: list[float] = []
    if s.args["check"]:
        before_file = _bounce(desk, s.track, c["start"], length, f"{s.track} before")
        secs = [t for t, _ in anchors]
        if c["warping"]:
            old = desk.conn.run(BEATS_AT.format(lane=s.track, bar=s.args["bar"], seconds=secs))
            from_s = [(b - c["sm"]) * spb for b in old]
        else:
            a = made["span"][0]
            from_s = [t - a for t in secs]
    desk.history.change_stays(batch.entry, {"op": "warp", "track": s.track, "words": words})  # sent: it may have run
    try:
        did = live_collage.markers(
            desk.conn,
            c["index"],
            c["start"],
            markers,
            mode=WARP_MODES[s.args["engine"]],
            expect=c["file"],
            fine=made["fine"],
        )
    except (ValueError, live_collage.Stale) as exc:
        raise StepFailed(f"Live did not warp the clip: {exc}") from None
    report["markers"] = len(did["markers"])
    if s.args["check"] and before_file is not None:
        after_file = _bounce(desk, s.track, c["start"], length, f"{s.track} after")
        yb, ya = takes.load(str(before_file)), takes.load(str(after_file))
        to_s = [(beat - c["start"]) * spb for _, beat in anchors]
        step_s = spb / takes.STEP
        phase = (
            -c["start"] * takes.STEP % 1.0
        ) * step_s  # the bounce starts at the clip: where a sixteenth falls in it
        verdict = takes.judge(
            takes.measure(yb, takes.SR),
            takes.measure(ya, takes.SR),
            yb,
            ya,
            takes.SR,
            from_s,
            to_s,
            step_s,
            phase,
            tuned=made["fine"] is not None,
        )
        report.update(verdict=verdict, before=str(before_file), after=str(after_file))
        bad = [k for k in ("notes_kept", "timbre_kept") if not verdict["pass"][k]]
        if bad:
            restore(desk.conn, s, c)
            batch.extra.setdefault("warp", []).append(report)
            raise StepFailed(
                f"the warp changed the music ({', '.join(bad)}: chroma {verdict['chroma']}, timbre "
                f"{verdict['timbre']}), so the clip was put back as it was"
            )
    batch.extra.setdefault("warp", []).append(report)


def restore(live: McpTransport, s: Step, c: dict[str, Any]) -> None:
    """The clip's warp as it was before the step: its old markers, or unwarped."""
    old = c["markers"][:-1] if c["warping"] and len(c["markers"]) > 2 else None
    live_collage.markers(live, c["index"], c["start"], old, mode=c["mode"], expect=c["file"], fine=c["fine"])


RUNNER: change.Runner = run
