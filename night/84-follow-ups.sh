#!/bin/bash
# at most 34 minutes
# New messages by hand: 16 that follow on from what was said before ("a bit less", "undo the pad"), and 12 about the whole song.
# DeepSeek with low and with high thinking, and Sonnet. An edit may name each track, or a rule for its tracks.
# About 570 questions. It should cost under $3, and stops itself before $4.50. About 14 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size talk --only "DeepSeek Flash, low" --only "DeepSeek Flash, high" --only "Sonnet, low" --most 4.5 --minutes 31 --out "$WORK/talk.jsonl"
now end
