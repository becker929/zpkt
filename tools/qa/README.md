# Space-Time Xvfb Container Chaos QA Harness (v2)

Standalone local GUI + server coverage-guided chaos framework for `zpkt pages` (`/daw/chat`).
No pytest, no cloud API calls, no internet inside test containers (`--network=none`).

## Architecture

Each container runs:
- **Virtual display:** `Xvfb :99` (430x932 phone viewport) + visible `chromium` hosting `--sessions N` isolated `BrowserContext` tabs driven over Chrome DevTools Protocol (`container/cdp.py`).
- **System under test:** `N` isolated Rust `zpkt pages` instances (each with two songs, starter templates, and a reference WAV).
- **Fault proxy (`container/proxy.py`):** Per-session reverse proxy injecting latency, dropped connections, and synthetic 503s (`X-QA-Injected-Fault: 1`) while recording canonical `(route, outcome)` coverage counts.
- **Hostile mock model (`container/mock_model.py`):** Local OpenRouter SSE stand-in (`ZPKT_CHAT_STAND_IN`) supporting single edits, multi-reading A/B pools, slow streaming, malformed JSONL, empty replies, HTTP 429/500, mid-stream disconnects, and unknown-track hallucinations at $0.00 cost.
- **Six Oracles:**
  1. **Hard faults:** Uncaught JS exceptions, `console.error`, real server 5xx, or unexpected `zpkt` process crash.
  2. **Liveness:** Action triggered, then UI fails to settle within budget.
  3. **Client-server divergence:** Live DOM compared against ground-truth `/daw/chat/whole` and `project.json`.
  4. **Audio/Player:** Finite `Player.position()` and no permanent `wanted && !playing` deadlock.
  5. **Crash durability:** After `SIGKILL` + restart of `zpkt pages`, `project.json` parses cleanly and no turn remains stuck in `thinking`.
  6. **Memory/DOM leak:** CDP `Performance.getMetrics` JS heap (<300 MB) and live DOM node count (<12,000).
- **4-Axis Chaos Coverage (`container/coverage.py`):**
  1. **V8 Precise JS Coverage** via CDP `Profiler.takePreciseCoverage` across `chat.js`, `chat-api.js`, `player.js`, `whole.js`, `timeline.js`.
  2. **UI State × Action Matrix** (50 valid state-action pairs across chat, Song tab, clip dialog, versions modal, song switching, stop, keyboard nav).
  3. **Endpoint × Chaos-Mode Matrix** (all 17 routes × fault buckets + 9 hostile AI modes + 3 `SIGKILL` crash points).
  4. **Oracle Depth & Throughput** (actions/hr).
- **Coverage-guided waves (`--waves N`):** After each wave, `pool.py` merges coverage across all sessions and writes a `bias_wN.json` weight vector targeting the least-covered cells in the next wave.
- **Flight recorder:** Optional 60-second Xvfb MP4 ring buffer (`ffmpeg`), append-only `events.jsonl`, server/proxy/console/model logs, screenshot, and `replay.json` — dumped only when an oracle trips (or with `--always-save`).

## Usage

Build the image once:
```bash
docker build -t zpkt-qa:latest -f tools/qa/Dockerfile .
```

Run a multi-wave 10× coverage-guided chaos campaign:
```bash
python3 tools/qa/pool.py \
  --out-dir /path/to/qa-runs \
  --resource swarm \
  --time human,brisk,turbo,turbo \
  --workloads golden+perturbed+markov,perturbed+markov+sigkill,perturbed+perturbed+markov,golden+perturbed+sigkill \
  --instances 4 \
  --sessions 3 \
  --waves 3 \
  --duration 90 \
  --no-video
```

Profiles:
- `--resource`: `tight` (0.5 CPU / 896 MB / 1x), `phone` (1.0 CPU / 1 GB / 1x), `swarm` (2.0 CPU / 1.75 GB / 3x), `roomy` (2.0 CPU / 2 GB / 3x)
- `--time`: `human` (1x speed), `brisk` (3x speed), `turbo` (8x speed), `overnight` (1x / 600s)
- `--workloads`: `golden`, `perturbed` (human mistakes + network/hostile-AI faults), `markov` (coverage-guided DOM explorer), `sigkill` (crash-restart durability)
