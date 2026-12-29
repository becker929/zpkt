#!/bin/bash
# at most 110 minutes
# Train LFM3-1.7B, run 2 of the night: the same examples and settings as run 1, and one change. The answers are one short
# line for each edit (scripts/short_form.py) and no JSON, because fewer words to write take less time. Then its score.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
bash "$N/train.sh" 2-short 1000 3e-4 16 2600 1800 3600 short || exit 1
bash "$N/score.sh" choose night-2-short "$M/night-2-short.gguf" --short
