#!/bin/bash
# at most 29 minutes
# How do the seconds grow with the edits in a message (1 to 20) and the tracks in a song (12 to 400)? About 470 questions.
# It should cost under $3, and stops itself before $6. About 10 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size ladder --most 6 --minutes 26 --out "$WORK/ladder.jsonl"
now end
