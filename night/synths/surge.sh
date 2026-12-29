#!/bin/bash
# surge.sh SURGE OUT "flags" : Surge XT's engine (surge-common, no JUCE) and the bench
F="$3 -fsized-deallocation"
H="$(cd "$(dirname "$0")" && pwd)" G="Unix Makefiles"; command -v ninja >/dev/null && G=Ninja
cmake -S "$1" -B "$2" -G "$G" -DCMAKE_BUILD_TYPE=Release -DENABLE_LTO=OFF -DSURGE_SKIP_JUCE_FOR_RACK=ON -DSURGE_BUILD_CLAP=OFF \
  -DSURGE_BUILD_XT=OFF -DSURGE_BUILD_FX=OFF -DSURGE_BUILD_TESTRUNNER=OFF -DSURGE_SKIP_WERROR=TRUE -DSURGE_COPY_TO_PRODUCTS=OFF \
  -DCMAKE_PROJECT_INCLUDE="$H/surge.cmake" -DCMAKE_C_FLAGS="$F" -DCMAKE_CXX_FLAGS="$F" > "$2.log" 2>&1 &&
  cmake --build "$2" --target ${TARGET:-surge-bench} -j "${JOBS:-6}" >> "$2.log" 2>&1 && echo "built $(basename "$2")" && exit 0
grep -iE "error|not find" "$2.log" | head -8 | cut -c1-300; tail -3 "$2.log" | cut -c1-300; exit 1
