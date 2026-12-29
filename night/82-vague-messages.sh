#!/bin/bash
# at most 12 minutes
# The same agents get 10 vague messages, like "the drop feels weak", about three invented songs. About 110 short questions. It
# should cost under 50 cents, and stops itself before $3. Then the edits that each of them made, in words.
# Please show all of its output (about 20 KB): the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size vague --most 3 --minutes 10 --out "$WORK/vague.jsonl"
agents plans "$WORK/vague.jsonl"
now end
