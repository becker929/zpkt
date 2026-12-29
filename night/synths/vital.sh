#!/bin/bash
# build.sh VITAL OUT "flags" ["link flags"] : Vital's engine and the bench as one program
V=$1 O=$2; mkdir -p "$O"; H="$(cd "$(dirname "$0")" && pwd)"
I="-I$H/seeded -I$H/shim -I$V/src/common -I$V/src/common/wavetable -I$V/third_party -I$V -I$V/src/interface/look_and_feel"
for d in effects filters framework lookups modulators modules producers synth_engine utilities; do I="$I -I$V/src/synthesis/$d"; done
for f in engine vital_bench; do ${CXX:-clang++} -std=c++17 -DNDEBUG -DNO_AUTH=1 -w $3 $I -c "$H/$f.cpp" -o "$O/$f.o" & done; wait
${CXX:-clang++} $3 "$O/engine.o" "$O/vital_bench.o" -o "$O/vital-bench" $4 && echo "built $(basename "$O")"
