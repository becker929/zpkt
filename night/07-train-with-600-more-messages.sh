#!/bin/bash
# at most 110 minutes
# Train LFM3-1.7B, run 3 of the night: the settings of run 1, and one change in the examples. 1,200 of the 3,600 that a
# program made give way to 597 new messages that AI agents wrote one by one, each used twice. They hold more of what run 1
# got wrong: fades, "the last 4 bars of the drop", copies that are changed again, "everything but". Then its score.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
MORE=1200 bash "$N/train.sh" 3-more 1000 3e-4 16 2600 1800 2400 || exit 1
bash "$N/score.sh" choose night-3-more "$M/night-3-more.gguf" --sure
bash "$N/surer.sh" night-3-more night-1-sure night-2-short-sure
