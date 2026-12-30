"""Made-up songs for tests: every kind of clip, fader, send, bus and envelope, and Live's devices that are ours.

`song(folder, seed)` answers a project that needs no plug-in, and with `toys` one that has the tests' own (`toy.build`:
the effect and the instrument) and Drum Racks too. The same seed gives the same song.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from tests.daw import toy
from zpkt.daw.model import MAIN_ID, Project

Toys = tuple[Path, Path]
RATES = (44100, 44100, 48000, 96000, 22050)
BEATS = 16.0


def sounds(folder: Path, here: np.random.Generator, count: int = 5) -> list[tuple[Path, float]]:
    """Files to play, each with its length: hits, noise and a tone, in one or two sides, at several rates."""
    out = []
    for n in range(count):
        rate, sides = int(here.choice(RATES)), int(here.integers(1, 3))
        seconds = float(here.uniform(0.3, 5.0))
        t = np.arange(int(seconds * rate)) / rate
        tone = np.sin(2 * np.pi * here.uniform(50, 2000) * t)
        hits = np.exp(-((t * here.uniform(1.0, 4.0)) % 1.0) * 12) * here.standard_normal((sides, len(t)))
        sound = 0.4 * hits + 0.2 * tone
        kind = "WAV" if n % 3 else "AIFF"
        file = folder / f"sound {n}.{kind.lower()}"
        sf.write(file, sound.T, rate, format=kind, subtype=str(here.choice(["PCM_16", "PCM_24", "FLOAT"])))
        out.append((file, seconds))
    return out


def clips(here: np.random.Generator, files: list[tuple[Path, float]], tempo: float) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    beat = 0.0
    while beat < BEATS and len(out) < 12:
        if here.random() < 0.4:
            beat += float(here.choice([0.25, 1.0, 1 / 3]))
        length = float(here.choice([0.02, 0.25, 0.5, 1.0, 2.0, 4.0, 1.37]))
        file, seconds = files[here.integers(len(files))]
        from_s = float(here.uniform(0, seconds * 0.6)) if here.random() < 0.6 else 0.0
        kind = here.choice(
            ["plain", "pitched", "warped", "looped", "sliced", "stretched"], p=[0.6, 0.08, 0.08, 0.08, 0.08, 0.08]
        )
        clip: dict[str, Any] = {
            "kind": "audio", "name": file.stem, "file": str(file), "start": beat, "end": beat + length, "warped": False,
            "mode": 0, "from_s": from_s, "to_s": min(seconds, from_s + length * 60 / tempo),
            "gain": float(here.uniform(0.2, 1.4)), "pitch": 0.0, "fade_in": 0.0, "fade_out": 0.0, "edge_in": True,
            "edge_out": True, "fades": True, "loop": False, "rel": 0.0, "bpm": None, "at_s": 0.0, "free": False,
            "stretchable": False, "plain": True,
        }  # fmt: skip
        if here.random() < 0.3:
            clip |= {"edge_in": False, "fade_in": float(here.uniform(0.0, 0.1))}
        if here.random() < 0.3:
            clip |= {"edge_out": False, "fade_out": float(here.uniform(0.0, 0.1))}
        if kind != "plain":
            clip |= {"free": True, "fades": bool(here.random() < 0.6)}
        if kind == "pitched":
            clip["pitch"] = float(here.integers(-12, 13))
        elif kind != "plain":
            bpm = tempo if kind not in ("sliced", "stretched") else tempo * float(here.uniform(0.8, 1.25))
            turn = float(here.choice([0.5, 1.0, 1.5]))
            clip |= {"warped": True, "bpm": bpm, "from_s": 0.0, "to_s": turn if kind == "looped" else length,
                     "loop": bool(kind == "looped"), "rel": 0.25 if kind == "looped" else 0.0,
                     "at_s": float(here.uniform(-0.3, 0.1)), "stretch": kind in ("sliced", "stretched"),
                     "mode": 0 if kind == "sliced" else 4,
                     "pitch": float(here.integers(-5, 6)) if kind == "stretched" else 0.0}  # fmt: skip
        out.append(clip)
        beat += length
    return out


def eq(here: np.random.Generator) -> dict[str, Any]:
    def bands() -> list[dict[str, Any]]:
        return [
            {"mode": int(mode), "freq": float(10 ** here.uniform(1.6, 4.2)), "gain": float(here.uniform(-9, 9)),
             "q": float(10 ** here.uniform(-0.5, 0.6))}
            for mode in here.permutation(8)[: here.integers(1, 5)]
        ]  # fmt: skip

    return {"device": "Eq8", "channels": int(here.integers(0, 3)), "scale": 1.0, "gain_db": 0.0, "adaptive": True,
            "factor": 1.12, "shelves": False, "legacy": False, "bands": bands(), "bands_b": bands()}  # fmt: skip


def utility(here: np.random.Generator) -> dict[str, Any]:
    return {"device": "StereoGain", "dc": False, "invert_l": False, "invert_r": False, "channels": 1,
            "width": float(here.uniform(0, 2)), "ms_on": False, "ms": 1.0, "mono": bool(here.random() < 0.2),
            "bass_mono": bool(here.random() < 0.3), "bass_freq": 120.0, "balance": float(here.uniform(-1, 1)),
            "gain": float(here.uniform(0.3, 1.5)), "mute": False}  # fmt: skip


def compressor(here: np.random.Generator) -> dict[str, Any]:
    return {"device": "Compressor2", "threshold": float(here.uniform(0.02, 0.5)), "ratio": float(here.uniform(1, 9)),
            "attack": 1.0, "release": 30.0, "knee": 6.0, "peak": bool(here.random() < 0.5), "look": 0, "gain": 0.0,
            "makeup": True, "wet": 1.0, "key_cut": None}  # fmt: skip


def plugin(here: np.random.Generator, project: Project, index: int, file: Path, instrument: bool) -> dict[str, Any]:
    made: dict[str, Any] = dict(toy.device(
        file, project.dir / "blobs", feedback=float(here.choice([0.0, 0.3, 0.6])), motion=float(here.choice([0.0, 0.4])),
        delay=int(here.choice([1, 50, 700])),
    ))  # fmt: skip
    made |= {"index": index, "on": True, "automated": False, "role": "instrument" if instrument else "audio"}
    made |= {"name": "toy synth" if instrument else "toy", "print": f"{made['state']} {instrument}"}
    made["xml"] = project.put(b"<PluginDevice><On><Manual Value='true'/></On></PluginDevice>")
    if here.random() < 0.3:
        move = {"path": None, "param": 0, "step": False, "events": envelope(here, lambda: float(here.uniform(0, 0.7)))}
        made |= {"automated": True, "followed": True, "moves": [move]}
    elif here.random() < 0.15 and not instrument:
        made |= {"automated": True, "followed": True, "switch": envelope(here, lambda: bool(here.random() < 0.5))}
    return made


def native(here: np.random.Generator, project: Project, index: int, keys: list[int]) -> dict[str, Any]:
    made = [eq, utility, compressor][here.integers(3)](here)
    tag = made["device"]
    xml = project.put(f"<{tag} n='{here.integers(1 << 30)}'/>".encode())
    device: dict[str, Any] = {
        "kind": "live", "tag": tag, "name": tag, "on": bool(here.random() < 0.9), "index": index, "xml": xml,
        "print": xml[:40], "automated": False, "role": "audio", "native": made,
    }  # fmt: skip
    if tag == "Compressor2" and keys and here.random() < 0.6:
        made["keyed"] = True
        device["key"] = {"track": int(here.choice(keys)), "tap": str(here.choice(["PostFxOut", "TrackOut"]))}
    if here.random() < 0.15:
        device |= {"automated": True, "followed": True, "switch": envelope(here, lambda: bool(here.random() < 0.5))}
    return device


def devices(
    here: np.random.Generator, project: Project, keys: list[int], toys: Toys | None = None, first: int = 0
) -> list[dict[str, Any]]:
    out = []
    for n in range(first, first + int(here.integers(0, 4))):
        if toys and here.random() < 0.35:
            out.append(plugin(here, project, n, toys[0], False))
        elif toys and here.random() < 0.1:
            chains = [[native(here, project, 0, [])], [plugin(here, project, 0, toys[0], False)]]
            for chain in chains:  # an envelope on a device's switch is not for one inside a rack
                chain[0].pop("switch", None)
            out.append({"kind": "parallel", "tag": "", "name": "side by side", "on": True, "index": n, "xml": "side",
                        "print": f"side {here.integers(1 << 30)}", "automated": False, "role": "audio",
                        "parallel": chains})  # fmt: skip
        else:
            out.append(native(here, project, n, keys))
    return out


def rack(
    here: np.random.Generator, project: Project, files: list[tuple[Path, float]], toys: Toys, deep: bool = False
) -> dict[str, Any]:
    """A Drum Rack's pads, one of them a rack itself."""
    pads = []
    for k in range(int(here.integers(1, 5))):
        file, seconds = files[here.integers(len(files))]
        pad: dict[str, Any] = {
            "name": file.stem, "note": 36 + k if not deep or k else None, "plays": int(here.integers(55, 66)),
            "volume": float(here.uniform(0.3, 1.2)), "devices": [],
            "simpler": {"file": str(file), "start": int(here.integers(0, 2000)), "end": int(seconds * 22050),
                        "root": 60, "transpose": float(here.choice([0.0, 3.0, -7.5])), "volume_db": -12.0,
                        "velocity": float(here.uniform(0, 1)), "fade_out_ms": float(here.choice([0.0, 20.0])),
                        "snap": bool(here.random() < 0.5)},
        }  # fmt: skip
        if here.random() < 0.4:
            pad["devices"] = [native(here, project, 0, []), plugin(here, project, 1, toys[0], False)]
        if here.random() < 0.2:
            pad["switch"] = envelope(here, lambda: bool(here.random() < 0.6))
        if not deep and here.random() < 0.25:
            pad["rack"] = rack(here, project, files, toys, deep=True)
        pads.append(pad)
    return {"pads": pads}


