#!/bin/bash
# at most 12 minutes
# DeepSeek alone: 30 to 80 edits in one message, and songs of 800 and 1600 tracks. Where does it take longer than a second?
# About 150 questions. It should cost under $1, and stops itself before $2. About 6 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size edge --only DeepSeek --most 2 --minutes 10 --out "$WORK/edge.jsonl"
now end
