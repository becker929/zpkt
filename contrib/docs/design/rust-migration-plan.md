# `zpkt.daw` Rust Migration Plan

## Objective

Replace the Python `zpkt.daw` runtime with a single unified Rust binary (`zpkt-daw`) now that Ableton Live is retired in development. The migration eliminates Python startup overhead (~100–200 ms per CLI invocation), `multiprocessing.Pipe` audio pickling, `.npy` disk round-tripping between stages, GIL contention, and the per-block `ctypes` loop (~11,370 Python iterations per 132 s plug-in at `BLOCK = 512`), while preserving the exactness guarantees and edit-latency architecture proven in `src/zpkt/daw/`.

A secondary goal is maintaining a clean C-ABI boundary inside the native DSP crate so that once `becker929/motl` lands release builds and static library output (Epoch 3), MotL-compiled DSP modules can link into `zpkt-daw` incrementally.

## Architecture: One Binary, Three Modes

`zpkt-daw` compiles to a single executable with three execution modes:

| Mode | Replaces | Threading & Memory Model |
|---|---|---|
| `zpkt-daw render ...` | `cli.py`, `keep.ask` | Thin CLI client. Connects directly to the keeper's `AF_UNIX` socket and streams status/paths with sub-millisecond startup. |
| `zpkt-daw keep` | `keep.py`, `render.py`, `first.py`, `wav.py` | Persistent coordinator. Owns the DAG scheduler, content-addressed cache (`blake3`), decoded/resampled clip cache, in-memory `Arc<[f32]>` / `mmap` stage buffers, and APFS `clonefile` / Linux `FICLONE` WAV writer. |
| `zpkt-daw --seat` | `kept.py` (`_serve`, `Seat`, `Fork`) | Spawned per-plug-in host process. **Strictly single-threaded before `libc::fork()`** so macOS CoreFoundation and plug-in internals never deadlock when creating `fork()` marks or parallel stretch workers. |

## Crate & Module Map

```text
zpkt-daw/
├── Cargo.toml                  # workspace root
├── crates/
│   ├── zpkt-model/             # model.py, importer.py, edits.py, orders.py, plan.py, places.py, tidy.py
│   ├── zpkt-dsp/               # native.py, drumrack.py, fpu.py (+ native replacements for retired Live devices)
│   ├── zpkt-host/              # host.py, vst2.py, vst3.py (libloading, #[repr(C)] COM vtables, adaptive blocks)
│   ├── zpkt-seat/              # kept.py (Seat, Fork, marks, POSIX shm_open, single-threaded pre-fork runner)
│   ├── zpkt-engine/            # render.py, first.py, ranges.py, wav.py (continuous DAG, ring-buffer pipelines)
│   └── zpkt-cli/               # cli.py, keep.py, runs.py, logbook.py, validate.py, trust.py
```

### Key Upgrades Over the Python Implementation

1. **Zero-copy VST2/VST3 block driver (`zpkt-host`)**: Direct C/COM vtable calls over contiguous channel slices with hardware FTZ/DAZ flushing (`fpu.rs`). Steps block size up to `2048`–`4096` between MIDI/automation events for block-size-invariant plug-ins while snapping to `PARAM_BLOCK = 512` at parameter changes and `SILENCE_BLOCK = 512` in post-processing.
2. **In-chain plug-in pipelining (`zpkt-engine` + `zpkt-seat`)**: Consecutive plug-ins in a chain (e.g., `COLDFIRE -> COLDFIRE -> FlexVerb`) stream fixed-size chunks over shared-memory progress atomics or lock-free ring buffers (`rtrb`), eliminating the serial chain bottleneck on cold and full-song renders.
3. **Zero-copy shared memory in `first` / `listen` (`zpkt-seat`)**: Replaces `kept.py`'s `Pipe` pickling of `LISTEN_S = 2.0` s numpy chunks with direct writes into `song.trial` and reads from `song.new[0]` in POSIX `shm_open`, reducing IPC to small `(start, end)` control frames and replacing `0.0002–0.0003 s` sleep loops with OS wakeups (`pipe`/`kqueue`/`eventfd`).
4. **In-memory stage handoff & continuous DAG scheduling (`zpkt-engine`)**: Removes `render.py`'s `self.settle(...)` disk barrier and `as_completed` wave barrier. Downstream chains launch immediately when their last upstream stage completes; cache `.npy`/raw files persist asynchronously on background I/O threads.
5. **Cached clip resampling & compiled native DSP (`zpkt-dsp`)**: Caches decoded/resampled clips by `(path, mtime, rate, speed)` (replacing repeated `soxr.resample(..., quality="VHQ")` calls in `render.py`) and caches `KERNEL`-convolved/snapped drum samples in `drumrack.rs`. Eliminates `_moving_eq8`'s per-32-sample XML mutation and `run_compressor`'s optional-`numba` Python fallback.

