#!/bin/bash
# at most 29 minutes
# The full run of night/80: 20 clear messages, each three times, and other ways to ask. About 650 short questions to four models.
# It should cost under $2, and stops itself before $6. About 9 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size full --most 6 --minutes 26 --out "$WORK/full.jsonl"
now end
