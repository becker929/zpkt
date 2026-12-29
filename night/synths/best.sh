#!/bin/bash
# best.sh PROGRAM N case ... : the quickest of N runs by processor time, in times real time
b=$1 n=$2; shift 2
for _ in $(seq "$n"); do "$b" "$@"; done | awk -v what="$*" '
  { c = $0; sub(/.*cpu /, "", c); c += 0; s = $0; sub(/.* for /, "", s); s += 0; if (!m || c < m) { m = c; l = $0 } }
  END { sub(/.*, peak/, "peak", l); sub(/, [0-9]+ news/, "", l); printf "%8.1f x  %-40s %s\n", s / m, what, l }'