def notes(here: np.random.Generator) -> list[dict[str, Any]]:
    out, beat = [], 0.0
    while beat < BEATS:
        long, loop = float(here.choice([4.0, 8.0, 3.5])), float(here.choice([4.0, 2.0]))
        row = [[int(here.integers(36, 41)), float(here.integers(0, 16)) / 4 + float(here.choice([0.0, 0.03])),
                float(here.choice([0.25, 1.0])), float(here.integers(20, 128))] for _ in range(here.integers(1, 9))]  # fmt: skip
        out.append({"kind": "midi", "name": "", "start": beat, "end": beat + long, "loop_start": 0.0, "loop_end": loop,
                    "start_rel": float(here.choice([0.0, 0.5])), "loop_on": bool(here.random() < 0.7),
                    "notes": sorted(row, key=lambda n: (n[1], n[0]))})  # fmt: skip
        beat += long + float(here.choice([0.0, 2.0]))
    return out


def instrument(
    here: np.random.Generator, project: Project, files: list[tuple[Path, float]], toys: Toys
) -> dict[str, Any]:
    if here.random() < 0.5:
        return plugin(here, project, 0, toys[1], True)
    pads = rack(here, project, files, toys)
    name = f"rack {here.integers(1 << 30)}"
    return {"kind": "live", "tag": "DrumGroupDevice", "name": "Drums", "on": True, "index": 0, "xml": name,
            "print": name, "automated": False, "role": "instrument", "rack": pads}  # fmt: skip


