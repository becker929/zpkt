"""What do the effects cost in the Serum 2 patches of the songs, and what do as many voices cost in Serum's own first
patch? Used by night/73-*.sh, after song_serum.py, which says what is read and printed: numbers only, no names.
"""

from __future__ import annotations

import base64
import re
import time
from typing import Any

from song_serum import SERUM, ask, effects, patches

BLANK = {"kind": "vst3", "name": "Serum 2", "path": SERUM}
OSCS = ["A Enable", "B Enable", "C Enable"]
LATE = 420.0


def pace(title: str, device: Any, state: bytes, wanted: list[str], moves: list[tuple[int, float]]) -> bool:
    rows, wrong = ask({"device": device, "state": base64.b64encode(state).decode(), "notes": wanted, "moves": moves})
    said = [f"{r['what']} {r['cpu']:.1f} ({r['peak']:.0f} dB)" for r in rows]
    print(f"  {title}: {'; '.join([*said, wrong] if wrong else said)}", flush=True)
    return bool(rows)


def bare(state: bytes, still: bool = False) -> bytes:
    """The patch without its effects, and without the modulations that move them (Serum refuses a state that names an
    effect that is not there). `still`: without any modulation."""
    from zpkt.ableton_live.serum2 import state as st

    blob = st.decode(state)
    for held, k in reversed(effects(blob.data)):
        del held[k]
    for key in [k for k in blob.data if str(k).startswith("ModSlot")]:
        if still or str(blob.data[key].get("destModuleTypeString", "")).upper().startswith("FX"):
            del blob.data[key]
    return st.encode(blob)


def shape(data: dict[str, Any]) -> tuple[str, str]:
    """(what makes two patches alike, numbers that say how many voices sound and of what kind)"""
    alike, said = [], []
    for key in sorted(data, key=str):
        part = data[key]
        if re.match(r"ModSlot|FXRack", str(key)) or not isinstance(part, dict):
            continue
        plain = part.get("plainParams")
        knobs = {k: v for k, v in plain.items() if isinstance(v, (int, float))} if isinstance(plain, dict) else {}
        if str(key).startswith("Oscillator"):
            own = {k: v for k, v in part.items() if isinstance(v, (int, float))}
            said.append(f"{key} {own or ''}")
            alike.append(f"{key}{knobs.get('kParamEnable')}{knobs.get('kParamUnison')}")
        if str(key) in ("Env0", "Global0", "Envelope0"):
            said.append(f"{key} " + ", ".join(f"{k.removeprefix('kParam')} {v:g}" for k, v in knobs.items()))
        if str(key).startswith("VoiceFilter"):
            said.append(
                f"{key} " + ", ".join(f"{k.removeprefix('kParam')} {v:g}" for k, v in knobs.items() if "ype" in k)
            )
    kinds = [held[k].get("type") for held, k in effects(data)]
    return f"{alike}{kinds}", "; ".join(said)[:700]


def main() -> None:
    from zpkt.ableton_live.serum2 import state as st

    began = time.perf_counter()
    turned = {"A Unison": 2, "B Unison": 2, "C Unison": 2, "Env 1 Release": 2000}
    rows, wrong = ask({"ids": True, "aims": turned, "names": OSCS})
    if not rows:
        print(f"Serum's knobs: {wrong}")
        return
    ids, aims = rows[0]["ids"], rows[0]["aims"]
    print("Serum's own first patch, times real time by processor time. As many parts as the songs' patches have:")
    filters = [(ids["Filter 1 On"], 1.0), (ids["Filter 2 On"], 1.0)]
    long = [(ids["Env 1 Release"], aims["Env 1 Release"])]
    three = [(ids[n], 1.0) for n in OSCS]
    double = [(ids[n], aims[n]) for n in ("A Unison", "B Unison", "C Unison")]
    for title, moves in {
        "1 oscillator, release 2 s": long,
        "1 oscillator, 2 filters, release 2 s": long + filters,
        "3 oscillators, release 2 s": long + three,
        "3 oscillators, 2 filters, release 2 s": long + three + filters,
        "3 oscillators of unison 2, 2 filters, release 2 s": long + three + double + filters,
    }.items():
        pace(title, BLANK, b"", ["mixed"], moves)

    seen: set[str] = set()
    for k, (device, state, _n) in enumerate(patches()):
        if time.perf_counter() - began > LATE:
            print("no time for the rest")
            break
        try:
            alike, said = shape(st.decode(state).data)
            if alike in seen:
                print(f"patch {k + 1}: made like one above")
                continue
            seen.add(alike)
            print(f"patch {k + 1}, after {time.perf_counter() - began:.0f} s: {said}", flush=True)
            off = [(ids["Filter 1 On"], 0.0), (ids["Filter 2 On"], 0.0)]
            pace("as it is", device, state, ["mixed", "none", "none"], [])
            if pace("without effects", device, bare(state), ["mixed", "held", "none", "none"], []):
                pace("without effects and filters", device, bare(state), ["mixed"], off)
            else:
                pace("without effects and modulations", device, bare(state, True), ["mixed", "none", "none"], [])
        except Exception as exc:
            print(f"  could not be tried: {type(exc).__name__}")


if __name__ == "__main__":
    main()
