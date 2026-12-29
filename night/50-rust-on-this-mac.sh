#!/bin/bash
# at most 10 minutes
# Is cargo here, does the Rust code build, do its EQ and compressor round as Python's do on this processor, and does any
# project hold an Audio Unit. It changes nothing: it works in a folder of its own in /tmp, and deletes it.
set -u
MAIN="$(dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-rust-50
trap 'rm -rf "$WORK"' EXIT
rm -rf "$WORK" && mkdir -p "$WORK"
export PATH="$PATH:$HOME/.cargo/bin:/opt/homebrew/bin" CARGO_TARGET_DIR="$WORK/target"
uname -m; sw_vers -productVersion 2>/dev/null; sysctl -n machdep.cpu.brand_string 2>/dev/null
if command -v cargo >/dev/null; then cargo --version; rustc --version; else echo "cargo: not here"; fi
git -C "$MAIN" fetch -q origin rust-own-devices && git -C "$MAIN" archive FETCH_HEAD | tar -x -C "$WORK"
git -C "$MAIN" rev-parse --short FETCH_HEAD
if command -v cargo >/dev/null; then
  began=$(date +%s)
  (cd "$WORK/zpkt-daw" && cargo build --release --locked 2>&1 | tail -4)
  echo "build: $(($(date +%s) - began)) s"
  began=$(date +%s)
  (cd "$WORK/zpkt-daw" && cargo test --release --locked 2>&1 | grep -E "^test result|FAILED|panicked" | sort | uniq -c | head -20)
  echo "tests: $(($(date +%s) - began)) s"
fi
cd "$WORK" || exit 1
ZPKT_DSP="$WORK/target/release/libzpkt_dsp.dylib"
[ -f "$ZPKT_DSP" ] || ZPKT_DSP="$WORK/target/release/libzpkt_dsp.so"
export ZPKT_DSP PYTHONPATH="$WORK/src:$WORK"
"${PY:-$MAIN/.venv/bin/python}" - <<'PY'
import collections, hashlib, json, sys
import numpy as np
from zpkt.daw import dsp, native, runs

try:
    kinds, native_ones, sets = collections.Counter(), collections.Counter(), 0
    for folder in runs.projects().values():
        data = json.loads((folder / "project.json").read_text())
        sets += 1
        for track in data["tracks"]:
            for device in track["devices"]:
                kinds[device["kind"]] += 1
                if device.get("native"):
                    native_ones[device["native"]["device"]] += 1
    print(f"{sets} projects, devices by kind: {dict(kinds)}; ours of Live's: {dict(native_ones)}")
except Exception as exc:
    print("projects:", type(exc).__name__)

if not dsp.lib():
    sys.exit("the Rust library is not there")
here = np.random.default_rng(5)
RATE = 44100
sound = np.asarray(here.standard_normal((2, 20 * RATE)) * 0.3, dtype=np.float32)
key = np.asarray(here.standard_normal((2, 20 * RATE)) * 0.3, dtype=np.float32)


def bands():
    return [{"mode": int(m), "freq": float(10 ** here.uniform(1.6, 4.2)), "gain": float(here.uniform(-12, 12)),
             "q": float(10 ** here.uniform(-0.5, 0.8))} for m in here.permutation(8)[:5]]


def eq(**more):
    return {"device": "Eq8", "channels": 0, "scale": 1.0, "gain_db": 0.0, "adaptive": True, "factor": 1.12,
            "shelves": False, "legacy": False, "bands": bands(), "bands_b": bands(), **more}


def comp(**more):
    return {"device": "Compressor2", "threshold": 0.1, "ratio": 4.0, "attack": 1.0, "release": 30.0, "knee": 6.0,
            "peak": False, "look": 0, "gain": 0.0, "makeup": True, "wet": 1.0, "key_cut": None, **more}


def util(**more):
    return {"device": "StereoGain", "dc": False, "invert_l": False, "invert_r": False, "channels": 1, "width": 1.0,
            "ms_on": False, "ms": 1.0, "mono": False, "bass_mono": False, "bass_freq": 120.0, "balance": 0.0,
            "gain": 0.7, "mute": False, **more}


CASES = {**{f"eq {n}": eq() for n in range(6)}, "eq m/s": eq(channels=2, scale=0.5), "comp rms": comp(),
         "comp peak": comp(peak=True), "comp slow": comp(attack=30.0, release=300.0, ratio=2.0),
         "utility": util(), "utility wide": util(width=1.6, balance=0.3), "bass mono": util(bass_mono=True)}
worst = -999.0
for name, settings in CASES.items():
    device = {"name": name, "kind": "live", "tag": settings["device"], "native": settings}
    rust = native.run_device(device, sound, RATE, 120.0, 0.0)
    held, dsp.lib = dsp.lib, lambda: None
    python = native.run_device(device, sound, RATE, 120.0, 0.0)
    dsp.lib = held
    apart, loud = float(np.abs(rust - python).max()), float(np.abs(python).max())
    db = 20 * np.log10(apart / loud) if apart else -999.0
    worst = max(worst, db)
    print(f"{name}: {100 * np.mean(rust != python):.4f} % of samples differ, worst {db:.0f} dB, "
          f"rust {hashlib.sha256(rust.tobytes()).hexdigest()[:12]}, python {hashlib.sha256(python.tobytes()).hexdigest()[:12]}")
print(f"worst of all: {worst:.0f} dB (the bar is -130)")
PY
echo "done"
