#!/bin/bash
# at most 12 minutes
# How soon do Haiku, Gemini Helium, DeepSeek Flash and Sonnet make a right edit, asked by API? This is the small run: it looks up
# the models' names and hosts, which is free, then makes one cheap request. If the account has no money yet it stops there with
# one line. Otherwise it asks about 110 short questions. It should cost under 40 cents, and stops itself before $3.
# Please show all of its output (about 10 KB): the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size small --most 0.5 --minutes 1 --stand-in --only "Haiku, no" --out "$WORK/pretend.jsonl" | grep -a "of 10\|Error\|error" | head -3
now "the program works here, now the real one"
agents run --size small --most 3 --minutes 9 --out "$WORK/small.jsonl"
now end
