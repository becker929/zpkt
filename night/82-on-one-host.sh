#!/bin/bash
# at most 24 minutes
# In night/82 DeepSeek got broken field names wrong, like "hz drum" for "hz". Was that the model or the host that ran it? The harder
# messages once more, for DeepSeek and Sonnet alone, with DeepSeek on another host. And each asked for plain lines too, not a tool.
# About 700 short questions. It should cost under $1, and stops itself before $3. About 9 KB of output.
# Please show all of its output: the task that wrote this can read only what is shown.
set -u
. "$(dirname "$0")/agents-common.sh"
now start
agents run --size lines --only DeepSeek --only Sonnet --most 3 --minutes 21 --out "$WORK/lines.jsonl"
now end
