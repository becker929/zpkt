#!/bin/bash
# at most 34 minutes
# The same messages for DeepSeek with high thinking: does it get the rules right then, and how long does that take?
# About 180 questions. It should cost under $1, and stops itself before $3. About 8 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size rules --only "DeepSeek Flash, high" --most 3 --minutes 31 --out "$WORK/high.jsonl"
now end
