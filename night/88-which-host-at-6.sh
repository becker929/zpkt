#!/bin/bash
# at most 10 minutes
# not before 6:00 AM, so that the hosts are seen at different hours. Please let other scripts go first until then
# The same 22 messages to each of ten hosts of DeepSeek: how quick, how steady, how often right? About 230 short questions.
# It should cost under 20 cents, and stops itself before $0.60. About 5 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size hosts --only "DeepSeek Flash, no thinking" --most 0.6 --minutes 8 --out "$WORK/hosts-$(date +%H%M).jsonl"
now end
