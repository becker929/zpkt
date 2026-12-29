#!/bin/bash
# at most 4 minutes
# All runs so far, judged again from their kept answers to the 200 choosing messages by the checks as they are now, and what
# each of runs 1 to 3 got wrong, in kinds and numbers. It asks no model.
# Please show all of its output (about 16 KB): the task that wrote this can read only what is shown.
set -u
N="$(cd "$(dirname "$0")" && pwd)"
ONLY_JUDGE=1 bash "$N/11-the-hidden-test-once.sh"
bash "$N/why.sh" night-1 night-2-short night-3-more | grep -v "^Step.*train_loss"
