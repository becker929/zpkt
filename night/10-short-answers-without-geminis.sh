#!/bin/bash
# at most 100 minutes
# Train LFM3-1.7B, run 5 of the night: run 4 without Gemini's 2,600 examples. In their place 600 more uses of the 800
# messages written one by one, and 2,000 more that a program made. Same settings, short answers. Then its score.
# Please show all of its output (about 14 KB): the task that wrote this can read only what is shown.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
MORE=1200 MORE2=1200 bash "$N/train.sh" 5-short-ours 1000 3e-4 16 0 2400 3200 short || exit 1
bash "$N/score.sh" choose night-5-short-ours "$M/night-5-short-ours.gguf" --short --sure
bash "$N/why.sh" night-5-short-ours
