#!/bin/bash
# at most 25 minutes
# The last choice for DeepSeek: low or high thinking, on 51 messages of every kind, each asked twice, in two ways.
# About 410 questions. It should cost under $1.50, and stops itself before $2.50. About 12 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size daily --only "DeepSeek Flash, low" --only "DeepSeek Flash, high" --most 2.5 --minutes 22 --out "$WORK/daily.jsonl"
now end
