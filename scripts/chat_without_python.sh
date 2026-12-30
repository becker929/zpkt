#!/usr/bin/env bash
# Does `zpkt daw chat` and its page work here with no Python? For the Mac, after the switch to the pages in Rust.
#
#   scripts/chat_without_python.sh SONG                          # the page is at http://127.0.0.1:8985
#   scripts/chat_without_python.sh SONG http://127.0.0.1:9000 "the hats 1 dB down"
#
# It opens the homepage, the chat, the rounds and the song's track view. Then it says two things to the chat about SONG: a
# question that zpkt answers by itself, and "versions: TRACK 1 dB down", which asks the model. TRACK is the first one that is
# heard, since a muted one has no versions to hear. A message with "versions:" makes no edit, so the song stays as it is, and the
# script checks that. The model's answers cost about a cent.
# It has Apple's decoder read the song's sound, since an iPhone plays nothing where that finds nothing.
# All the while it notes every process with "python" in its command that wasn't there before.
#
# PASS or FAIL stands before each check. Exit 0 when all pass. `ZPKT` names another zpkt program.
# Written for macOS's /bin/bash 3.2.
set -u

case "${1:-}" in
  "" | -h | --help)
    sed -n '2,15p' "$0"
    exit 2
    ;;
esac
SONG="$1"
URL="${2:-http://127.0.0.1:8985}"
ASKS="${3:-}"
ZPKT="${ZPKT:-zpkt}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/zpkt-chat.XXXXXX")" || exit 2
FAILED=0

check() { # check WHAT, and the exit code of the test before it
  if [ "$2" -eq 0 ]; then printf 'PASS  %s\n' "$1"; else
    printf 'FAIL  %s\n' "$1"
    FAILED=1
  fi
}
first_heard() { # of "3 tracks are heard in bars 1 to 8: 1 Clap, 2 Hats (1 to 4) and 3 Pad." the first name
  sed -n 's/^[^:]* heard [^:]*: \(1 \)\{0,1\}//p' | head -1 | sed 's/ (.*//; s/, 2 .*//; s/ and 2 .*//; s/\.$//'
}
pythons() { ps -axww -o pid= -o command= | grep -i '[p]ython' | grep -v chat_without_python; }

{ echo none && pythons | awk '{ print $1 }'; } >"$WORK/before" # never empty, or awk below takes the other file for it
touch "$WORK/seen"
(
  while [ ! -e "$WORK/end" ]; do
    pythons >>"$WORK/seen"
    sleep 0.1
  done
) &
WATCH=$!
trap 'touch "$WORK/end"; wait "$WATCH" 2>/dev/null; rm -f "$WORK"/*; rmdir "$WORK"' EXIT

page() { # page PATH [NAME=VALUE ...], into $WORK/page. It says the code of the answer. The cookie of one goes to the next
  path="$1"
  shift
  for one in ${1+"$@"}; do set -- "$@" --data-urlencode "$one" && shift; done
  curl -s -L -m 60 -G -o "$WORK/page" -w '%{http_code}' -c "$WORK/jar" -b "$WORK/jar" ${1+"$@"} "$URL$path"
}

for path in / /daw/chat /rounds/; do
  code="$(page "$path")"
  [ "$code" = 200 ]
  check "$path answers $code" $?
done
code="$(page /daw/chat/whole "song=$SONG")"
[ "$code" = 200 ]
check "the song's track view answers $code" $?
state="$(sed -n 's/.*"rev": *"\([^"]*\)".*/\1/p' "$WORK/page" 2>/dev/null)" # when the song changed last

"$ZPKT" daw chat "$SONG" --quiet "which tracks are audible?" >"$WORK/heard" 2>&1
check "the chat says which tracks are audible" $?
sed 's/^/      /' "$WORK/heard"
if [ -z "$ASKS" ]; then
  TRACK="$(first_heard <"$WORK/heard")"
  ASKS="${TRACK:-the kick} 1 dB down"
fi

"$ZPKT" daw chat "$SONG" --quiet "versions: $ASKS" >"$WORK/tried" 2>&1
[ $? -eq 0 ] && grep -q 'made yet' "$WORK/tried" && [ "$(grep -c '\.wav$' "$WORK/tried")" -ge 2 ] # the song now, and a version
check "the model answers \"$ASKS\", and zpkt makes the sound" $?
sed 's/^/      /' "$WORK/tried"

# the song as the page plays it, read as an iPhone reads it: Apple's decoder once found no sample in a file that others play
tries=0
while page /daw/chat/now "song=$SONG" >"$WORK/code" && ! grep -q '"ready": *true' "$WORK/page" && [ -n "$state" ] && [ "$tries" -lt 120 ]; do
  tries=$((tries + 1))
  sleep 0.5
done
mark="$(sed -n 's/.*"whole": *"\([^"]*\)".*/\1/p' "$WORK/page")"
code="$(page "/daw/chat/sound/${mark:-none}.flac")"
[ "$code" = 200 ] && head -c 4 "$WORK/page" | grep -q 'fLaC\|RIFF'
good=$? # `$(wc)` below would change it
check "the page sends the song's sound, $(wc -c <"$WORK/page" | tr -d ' ') bytes, $code" "$good"
if command -v afconvert >/dev/null; then
  if head -c 4 "$WORK/page" | grep -q RIFF; then kind=wav; else kind=flac; fi
  mv "$WORK/page" "$WORK/sound.$kind"
  afconvert -f WAVE -d LEI16 "$WORK/sound.$kind" "$WORK/read.wav" >"$WORK/code" 2>&1
  loud="$(tail -c +4097 "$WORK/read.wav" 2>/dev/null | tr -d '\000' | head -c 10000 | wc -c | tr -d ' ')" # bytes that are no silence
  [ "$loud" -ge 10000 ]
  good=$?
  check "Apple's decoder reads sound from it, $(wc -c 2>/dev/null <"$WORK/read.wav" | tr -d ' ') bytes" "$good"
else
  echo "NOTE  no afconvert here, so nobody knows whether an iPhone can read it"
fi

page /daw/chat/whole "song=$SONG" "had=$state" >"$WORK/code"
[ -n "$state" ] && grep -q '"same": *true' "$WORK/page"
check "the song is as it was" $?

touch "$WORK/end"
wait "$WATCH"
sort -u "$WORK/seen" | awk 'NR == FNR { old[$1]; next } !($1 in old)' "$WORK/before" - >"$WORK/new"
! grep -qi zpkt "$WORK/new"
check "no Python of zpkt started" $?
if [ -s "$WORK/new" ]; then
  echo "      Python that started meanwhile:"
  sed 's/^/      /' "$WORK/new"
fi
echo "      Python that runs now:"
pythons | sed 's/^/      /'
exit "$FAILED"
