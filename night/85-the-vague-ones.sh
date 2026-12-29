#!/bin/bash
# at most 2 minutes
# Asks nobody and costs nothing: it reads what 84-low-or-high wrote to /tmp/zpkt-agents, and prints what DeepSeek did with the ten
# vague messages there. They are made up. About 70 lines. Please show all of its output, uncut: the task that wrote this can read
# only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents table "$WORK/daily.jsonl" | grep -A6 "^Vague messages"
agents plans "$WORK/daily.jsonl"
now end
