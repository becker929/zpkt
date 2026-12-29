#!/bin/bash
# at most 3 minutes
# What run 3 of the night got wrong on the 200 choosing messages, in kinds and numbers, and the numbers of its training
# log. Runs 1 and 2 are shown at the start of night/06. It asks no model.
# Please show all of its output (about 8 KB): the task that wrote this can read only what is shown.
set -u
bash "$(cd "$(dirname "$0")" && pwd)/why.sh" night-3-ours
