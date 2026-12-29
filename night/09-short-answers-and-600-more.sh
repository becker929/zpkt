#!/bin/bash
# at most 100 minutes
# Train LFM3-1.7B, run 4 of the night: run 2 (short answers) with the examples of run 3 (600 more messages written one by
# one). Same settings. Then its score, and what it got wrong in kinds and numbers.
# Please show all of its output (about 14 KB): the task that wrote this can read only what is shown.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
MORE=1200 bash "$N/train.sh" 4-short-more 1000 3e-4 16 2600 1800 2400 short || exit 1
bash "$N/score.sh" choose night-4-short-more "$M/night-4-short-more.gguf" --short --sure
bash "$N/why.sh" night-4-short-more
