"""Render a song spec with MotL's `song` (or `engine`, for a spec with no engine-only field) where the builder would
ask Live to bounce, and measure it as Live's bounce is measured: `zpkt build run SPEC.json --out DIR --engine CMD`.

    data = render.render(spec, Path("out"), ["python3", "-I", ".../targets/song.py"])

It touches no Live and no app. In order, each a step of build.json (kind, args, status, reply, seconds, as the app
path's steps): resolve each kit (zpkt.engine.kits), write OUT/project.txt (zpkt.engine.project), make the samples
(OUT/samples, 48 kHz WAVs: the kits' samples and the audio tracks' clip files, converted with ffmpeg once and kept
there: a file already a 48 kHz WAV the engine reads is copied), run the engine once for the mix and every stem (a
track, a group, `space` or `echo`), and measure each file with the short sheet
`render.bounce` answers with (zpkt.audio.brief.short_sheet), after the same checks (zpkt.ableton_live.audio.check_audio:
readable, finite, the length of the bars, not silent unless `silent_ok`). build.json then has the shape the app's
path writes (id, song, steps, files with each file's sheet, ok), and says `rendered_by: "engine"`, the engine's
command, what was mapped, skipped and ignored, and how many notes were dropped.

Each file gets a .json beside it, as a bounce's has (what, bars, tempo), and its sheet and bar-by-bar loudness go
into the audio log (zpkt.app.audiolog) under the set name `engine:<song>` and the source `engine`, with a
fingerprint of the project and its samples: never mixed with Live's bounces of the same song.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from zpkt.app import songbuild
from zpkt.engine import kits as kit_files
from zpkt.engine import project as projects
from zpkt.engine.kits import Kit, KitError, Sample

RATE = 48000
PROJECT = "project.txt"
SOURCE = "engine"  # the audio log's source for what the engine rendered
READABLE = ("PCM_16", "PCM_24", "FLOAT")  # the WAV sample formats the engine reads
FFMPEGS = ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")  # Homebrew's, when ffmpeg is not on PATH
OK, FAILED, REFUSED = 200, 500, 422

logger = logging.getLogger(__name__)

Convert = Callable[[Sample, Path], None]  # make a 48 kHz WAV the engine reads, at the path given
Run = Callable[[list[str]], subprocess.CompletedProcess[str]]


class EngineError(RuntimeError):
    """The engine or a conversion failed; the message says which and why."""


# ---- samples ---------------------------------------------------------------------------------------------------------


def ffmpeg() -> str:
    found = shutil.which("ffmpeg") or next((f for f in FFMPEGS if Path(f).is_file()), None)
    if found is None:
        raise EngineError("ffmpeg is not installed: it converts the kits' samples to 48 kHz")
    return found


def ready_as_is(sample: Sample) -> bool:
    """True when the sample is already a WAV the engine reads at 48 kHz and plays whole: it is copied."""
    if sample.trimmed or sample.source.suffix.lower() != ".wav":
        return False
    import soundfile as sf

    try:
        info = sf.info(str(sample.source))
    except (RuntimeError, OSError):
        return False
    return bool(info.samplerate == RATE and info.channels in (1, 2) and info.subtype in READABLE)


def convert_with_ffmpeg(sample: Sample, dst: Path) -> None:
    """The sample (its frames from start to end) as a 48 kHz 32-bit float WAV, stereo at most, with no metadata."""
    import soundfile as sf

    try:
        channels = sf.info(str(sample.source)).channels
    except (RuntimeError, OSError):
        channels = 2  # ffmpeg says what it cannot read
    trim = [
        "-af",
        f"atrim=start_sample={sample.start}" + (f":end_sample={sample.end + 1}" if sample.end is not None else ""),
    ]
    cmd = [
        ffmpeg(), "-nostdin", "-v", "error", "-y", "-i", str(sample.source),
        *(trim if sample.trimmed else []),
        *(["-ac", "2"] if channels > 2 else []),
        "-ar", str(RATE), "-c:a", "pcm_f32le", "-map_metadata", "-1", "-bitexact", "-f", "wav", str(dst),
    ]  # fmt: skip
    done = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise EngineError(f"ffmpeg could not convert {sample.source.name}: {done.stderr.strip()[:300]}")


def make_samples(samples: Mapping[str, Sample], folder: Path, convert: Convert = convert_with_ffmpeg) -> dict[str, int]:
    """Each sample the project reads, at `folder`/<its file>: kept when it is there already (its name says which
    source and frames it holds), copied when it is ready as it is, else converted. How many of each."""
    counts = {"kept": 0, "copied": 0, "converted": 0}
    for rel, sample in samples.items():
        dst = folder / rel
        if dst.is_file() and dst.stat().st_size > 44:
            counts["kept"] += 1
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.part{dst.suffix}")
        tmp.unlink(missing_ok=True)
        if ready_as_is(sample):
            shutil.copyfile(sample.source, tmp)
            counts["copied"] += 1
        else:
            convert(sample, tmp)
            counts["converted"] += 1
        tmp.replace(dst)
    return counts


# ---- the render -------------------------------------------------------------------------------------------------------


def _slug(text: str) -> str:
    """As zpkt.app.bounce_commands names a bounce."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "x"


