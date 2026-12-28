"""Validated audio: the renderer's render of a track against Live's own render of the same track, as numbers.

    result = validate.tracks(project, ["perc 2", "Bass phrase end"], start=0, end=32, live=door)

For each track Live is asked for the whole track as saved (`Render.reference`), in the same wave as the stages the
renderer patches out, and the renderer's own result is compared with it: the residual (the difference's level against
the reference's, in dB: -inf is the same file), the best time shift and what is left after it, and the level
difference. A verdict in words follows from the residual: "exact" (below -90 dB: the same audio to within float
rounding), "inaudible" (below -60 dB), "close" (below -30 dB), "differs". Results are kept in the project's
validation.json, newest per track and range, so the coverage page can say what is proven and what is not.
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from zpkt.daw import importer, plan, trust
from zpkt.daw.model import Device, Project, Track, sha
from zpkt.daw.render import LiveDoor, Render, same

RANGE = "range.json"  # in a folder of Live's own export: what was exported
LEDGER = "validation.json"
MAX_SHIFT = 4096
SILENT = "silent"
TAKES = 3  # how often a plug-in check has Live render the same thing: three takes are three pairs to judge by
MORE_TAKES = 5  # asked of Live before a plug-in with a motion of its own is called different: ten pairs
UNRELATED_DB = -6.0
EXACT_DB, INAUDIBLE_DB, CLOSE_DB = -90.0, -60.0, -30.0


def _db(x: float) -> float:
    return float(20 * np.log10(x)) if x > 0 else float("-inf")


def _rms(a: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(a, dtype=np.float64)))) if a.size else 0.0


def best_shift(ref: np.ndarray, ours: np.ndarray, most: int = MAX_SHIFT) -> int:
    """How many frames `ours` is late against `ref` (negative: early), by cross-correlation of the mono sums."""
    x, y = ref.sum(axis=0).astype(np.float64), ours.sum(axis=0).astype(np.float64)
    n = 1 << int(np.ceil(np.log2(len(x) * 2)))
    corr = np.fft.irfft(np.fft.rfft(y, n) * np.conj(np.fft.rfft(x, n)), n)
    lags = np.concatenate([np.arange(0, most + 1), np.arange(-most, 0)])
    values = np.concatenate([corr[: most + 1], corr[-most:]])
    return int(lags[int(np.argmax(values))])


def compare(ref: np.ndarray, ours: np.ndarray) -> dict[str, Any]:
    """The numbers that say how close `ours` is to `ref` (both float32 stereo of one length)."""
    level = _rms(ref)
    if level == 0.0 and _rms(ours) == 0.0:
        return {"verdict": "exact", "residual_db": float("-inf"), "shift": 0, "note": "both silent"}
    if level == 0.0 or _rms(ours) == 0.0:
        return {"verdict": "differs", "residual_db": 0.0, "shift": 0, "note": "one side is silent"}
    residual = _db(_rms(ours - ref) / level)
    shift = best_shift(ref, ours)
    if shift > 0:
        a, b = ref[:, : ref.shape[1] - shift], ours[:, shift:]
    elif shift < 0:
        a, b = ref[:, -shift:], ours[:, : ours.shape[1] + shift]
    else:
        a, b = ref, ours
    shifted = _db(_rms(b - a) / max(_rms(a), 1e-12))
    gain = _db(_rms(b) / max(_rms(a), 1e-12))
    scale = float(np.sum(a.astype(np.float64) * b) / max(np.sum(np.square(b, dtype=np.float64)), 1e-20))
    fitted = _db(_rms(b * scale - a) / max(_rms(a), 1e-12))
    verdict = (
        "exact"
        if residual < EXACT_DB
        else "inaudible"
        if residual < INAUDIBLE_DB
        else "close"
        if residual < CLOSE_DB
        else "differs"
    )
    return {
        "verdict": verdict,
        "residual_db": round(residual, 1),
        "shift": shift,
        "residual_shifted_db": round(shifted, 1),
        "level_db": round(gain, 2),
        "residual_fitted_db": round(fitted, 1),
        "ref_peak": round(float(np.abs(ref).max()), 4),
        "ours_peak": round(float(np.abs(ours).max()), 4),
    }


def bands(ref: np.ndarray, ours: np.ndarray, rate: int) -> dict[str, float]:
    """How the two differ as sound rather than as samples: the largest third-octave level difference among the
    bands that carry the sound (within 40 dB of the loudest), and how alike their loudness curves are over time
    (the correlation of the 10 ms level curves)."""

    def spectrum(x: np.ndarray) -> np.ndarray:
        mono = x.mean(axis=0).astype(np.float64)
        power = np.abs(np.fft.rfft(mono * np.hanning(len(mono)))) ** 2
        freqs = np.fft.rfftfreq(len(mono), 1.0 / rate)
        centres = 1000.0 * 2.0 ** (np.arange(-17, 14) / 3.0)
        out = []
        for c in centres:
            lo, hi = c * 2 ** (-1 / 6), c * 2 ** (1 / 6)
            out.append(power[(freqs >= lo) & (freqs < hi)].sum())
        return np.asarray(out)

    a, b = spectrum(ref), spectrum(ours)
    carried = a > a.max() * 1e-4
    diff = 10 * np.log10((b[carried] + 1e-30) / (a[carried] + 1e-30))
    hop = max(1, rate // 100)
    n = ref.shape[1] // hop

    def curve(x: np.ndarray) -> np.ndarray:
        return np.sqrt((x[:, : n * hop].astype(np.float64) ** 2).mean(axis=0).reshape(n, hop).mean(axis=1))

    ea, eb = curve(ref), curve(ours)
    alike = float(np.corrcoef(ea, eb)[0, 1]) if ea.std() > 0 and eb.std() > 0 else 0.0
    return {
        "band_max_db": round(float(np.abs(diff).max()), 2),
        "band_mean_db": round(float(np.abs(diff).mean()), 2),
        "envelope": round(alike, 4),
    }


def judge(ours: dict[str, Any], itself: dict[str, Any] | None) -> str:
    """The verdict in words. A plug-in that does not repeat itself in Live (a reverb with its own motion, a synth
    with free oscillators) cannot be matched sample for sample by anyone: it is judged by its sound, against how
    far Live's own takes are from each other (`among`). A few takes cannot say exactly how far Live strays from
    itself, so ours may be up to twice as far from them as their own furthest pair: in the level of each
    third-octave band (at least 0.5 dB) and in how unlike the loudness curves are (at least 0.02)."""
    if ours.get("note") == "both silent":
        return SILENT  # nothing played: nothing was compared, and nobody earns trust by it
    if ours["residual_db"] < EXACT_DB:
        return "exact"
    if ours["residual_db"] < INAUDIBLE_DB:
        return "inaudible"
    if itself and itself["residual_db"] > CLOSE_DB:  # Live does not repeat itself here
        slack_db = max(0.5, 2 * itself.get("band_max_db", 0.0))
        unlike = max(0.02, 2 * (1 - itself.get("envelope", 1)))
        # Two takes of Live's that have nothing in common sample for sample (a synth with free oscillators) do not
        # share a loudness curve either: then only the level in each band is judged.
        unrelated = itself["residual_db"] > UNRELATED_DB
        if ours.get("band_max_db", 99) <= slack_db and (unrelated or 1 - ours.get("envelope", 0) <= unlike):
            return "same sound (Live does not repeat itself)"
        return "differs (and Live does not repeat itself)"
    if ours["residual_db"] < CLOSE_DB:
        return "close"
    return "differs"


def ledger(project: Project) -> dict[str, Any]:
    file = project.dir / LEDGER
    return json.loads(file.read_text()) if file.is_file() else {}


def tracks(
    project: Project,
    names: Sequence[str],
    start: float,
    end: float,
    *,
    live: LiveDoor,
    rate: int = 44100,
    log: Any = None,
) -> dict[str, Any]:
    """Validate each named track over [start, end) and keep the results."""
    render = Render(project, start, end, rate=rate, live=live, log=log, merge=False)  # ours stays ours: it is the test
    refs = {}
    for name in names:
        track = project.track(name)
        refs[track["name"]] = render.reference(track)
    done = render.run(list(refs), stage="pre", extra=list(refs.values()))
    book = ledger(project)
    out = {}
    for name, ref_fp in refs.items():
        track = project.track(name)
        ours_fp = done["fingerprints"][name]
        result = compare(render.heard(ref_fp), render.heard(ours_fp))
        stages = plan.stages(track)
        result.update(
            track=name,
            start=start,
            end=end,
            rate=rate,
            at=time.strftime("%Y-%m-%d %H:%M"),
            path=" > ".join(("clips+" if s["source"] else "") + f"{s['by']}[{len(s['devices'])}]" for s in stages)
            or plan.source(track),
            devices=[d["name"] for d in track["devices"] if d["on"] and d["kind"] != "pass"],
            trivial=len(stages) == 1 and stages[0]["by"] == "live" and stages[0]["source"],
        )
        book[f"{name}|{start:g}-{end:g}"] = result
        out[name] = result
    (project.dir / LEDGER).write_text(json.dumps(book, indent=1))
    return {"results": out, "counts": done["counts"], "seconds": done["seconds"]}


def stem_tracks(project: Project) -> list[Track]:
    """The tracks whose stems a whole-song check compares: every track but Main with a name of its own (Live names
    a stem's file by its track)."""
    names = [t["name"] for t in project.tracks]
    return [t for t in project.tracks if t["kind"] != "main" and names.count(t["name"]) == 1]


def stem_goals(render: Render) -> list[str]:
    """What a whole-song check needs made besides Main: every stem, after its fader. A render makes only what its
    goals need, and a stem that Live summed on the way to another stage is not one of Main's needs."""
    return [fp for fp in (render.post(track) for track in stem_tracks(render.project)) if fp]


def song(
    project: Project,
    start: float,
    end: float,
    *,
    live: LiveDoor,
    rate: int = 44100,
    stems: bool = True,
    log: Any = None,
) -> dict[str, Any]:
    """The whole check: Main as the renderer renders it against Live's own export of the set the project came
    from, and (with `stems`) every track after its fader against Live's stem of it. Live exports from the set
    itself, which is opened if it is not in front. Results go to the ledger under "song|<track>|<range>"."""
    from zpkt.ableton_live import render as live_render
    from zpkt.ableton_live import session
    from zpkt.ableton_live.app_transport import via_app

    say = log or (lambda _line: None)
    if project.data.get("edits"):
        raise RuntimeError(
            f"the project has {len(project.data['edits'])} edit(s) that Live's set does not have, so the two would "
            "differ: check before editing, or drop the edits (`zpkt daw set PROJECT --clear`)"
        )
    render = Render(project, start, end, rate=rate, live=live, log=log)
    done = render.run(["Main"], extra=stem_goals(render) if stems else [])
    source = Path(project.data["source"]["als"])
    client = via_app("cli")
    front, _guessed = session.front_set()
    if front != source.stem:
        session.open_set(client, source.stem, save_current=bool(front) and not front.startswith("lab_dawpatch"))
    work = project.dir / "refs" / time.strftime("%Y%m%d-%H%M%S")
    work.mkdir(parents=True)
    (work / RANGE).write_text(json.dumps(_range(project, start, end, rate)))  # what these files are (`own_stems`)
    began = time.time()

    def export(name: str, mode: str) -> None:
        live_render.export(
            client,
            work / name,
            start,
            end - start,
            mode=mode,
            bits=32,
            sample_rate=rate,
            tempo=project.tempo,
            silent_ok=True,
            pace="quick",
        )

    export("main.wav", "Main")
    say(f"live  its own Main in {time.time() - began:.1f} s")
    if stems:
        began = time.time()
        export("s.wav", "All Individual Tracks")
        say(f"live  its own stems in {time.time() - began:.1f} s")

    def read(file: Path) -> np.ndarray:
        import soundfile as sf

        data, _rate = sf.read(file, dtype="float32", always_2d=True)
        audio = np.zeros((2, render.asked_frames), dtype=np.float32)
        n = min(render.asked_frames, len(data))
        audio[:, :n] = data[:n].T[:2] if data.shape[1] > 1 else np.repeat(data[:n].T, 2, axis=0)
        return audio

    def ours(fp: str | None) -> np.ndarray:
        return render.heard(fp)

    stamp = {"start": start, "end": end, "rate": rate, "at": time.strftime("%Y-%m-%d %H:%M")}
    pairs: list[tuple[str, Path, str | None]] = [("Main", Path("main.wav"), done["fingerprints"]["Main"])]
    for track in stem_tracks(project) if stems else []:
        file = Path(f"s {track['name']}.wav")
        if (work / file).is_file():
            pairs.append((track["name"], file, render.post(track)))

    def judged(name: str, file: Path, fp: str | None, again: Path | None = None) -> dict[str, Any] | None:
        theirs, mine = read(work / file), ours(fp)
        if not theirs.any() and not mine.any():
            return None  # silent on both sides: nothing to say
        result = compare(theirs, mine)
        if result.get("note") is None:
            result.update(bands(theirs, mine, rate))
        if again is not None:  # how close Live is to itself says how close anybody can be
            second = read(again / file)
            itself = compare(theirs, second)
            if itself.get("note") is None:
                itself.update(bands(theirs, second, rate))
            result["verdict"] = judge(result, itself)
            result["live_itself"] = {k: itself.get(k) for k in ("residual_db", "band_max_db", "envelope")}
        result.update(track=name, whole=name == "Main", **stamp)
        return result

    found = {name: judged(name, file, fp) for name, file, fp in pairs}
    unsure = [name for name, r in found.items() if r and not r["verdict"].startswith(("exact", "inaudible"))]
    if unsure:
        # Not the same audio. Before calling it a difference, ask Live for the same thing again: an instrument
        # with something random in it (a drum kit's round robin, a synth's free oscillators) differs from itself.
        work, first = work / "again", work
        work.mkdir()
        began = time.time()
        export("main.wav", "Main")
        if stems:
            export("s.wav", "All Individual Tracks")
        say(f"live  the same again in {time.time() - began:.1f} s, to hear how close Live is to itself")
        again, work = work, first
        for name, file, fp in pairs:
            if name in unsure:
                found[name] = judged(name, file, fp, again)
    results = [r for r in found.values() if r]
    book = ledger(project)
    for result in results:
        book[f"song|{result['track']}|{start:g}-{end:g}"] = result
    (project.dir / LEDGER).write_text(json.dumps(book, indent=1))
    only(project, work, start, end, rate)
    return {"results": results, "counts": done["counts"], "seconds": done["seconds"], "refs": str(work)}


def only(project: Project, keep: Path, start: float, end: float, rate: int) -> None:
    """Of Live's own exports of this range, keep the one in `keep`. They are 0.3 to 2.5 GB each, a newer one of
    the same range replaces an older, and one that does not say what it is of is of no use to anybody."""
    for folder in (project.dir / "refs").glob("*/"):
        note = folder / RANGE
        told = json.loads(note.read_text()) if note.is_file() else {}
        if folder != keep and [told.get(k) for k in ("start", "end", "rate")] in ([start, end, rate], [None] * 3):
            shutil.rmtree(folder, ignore_errors=True)


def _range(project: Project, start: float, end: float, rate: int) -> dict[str, Any]:
    """What an export of Live's own was made of: the range, the rate and the song as the renderer reads it. Not
    the set's file: Live saves a song when a patch set is opened over it, and the file is then another although
    the song is not."""
    tracks = [[same(t), [same(d) for d in t["devices"] if d["on"] and d["kind"] != "pass"]] for t in project.tracks]
    song = sha(json.dumps([project.tempo, tracks]).encode())
    return {"start": start, "end": end, "rate": rate, "song": song}


def own_stems(project: Project, start: float, end: float, rate: int) -> Path | None:
    """The newest folder of Live's own export of this range of the song as it is now: a whole-song check with
    stems keeps it, and says in it what it exported."""
    for folder in sorted((project.dir / "refs").glob("*/"), reverse=True):
        note, wanted = folder / RANGE, _range(project, start, end, rate)
        if note.is_file() and (folder / "main.wav").is_file() and json.loads(note.read_text()) == wanted:
            return folder
    return None


def warm(
    project: Project,
    start: float,
    end: float,
    *,
    live: LiveDoor,
    rate: int = 44100,
    log: Any = None,
) -> dict[str, Any]:
    """Every stage of Live's once more, each hearing all its inputs from the cache's files, against Live's own
    stem of its track: what an edit elsewhere in the song makes of the stage. A whole-song check from an empty
    cache does not show this: there most stages hear their inputs from other tracks of the same patch set.
    One trip. Live's own stems are the ones the last whole-song check of this range kept. Results go to the
    ledger under "warm|<track>|<range>", each with the whole-song check's residual beside it ("cold_db")."""
    import soundfile as sf

    say = log or (lambda _line: None)
    render = Render(project, start, end, rate=rate, live=live, log=log)
    if project.data.get("edits"):
        raise RuntimeError(
            f"the project has {len(project.data['edits'])} edit(s) that Live's set does not have: check before "
            "editing, or drop the edits (`zpkt daw set PROJECT --clear`)"
        )
    refs = own_stems(project, start, end, rate)
    if refs is None:
        raise RuntimeError("Live's own export of this range is not kept: run the whole-song check first (--song)")
    render.run(["Main"], extra=stem_goals(render))  # the song as it is: what the stages will hear
    main = next(t for t in project.tracks if t["kind"] == "main")
    take = 2 * int(time.time())  # a take nobody has asked for before (even: not a second export): Live works anew
    twins: dict[str, tuple[Path, str]] = {}
    made: list[str] = []
    for track in [*stem_tracks(project), main]:
        post = render.post(track)
        if not post:
            continue
        chain = post if render.jobs[post]["kind"] != "fader" else render.jobs[post]["deps"][0]
        file = refs / ("main.wav" if track["kind"] == "main" else f"s {track['name']}.wav")
        if render.jobs[chain]["kind"] == "live" and "ident" in render.jobs[chain] and file.is_file():
            twin = render.again(chain, take)
            twins[track["name"]] = (file, twin if chain == post else str(render.faded(track, twin)))
            made += [twin, twins[track["name"]][1]]
    say(f"warm  {len(twins)} stages of Live's again, each from the cache's files")
    done = render.run([], extra=[fp for _file, fp in twins.values()])
    book = ledger(project)
    results = []
    for name, (file, fp) in twins.items():
        data, _rate = sf.read(file, dtype="float32", always_2d=True)
        theirs = np.zeros((2, render.asked_frames), dtype=np.float32)
        n = min(render.asked_frames, len(data))
        theirs[:, :n] = data[:n].T[:2] if data.shape[1] > 1 else np.repeat(data[:n].T, 2, axis=0)
        result = measured(theirs, render.heard(fp), rate)
        cold = book.get(f"song|{name}|{start:g}-{end:g}") or {}
        result.update(
            track=name, warm=True, cold_db=cold.get("residual_db"), cold_verdict=cold.get("verdict"), start=start,
            end=end, rate=rate, at=time.strftime("%Y-%m-%d %H:%M"),
        )  # fmt: skip
        book[f"warm|{name}|{start:g}-{end:g}"] = result
        results.append(result)
    (project.dir / LEDGER).write_text(json.dumps(book, indent=1))
    for fp in made:  # nobody will ask for these again
        for file in render.cache.glob(f"{fp}.*"):
            file.unlink(missing_ok=True)
    return {"results": results, "counts": done["counts"], "seconds": done["seconds"], "refs": str(refs)}


def plugins(
    project: Project,
    names: Sequence[str],
    start: float,
    end: float,
    *,
    live: LiveDoor,
    rate: int = 44100,
    log: Any = None,
    takes: int = TAKES,
) -> dict[str, Any]:
    """Check every hosted plug-in on the named tracks: the plug-in in our host against the same plug-in in Live,
    both fed the signal that really reaches it, and Live against itself (`takes` separate loads of Live's).
    Results go to the ledger under "plugin|<track>|<index>|<range>"."""
    was = plan._trusted, plan._refused
    plan.use_trust(None)  # a check runs every plug-in in our host, trusted or not: that is how one earns trust
    try:
        return _plugins(project, names, start, end, live=live, rate=rate, log=log, takes=takes)
    finally:
        plan.use_trust(*was)


def measured(ref: np.ndarray, ours: np.ndarray, rate: int) -> dict[str, Any]:
    """`compare`, and where both sides sound also `bands`."""
    found = compare(ref, ours)
    if found.get("note") is None:
        found.update(bands(ref, ours, rate))
    return found


def among(ours: np.ndarray, takes: Sequence[np.ndarray], rate: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Our render among Live's takes of the same thing, as (ours, itself) for `judge`. `ours` is our render against
    Live's first take, with the residual of the take it is closest to and, for the measures of the sound, the
    middle value over all takes ("to_takes" has each). `itself` is the two takes of Live's that are furthest
    apart, measure by measure ("pairs" has each pair): how far anything that is Live's can be from Live."""
    to_takes = [measured(take, ours, rate) for take in takes]
    pairs = [measured(a, b, rate) for i, a in enumerate(takes) for b in takes[i + 1 :]]
    short = ("residual_db", "band_max_db", "envelope")
    result = dict(to_takes[0], to_takes=[{k: m.get(k) for k in short} for m in to_takes])
    result["residual_db"] = min(m["residual_db"] for m in to_takes)
    sounding = [m for m in to_takes if "band_max_db" in m]
    if sounding and "band_max_db" in result:
        result["band_max_db"] = float(np.median([m["band_max_db"] for m in sounding]))
        result["envelope"] = float(np.median([m["envelope"] for m in sounding]))
    itself: dict[str, Any] = {"pairs": [{k: m.get(k) for k in short} for m in pairs]}
    itself["residual_db"] = max(m["residual_db"] for m in pairs)
    apart = [m for m in pairs if "band_max_db" in m]
    if apart:
        itself["band_max_db"] = max(m["band_max_db"] for m in apart)
        itself["envelope"] = min(m["envelope"] for m in apart)
    return result, itself


def _plugins(
    project: Project,
    names: Sequence[str],
    start: float,
    end: float,
    *,
    live: LiveDoor,
    rate: int,
    log: Any,
    takes: int = TAKES,
) -> dict[str, Any]:
    render = Render(project, start, end, rate=rate, live=live, log=log, merge=False)  # ours stays ours: the test
    checks: list[tuple[Track, Device, dict[str, str]]] = []
    probe = next(  # a signal of the song for devices that would hear nothing here: a track with clips in the range
        (
            fp
            for t in project.tracks
            if plan.source(t) != "none"
            and plan.whole(t) == []
            and any(c["end"] > start and c["start"] < end for c in t["clips"])
            and (fp := render.pre(t))
        ),
        None,
    )
    for name in names:
        track = project.track(name)
        for stage in plan.stages(track):
            if stage["by"] == "ours":
                for index in stage["devices"]:
                    device = next(d for d in track["devices"] if d["index"] == index)
                    kind = importer.role_of(project, device)
                    if kind != "audio" and not (plan.source(track) == "midi" and render.pre(track)):
                        continue  # an instrument with no notes in this range: nothing to compare, and no probe fits it
                    checks.append((track, device, render.plugin_check(track, index, probe, takes)))
    wanted = [fp for _t, _d, jobs in checks for fp in jobs.values()]
    done = render.run([], extra=wanted)

    def judged(jobs: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
        result, itself = among(
            render.heard(jobs["ours"]), [render.heard(fp) for k, fp in jobs.items() if k != "ours"], rate
        )
        result.update(verdict=judge(result, itself), takes=len(jobs) - 1)
        return result, itself

    found = [judged(jobs) for _t, _d, jobs in checks]
    # A plug-in with a motion of its own starts each take somewhere else in it, and three takes say little about
    # how far that carries it (a reverb of HW003: the level of a band moves by up to 1.5 dB with where its 2 s
    # motion stands; three takes of Live's happened to lie within 0.41 dB). Before such a one is called
    # different, Live is asked for more takes.
    unsure = [i for i, (r, _i) in enumerate(found) if r["verdict"].startswith("differs (and") and takes < MORE_TAKES]
    if unsure:
        say = log or (lambda _line: None)
        say(f"check {len(unsure)} not within Live's own spread of {takes} takes: asking Live for {MORE_TAKES}")
        for i in unsure:
            track, device, _jobs = checks[i]
            checks[i] = (track, device, render.plugin_check(track, device["index"], probe, MORE_TAKES))
        more = render.run([], extra=[fp for i in unsure for fp in checks[i][2].values()])
        for key in ("ours", "live", "light", "waves"):
            done["counts"][key] += more["counts"][key]
        done["seconds"] = round(done["seconds"] + more["seconds"], 1)
        for i in unsure:
            found[i] = judged(checks[i][2])
    book = ledger(project)
    out = []
    for (track, device, _jobs), (result, itself) in zip(checks, found, strict=True):
        result.update(
            live_itself={k: itself.get(k) for k in ("residual_db", "band_max_db", "envelope", "pairs")},
            track=track["name"],
            device=device["name"],
            kind="native" if device.get("native") is not None and device["kind"] == "live" else device["kind"],
            key=trust.key(device),
            index=device["index"],
            start=start,
            end=end,
            rate=rate,
            at=time.strftime("%Y-%m-%d %H:%M"),
        )
        book[f"plugin|{track['name']}|{device['index']}|{start:g}-{end:g}"] = result
        out.append(result)
    trust.update(out)
    (project.dir / LEDGER).write_text(json.dumps(book, indent=1))
    return {"results": out, "counts": done["counts"], "seconds": done["seconds"]}
