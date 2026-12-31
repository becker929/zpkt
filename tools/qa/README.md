# Space-Time Xvfb Container QA Harness

Standalone local GUI + server QA framework for `zpkt pages` (`/daw/chat`).
No pytest, no cloud API calls, no internet inside test containers (`--network=none`).

## Architecture

Each container runs:
- **Virtual display:** `Xvfb :99` (430x932 phone viewport) + visible `chromium` driven over Chrome DevTools Protocol (`container/cdp.py`).
- **System under test:** The real Rust `zpkt` binary serving `/daw/chat` against a synthetic multi-track song.
- **Fault proxy (`container/proxy.py`):** Reverse proxy between Chromium and `zpkt` that injects latency, dropped connections, and synthetic 503s (tagged with `X-QA-Injected-Fault: 1`).
- **Mock model (`container/mock_model.py`):** Local OpenRouter SSE stand-in (`ZPKT_CHAT_STAND_IN`) returning single edits and multi-reading A/B pools at $0.00 cost.
- **Three Oracles:**
  1. **Hard faults:** Uncaught JS exceptions, `console.error`, real server 5xx, or `zpkt` process crash.
  2. **Liveness:** Action triggered, then UI fails to settle within budget.
  3. **Client-server divergence:** Periodically compares the live DOM against ground-truth `zpkt` endpoints (`/daw/chat/whole`, `/daw/chat/versions`, `project.json`).
- **Flight recorder:** Rolling 60-second Xvfb MP4 ring buffer (`ffmpeg`), append-only `events.jsonl`, server/proxy/console logs, and `replay.json` — dumped to disk only when an oracle trips (or with `--always-save`).

## Usage

Build the image once:
```bash
docker build -t zpkt-qa:latest -f tools/qa/Dockerfile .
```

Run a space-time campaign (Resource Profile x Time Profile x Workloads):
```bash
python3 tools/qa/pool.py \
  --out-dir /path/to/qa-runs \
  --resource phone \
  --time brisk \
  --workloads golden,perturbed,markov \
  --instances 6 \
  --duration 120
```

Profiles:
- `--resource`: `tight` (0.5 CPU / 640 MB), `phone` (1.0 CPU / 1 GB), `roomy` (2.0 CPU / 2 GB)
- `--time`: `human` (1x speed), `brisk` (3x speed), `turbo` (10x speed)
- `--workloads`: `golden`, `perturbed` (human mistakes + proxy/model faults), `markov` (DOM-conditioned exploration)