def envelope(here: np.random.Generator, value: Any) -> list[list[Any]]:
    beats = sorted(float(here.choice(np.arange(0, 64)) / 4) for _ in range(int(here.integers(1, 6))))
    first = value()
    # Live puts a point before the song too. It says what the value is until the first one.
    return [[-63072000.0, first], [beats[0], first], *([beat, value()] for beat in beats[1:])]


def track(here: np.random.Generator, project: Project, ident: int, name: str, kind: str, **more: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": ident, "name": name, "kind": kind, "group": -1, "out": "main",
        "volume": float(here.choice([1.0, 0.0, here.uniform(0.1, 1.9)], p=[0.4, 0.05, 0.55])),
        "pan": float(here.choice([0.0, here.uniform(-1, 1)])), "on": bool(here.random() < 0.95), "sends": [],
        "clips": [], "devices": [], "xml": project.put(f"<Track n='{ident}'/>".encode()), "print": f"print {name}",
        "flags": [], **more,
    }  # fmt: skip
    if here.random() < 0.3:
        moves = {"volume": lambda: float(here.uniform(0, 1.5)), "pan": lambda: float(here.uniform(-1, 1)),
                 "on": lambda: bool(here.random() < 0.6)}  # fmt: skip
        out["moves"] = {what: envelope(here, how) for what, how in moves.items() if here.random() < 0.6}
    return out


def song(folder: Path, seed: int, tracks: int = 6, toys: Toys | None = None) -> Project:
    here = np.random.default_rng(seed)
    folder.mkdir(parents=True, exist_ok=True)
    tempo = float(here.choice([120.0, 93.7, 140.0]))
    project = Project.new(folder / f"song {seed}", f"song {seed}", tempo)
    files = sounds(folder, here)
    rows: list[dict[str, Any]] = []
    for n in range(tracks):
        plays = toys is not None and n % 2 == 1
        row = track(here, project, n + 1, f"Track {n + 1}", "midi" if plays else "audio")
        row["clips"] = notes(here) if plays else clips(here, files, tempo)
        row["out"] = str(here.choice(["main", "track:20", "group"], p=[0.5, 0.25, 0.25]))
        row["group"] = 21 if row["out"] == "group" else -1
        row["sends"] = [float(here.choice([0.0, here.uniform(0.1, 1)])) for _ in range(2)]
        if here.random() < 0.3:
            row["send_moves"] = {"0": envelope(here, lambda: float(here.uniform(0, 1)))}
        keys = [k["id"] for k in rows]
        if toys is not None and plays:
            row["devices"] = [instrument(here, project, files, toys), *devices(here, project, keys, toys, 1)]
        else:
            row["devices"] = devices(here, project, keys, toys)
        rows.append(row)
    rows.append(
        track(here, project, 20, "Bus", "audio", sends=[0.0, 0.3], devices=devices(here, project, [1, 2], toys))
    )
    rows.append(track(here, project, 21, "Drums", "group", sends=[0.2, 0.0], devices=devices(here, project, [1], toys)))
    rows.append(
        track(
            here, project, 30, "Room", "return", pre=bool(here.random() < 0.5), devices=devices(here, project, [], toys)
        )
    )
    rows.append(track(here, project, 31, "Dirt", "return", pre=False, out=str(here.choice(["main", "track:20"])),
                      devices=devices(here, project, [], toys)))  # fmt: skip
    rows.append(track(here, project, MAIN_ID, "Main", "main", devices=devices(here, project, [], toys)))
    project.data["tracks"] = rows
    project.save()
    return project
