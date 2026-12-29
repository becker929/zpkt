#!/bin/bash
# at most 38 minutes
# Harder until DeepSeek fails: rules about a whole song, one to six in a message, in songs of 30 to 200 tracks. Then Sonnet gets the
# messages that DeepSeek never got right twice more. About 500 questions.
# It should cost under $3, and stops itself before $6. About 12 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size climb --most 6 --minutes 34 --out "$WORK/climb.jsonl"
now end
