#!/bin/bash
# patch.sh VITAL : copies the one file of Vital that draws the phases of a new note, into ./seeded, with two changes.
# 1. A negative number becomes a phase by way of a signed one. As Vital has it, the result depends on the processor.
# 2. When g_note_clock is set, the phases come from the note and the time, not from how many notes came before.
S=$1/src/synthesis/producers/synth_oscillator.cpp; mkdir -p seeded
perl -pe 's/^( *)(if \(reset_mask\[v \* 2\]\) \{)$/$1$2\n$1  if (g_note_clock) random_generator_.seed(int(g_note_clock * 131 + int(input(kMidiNote)->at(0)[2 * v])));/;
  s/^namespace vital \{$/extern long g_note_clock;\nnamespace vital {/; s/(uint32_t random_phase_(?:left|right) = )(.*);$/$1int32_t($2);/' "$S" > seeded/synth_oscillator.cpp
diff "$S" seeded/synth_oscillator.cpp | grep -c '^>'