def out_paths(out: Path, stamp: str, label: str, whats: Sequence[str], bars: Sequence[int]) -> list[Path]:
    """A new file in `out` for each of `whats`, named as a bounce is (<stamp>-<label what>-bars-<first>-<last>.wav):
    the engine writes no file that is there already."""
    paths: list[Path] = []
    for what in whats:
        base = f"{stamp}-{_slug(f'{label} {what}')}-bars-{bars[0]}-{bars[1]}"
        path, n = out / f"{base}.wav", 1
        while path in paths or path.exists() or path.with_suffix(".json").exists():
            n += 1
            path = out / f"{base}-{n}.wav"
        paths.append(path)
    return paths


def fingerprint(text: str) -> str:
    """What made the sound: the project, whose sample lines name each sample by its source's path, size, time and
    frames (kits.Sample.file_name)."""
    return f"engine:{hashlib.sha256(text.encode()).hexdigest()[:16]}"


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def render(
    spec: dict[str, Any],
    out: Path,
    engine_cmd: Sequence[str],
    *,
    libraries: Sequence[Path] | None = None,
    resolve: Callable[[str], Kit] | None = None,
    convert: Convert = convert_with_ffmpeg,
    run: Run = _run,
    audio_log: Path | None = None,
) -> dict[str, Any]:
    """Render the spec with the engine at `engine_cmd` into `out`; the build log's data (also out/build.json).
    `resolve` finds a kit by name (default: zpkt.engine.kits.resolve over `libraries`, the Core Library when None);
    `audio_log` is the audio log's file (None: nothing is logged). Raises songbuild.SpecError for a spec that
    cannot be built and songbuild.BuildFailed at the first step that fails, which build.json names."""
    problems = songbuild.check(spec, engine=True)
    if problems:
        raise songbuild.SpecError("; ".join(problems))
    if not engine_cmd:
        raise songbuild.BuildFailed("no engine: give the engine's command")
    began = time.monotonic()
    out.mkdir(parents=True, exist_ok=True)
    log = songbuild.Log(out / "build.json", spec)
    song = songbuild.song_name(spec)
    log.note(song=song, rendered_by="engine", engine=list(engine_cmd))
    find = resolve or (lambda name: kit_files.resolve(name, libraries))

    def step(
        kind: str, args: dict[str, Any], work: Callable[[], Any], shown: Callable[[Any], dict[str, Any]] | None = None
    ) -> Any:
        t0 = time.monotonic()
        try:
            got = work()
        except (KitError, projects.ProjectError, EngineError, ValueError, TypeError, OSError) as exc:
            plain = isinstance(exc, KitError | projects.ProjectError | EngineError)
            error = str(exc) if plain else f"{type(exc).__name__}: {exc}"
            log.step(kind, args, FAILED, {"error": error}, time.monotonic() - t0)
            log.note(ok=False, failed_at=kind, error=error[:600])
            raise songbuild.BuildFailed(f"{kind} failed: {error[:300]}") from exc
        log.step(kind, args, OK, shown(got) if shown else got, time.monotonic() - t0)
        return got

    def kit_said(kit: Kit) -> dict[str, Any]:
        return {"file": str(kit.file), "pads": len(kit.pads)}

    kits: dict[str, Kit] = {}
    for name in dict.fromkeys(str(t["kit"]) for t in spec["tracks"] if t.get("kit")):
        kits[name] = step("engine.kit", {"kit": name}, functools.partial(find, name), kit_said)

    def write_project() -> projects.Project:
        made = projects.project(spec, kits)
        (out / PROJECT).write_text(made.text)
        return made

    made: projects.Project = step(
        "engine.project",
        {"file": PROJECT},
        write_project,
        lambda m: {
            "lines": m.text.count("\n"),
            "notes": m.report["notes"],
            "clips": m.report["clips"],
            "samples": len(m.samples),
        },
    )
    played = {t: k["pads_played"] for t, k in made.report["kits"].items()}
    log.note(
        project=PROJECT,
        tracks=made.report["tracks"],
        kits={t: {"kit": k["kit"], **kits[k["kit"]].summary(played[t])} for t, k in made.report["kits"].items()},
        notes=made.report["notes"],
        clips=made.report["clips"],
        dropped_notes=made.report["dropped_notes"],
        mapped=made.report["mapped"],
        skipped=made.report["skipped"],
        ignored=list(
            dict.fromkeys(
                f"{k['kit']}: {line}"
                for t, k in made.report["kits"].items()
                for line in kits[k["kit"]].left_out(played[t])
            )
        ),
        said=made.report["said"],
    )
    step("engine.samples", {"folder": projects.SAMPLES}, lambda: make_samples(made.samples, out, convert))

    bounce = spec.get("bounce") or {}
    bars = [int(b) for b in bounce.get("bars", [1, spec["bars"]])]
    whats = ["mix", *(str(s) for s in bounce.get("stems") or [])]
    paths = out_paths(out, time.strftime("%Y%m%d-%H%M%S"), str(spec["id"]), whats, bars)
    names = made.report["tracks"]
    cmd = [*engine_cmd, str(out / PROJECT), str(paths[0])]
    for what, path in zip(whats[1:], paths[1:], strict=True):
        cmd += [names.get(what, what), str(path)]  # a track's engine name, or a return's own

    def engine() -> dict[str, Any]:
        done = run(cmd)
        said = (done.stdout or "").strip() or (done.stderr or "").strip()
        if done.returncode != 0:
            raise EngineError(f"the engine stopped (exit {done.returncode}): {said[:300]}")
        return {"ok": True, "said": said[:300]}

    t0 = time.monotonic()
    log.note(command=cmd)
    step("engine.render", {"what": whats, "bars": bars}, engine)
    render_s = round(time.monotonic() - t0, 1)
    t0 = time.monotonic()
    files, refused = measure(spec, song, list(zip(whats, paths, strict=True)), bars, made, bounce, audio_log)
    reply = {"ok": refused is None, "files": [f["copied"] for f in files], **({"error": refused} if refused else {})}
    log.step("engine.measure", {"files": len(files)}, REFUSED if refused else OK, reply, time.monotonic() - t0)
    if refused is not None:
        log.note(ok=False, failed_at="engine.measure", error=refused[:600], files=files)
        raise songbuild.BuildFailed(f"engine.measure refused: {refused[:300]}")
    log.note(
        ok=True,
        files=files,
        render_s=render_s,
        took_s=round(time.monotonic() - began, 1),
        finished=time.strftime("%Y-%m-%d %H:%M:%S"),
    )
    return log.data


