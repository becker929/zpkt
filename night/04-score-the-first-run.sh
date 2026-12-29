#!/bin/bash
# at most 12 minutes
# Gemini's version and run 1 of the night, on 200 invented messages that are there to choose with. Counts only.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
for _ in $(seq 1 16); do [ -s /tmp/zpkt-night-keys/choose ] && break; sleep 15; done
bash "$N/score.sh" choose v1 "$M/lfm3-zpkt-steps-v1-q4_k_m.gguf"
bash "$N/score.sh" choose night-1 "$M/night-1.gguf"
