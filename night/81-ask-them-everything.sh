#!/bin/bash
# at most 29 minutes
# The full run of night/80: 20 clear messages, each three times, and other ways to ask. About 650 short questions. It should cost
# under $3, and stops itself before $8. Then the numbers of both runs.
# Please show all of its output (about 15 KB): the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size full --most 8 --minutes 26 --out "$WORK/full.jsonl"
now end
