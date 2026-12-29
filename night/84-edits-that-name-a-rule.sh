#!/bin/bash
# at most 34 minutes
# night/84 broke DeepSeek: rules about a whole song make it list every track, and it lists the wrong ones. Here the same messages, but
# an edit may say which tracks it is for ("every clap that plays in the drop"), and our program finds them. DeepSeek and Sonnet.
# About 530 questions. It should cost under $2, and stops itself before $4. About 12 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size rules --only "DeepSeek Flash, no" --only "DeepSeek Flash, low" --only Sonnet --most 4 --minutes 31 --out "$WORK/rules.jsonl"
now end