## Phased Rollout & Verification Gates

Every phase is gated against existing `zpkt.daw` golden renders and `scripts/time_edits.py` so regressions are caught before cutting over.

### Phase 0: Golden Harness & Workspace Scaffold
- Stand up the Cargo workspace and a differential test runner that compares Rust output WAVs against Python `zpkt.daw` renders using the repo's `-90 dB` exactness threshold (`validate.py`).
- Capture reference stems and `time_edits.py` baselines on representative projects (plain audio, drum rack, VST2/VST3 chains, automated knobs, sidechains).
- **Gate**: `cargo test` runs the differential harness automatically on golden stems.

### Phase 1: Native DSP, Drum Rack, Clip Cache & WAV Writer (`zpkt-dsp`, `zpkt-engine` I/O)
- Port `native.py` (`Eq8` including gliding `_moving_eq8`, `StereoGain`, `Compressor2` with exact `float32` RMS state parity, plus the native devices that replaced Live in development) and `drumrack.py` (including 5-tap `KERNEL`, 6-point Lagrange, and zero-crossing `_snapped`).
- Port `wav.py` with native `libc::clonefile` (macOS) / `FICLONE` (Linux), `PEAK` chunk updates, and fast-disk symlink promotion.
- Add decoded/resampled clip cache (`soxr` C FFI or verified `rubato` parity) and expose a clean `extern "C"` boundary on `zpkt-dsp` for future MotL library drop-ins.
- **Gate**: Every native device and Drum Rack matches Python output to `-130 dB` (or exact bit parity where specified); `wav.rs` passes clone + fast-disk tests.

### Phase 2: Plug-in Hosting & In-Chain Pipelining (`zpkt-host`)
- Port `fpu.py`, `vst2.py`, and `vst3.py` to `zpkt-host` (`libloading`, `#[repr(C)]` VST2/VST3 structs, macOS `CFRunLoopRunInMode` for `SETTLE_S`).
- Implement parallel `settle` warm-up (`WARM_S = 2.07` s) across plug-ins in a chain, adaptive block sizing between events, and chunk-level ring-buffer pipelining across consecutive plug-ins.
- **Gate**: Hosted plug-ins match Python `host.py` within `-120 dB` (for deterministic plug-ins) and pass `validate.among` (for non-deterministic ones); cold chain renders beat Python `host.run_chain`.

### Phase 3: Persistent Keeper, Fork Marks & Streaming Rounds (`zpkt-seat`, `zpkt-engine`)
- Implement `zpkt-daw --seat` (strictly single-threaded pre-fork) with `libc::fork()` marks, pooled POSIX `shm_open` `Song` buffers, zero-copy `listen` / `hear` slices, and `kqueue`/`pipe` wakeups.
- Port `first.py` exponential rounds (`PIECE_S = 0.5`), `ranges.py` slice rendering, `Prover` background verification, and `keep.py` `AF_UNIX` server + thin CLI client.
- **Gate**: `time_edits.py --kept` passes all join/proof checks (`EXACT_JOIN_DB`, `JOIN_DB`) with zero hangs/crashes on macOS and faster time-to-first-audio and full-song times than Python.

### Phase 4: Control Plane, Continuous DAG & Python Removal (`zpkt-model`, `zpkt-cli`)
- Port `.als` import (`flate2` + `roxmltree`), project JSON/blob fingerprinting (`blake3`), `edits.py`/`orders.py` edit DSL, `plan.py`, `places.py`, `tidy.py`, `runs.py`, and `logbook.py`.
- Replace `render.py`'s wave barrier with a continuous ready-queue scheduler passing in-memory buffers between stages.
- Switch `zpkt daw` entrypoints to invoke `zpkt-daw` directly and retire `src/zpkt/daw/*.py`.
- **Gate**: Full project import, edit, render, and `check` workflows run end-to-end with zero Python in the DAW path.

## Key Risks & Guardrails

- **Pre-fork threading in `--seat`**: Initializing any global thread pool (`rayon`, `tokio`, or macOS GCD work) in `--seat` before `libc::fork()` will cause intermittent deadlocks inside CoreFoundation/plug-ins. Enforce single-threaded execution in `zpkt-seat` and verify with repeated stress runs of `time_edits.py --kept`.
- **Precision parity**: `native.py` mixes `float64` filter internals with `float32` output gain (`Eq8`, `StereoGain`) and `float32` RMS pole state (`Compressor2`) to match Live bit-for-bit. Preserve exact `f32`/`f64` types in `zpkt-dsp` rather than widening everything to `f64`.
- **Block-size invariance**: Only enable `2048`/`4096` adaptive blocks for plug-ins verified as block-size-invariant in `trust.json`; default unknown plug-ins to `BLOCK = 512`.
