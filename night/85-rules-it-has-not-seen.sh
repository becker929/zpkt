#!/bin/bash
# at most 34 minutes
# The way to name a rule is easier to write now. Is DeepSeek right with it at once, also without thinking, and with 40 messages
# whose rules were not known when it was made? In two ways: the whole message, and all its sentences at once. Then Sonnet, on
# the 40 new ones. About 610 messages. It should cost under $3, and stops itself before $4. About 14 KB of output.
# Please show all of its output, uncut: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size fresh --only "DeepSeek Flash, no" --only "DeepSeek Flash, low" --most 2.8 --minutes 24 --out "$WORK/fresh.jsonl"
agents run --size unseen --only "Sonnet, low" --most 1.2 --minutes 7 --out "$WORK/unseen.jsonl"
now end
