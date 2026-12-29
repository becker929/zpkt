#!/bin/bash
# at most 110 minutes
# Train LFM3-1.7B, run 3 of the night: the settings of run 1, and one change. None of Gemini's examples is in it: 2,400 were
# written one by one by AI agents (800 different ones, each in three songs), 5,600 are made by night/make_data.py.
set -u
N="$(cd "$(dirname "$0")" && pwd)"; M="$(cd "$N" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")/models"
bash "$N/train.sh" 3-ours 1000 3e-4 16 0 2400 5600 || exit 1
bash "$N/score.sh" choose night-3-ours "$M/night-3-ours.gguf"
