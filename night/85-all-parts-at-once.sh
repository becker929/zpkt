#!/bin/bash
# at most 34 minutes
# A long message is slow because the model does its sentences one after the other. Here each sentence is a request of its own, and
# all of them leave at once. DeepSeek with low thinking, on the hard messages, up to 6 rules for 200 tracks, and up to 80 edits.
# About 350 messages. It should cost under $3, and stops itself before $4.50. About 14 KB of output.
# Please show all of its output, uncut: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size split --only "DeepSeek Flash, low" --most 4.5 --minutes 31 --out "$WORK/split.jsonl"
now end
