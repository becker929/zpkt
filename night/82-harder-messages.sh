#!/bin/bash
# at most 38 minutes
# The same agents get harder messages: six to eight edits at once, loose words, sums, a change of mind, typos, questions, vague goals.
# And a pair: DeepSeek first, which may hand a message to Sonnet. About 1000 short questions, all twice.
# It should cost under $3, and stops itself before $7. About 25 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size hard --most 7 --minutes 34 --out "$WORK/hard.jsonl"
agents plans "$WORK/hard.jsonl"
now end