def measure(
    spec: dict[str, Any],
    song: str,
    outputs: list[tuple[str, Path]],
    bars: list[int],
    made: projects.Project,
    bounce: Mapping[str, Any],
    audio_log: Path | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Each file's entry as render.bounce answers it ({what, file, bars, **sheet}, and `copied`, its name in OUT);
    the first refusal, in words, or None."""
    from zpkt.ableton_live import audio as live_audio
    from zpkt.audio import brief

    tempo = float(projects.tempo_text(float(spec["tempo"])))
    beats = (bars[1] - bars[0] + 1) * projects.BEATS_PER_BAR
    seconds = beats * 60.0 / tempo
    state = fingerprint(made.text)
    files: list[dict[str, Any]] = []
    for what, path in outputs:
        meta = {
            "what": what,
            "bars": bars,
            "start_beat": (bars[0] - 1) * projects.BEATS_PER_BAR,
            "length_beats": beats,
            "tempo": tempo,
            "beats_per_bar": projects.BEATS_PER_BAR,
            "set": f"engine:{song}",
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "state": state,
            "rendered_by": "engine",
        }
        path.with_suffix(".json").write_text(json.dumps(meta))
        try:
            live_audio.check_audio(path, seconds=seconds, silent_ok=bool(bounce.get("silent_ok")))
            wrong = None
        except live_audio.AudioError as exc:
            wrong = str(exc)
        try:
            sheet = brief.short_sheet(path)
        except brief.BriefError as exc:
            wrong, sheet = wrong or f"{path.name}: could not be measured ({exc})", {}
        files.append(
            {"what": what, "file": str(path), "bars": bars, **sheet, "copied": path.name}
            | ({"refused": wrong} if wrong else {})
        )
        if wrong:
            hint = " (if silence is expected, say silent_ok in the spec's bounce)" if "silent" in wrong else ""
            return files, f"the render of {what} was refused: {wrong}{hint}"
        if audio_log is not None:
            try:
                _logged(audio_log, f"engine:{song}", path, meta, sheet)
            except Exception as exc:  # the log is never in the way of the render (as a bounce's, bounce_commands)
                logger.error("engine: %s was not written to the audio log (%s: %s)", path.name, type(exc).__name__, exc)
    return files, None


def _logged(file: Path, set_name: str, path: Path, meta: dict[str, Any], sheet: dict[str, Any]) -> None:
    """The file's sheet and its loudness bar by bar into the audio log, as a bounce's are."""
    from zpkt.app import audiolog
    from zpkt.audio import brief

    log = audiolog.AudioLog(file)
    what, state, bars = str(meta["what"]), str(meta["state"]), meta["bars"]
    log.add_reading(
        set_name=set_name, what=what, source=SOURCE, detail="summary", numbers=sheet, file=str(path), bars=bars,
        state=state,
    )  # fmt: skip
    x, sr = brief.read(path)
    bar_s = meta["beats_per_bar"] * 60.0 / meta["tempo"]
    log.add_blocks(
        set_name=set_name, what=what, state=state, source=SOURCE, bars=audiolog.bar_blocks(x, sr, int(bars[0]), bar_s)
    )


def run_file(
    spec_path: Path,
    out: Path,
    engine_cmd: Sequence[str],
    *,
    libraries: Sequence[Path] | None = None,
    audio_log: Path | None = None,
    convert: Convert = convert_with_ffmpeg,
) -> dict[str, Any]:
    """`zpkt build run SPEC.json --out DIR --engine CMD`: the spec at `spec_path`, rendered into `out`. A clip's
    `file` that is not absolute is relative to the spec's folder (OUT/spec.json keeps it as written)."""
    spec = json.loads(spec_path.read_text())
    out.mkdir(parents=True, exist_ok=True)
    (out / "spec.json").write_text(json.dumps(spec, indent=1))
    resolved = with_files_from(spec, spec_path.parent)
    return render(resolved, out, engine_cmd, libraries=libraries, audio_log=audio_log, convert=convert)


def with_files_from(spec: Any, folder: Path) -> Any:
    """The spec with each clip's relative `file` made absolute from `folder`; anything else as it is."""
    if not isinstance(spec, dict) or not isinstance(spec.get("tracks"), list):
        return spec
    tracks = []
    for t in spec["tracks"]:
        clips = t.get("clips") if isinstance(t, dict) else None
        if isinstance(clips, list):
            t = {**t, "clips": [_from(c, folder) for c in clips]}
        tracks.append(t)
    return {**spec, "tracks": tracks}


def _from(clip: Any, folder: Path) -> Any:
    if not isinstance(clip, dict) or not isinstance(clip.get("file"), str):
        return clip
    file = Path(clip["file"]).expanduser()
    return {**clip, "file": str(file if file.is_absolute() else (folder / file).resolve())}
