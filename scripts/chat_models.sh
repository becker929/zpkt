#!/usr/bin/env bash
# Does each model of the chat page answer here? For the Mac, after a change of the models.
#
#   scripts/chat_models.sh SONG                                   # the page is at http://127.0.0.1:8985
#   scripts/chat_models.sh SONG http://127.0.0.1:9000 "hats 1 dB down"
#
# It sends one message about SONG to Claude, DeepSeek and LFM3, right after each other, as the page's buttons do: "TRACK 1 dB
# down", with the first track that is heard. `ZPKT` names another zpkt program, which says who that is. An answer among
# several goes into the song only when a person picks it, so the song stays as it is. The script checks that. DeepSeek's answer
# costs less than a cent, and Claude's counts toward your Claude plan.
#
# PASS, FAIL or NOTE stands before each check. NOTE: Claude is signed out here, which only you can change, or LFM3 isn't sure what
# the message means. Exit 0 without a FAIL.
# Written for macOS's /bin/bash 3.2.
set -u

case "${1:-}" in
  "" | -h | --help)
    sed -n '2,14p' "$0"
    exit 2
    ;;
esac
SONG="$1"
URL="${2:-http://127.0.0.1:8985}"
TEXT="${3:-}"
ZPKT="${ZPKT:-zpkt}"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/zpkt-models.XXXXXX")" || exit 2
trap 'rm -f "$WORK"/*; rmdir "$WORK"' EXIT
FAILED=0

check() { # check WHAT, and the exit code of the test before it
  if [ "$2" -eq 0 ]; then printf 'PASS  %s\n' "$1"; else
    printf 'FAIL  %s\n' "$1"
    FAILED=1
  fi
}
get() { curl -s -m 60 -G -c "$WORK/jar" -b "$WORK/jar" "$@"; }
post() { curl -s -m 60 -b "$WORK/jar" -H "Origin: $URL" -H 'Content-Type: application/json' -d "$2" "$URL/daw/chat$1"; }
quoted() { printf '"%s"' "$(printf '%s' "$1" | sed 's/[\\"]/\\&/g')"; }
number() { sed -n "s/.*\"$1\": *\\([0-9][0-9]*\\).*/\\1/p"; }
free() { if command -v memory_pressure >/dev/null; then memory_pressure | tail -1; else echo "not known here"; fi; }
first_heard() { # of "3 tracks are heard in bars 1 to 8: 1 Clap, 2 Hats (1 to 4) and 3 Pad." the first name
  sed -n 's/^[^:]* heard [^:]*: \(1 \)\{0,1\}//p' | head -1 | sed 's/ (.*//; s/, 2 .*//; s/ and 2 .*//; s/\.$//'
}
song="$(quoted "$SONG")"
if [ -z "$TEXT" ]; then
  TRACK="$("$ZPKT" daw chat "$SONG" --quiet "which tracks are audible?" 2>&1 | first_heard)"
  TEXT="${TRACK:-the kick} 1 dB down"
fi
echo "      the message: $TEXT"

get -L "$URL/daw/chat" >/dev/null
post /open "{\"song\":$song}" >"$WORK/open"
grep -o '"models": *\[[^]]*\]' "$WORK/open" | sed 's/^/      /'
state="$(get --data-urlencode "song=$SONG" "$URL/daw/chat/whole" | sed -n 's/.*"rev": *"\([^"]*\)".*/\1/p')" # when it changed last
[ -n "$state" ]
check "the page opens the song" $?
[ -n "$state" ] || exit 1
echo "      memory free before: $(free)"

mark="check-$$-$(date +%s)" # the page takes the same key twice for one tap
id=""
for who in claude deepseek lfm3; do
  if [ -z "$id" ]; then what="\"text\":$(quoted "$TEXT")"; else what="\"of\":$id"; fi
  post /send "{\"song\":$song,\"to\":\"$who\",$what,\"key\":\"$mark-$who\"}" >"$WORK/sent"
  number job <"$WORK/sent" >"$WORK/job-$who"
  if [ -s "$WORK/job-$who" ]; then [ -n "$id" ] || id="$(number id <"$WORK/sent")"; else sed "s/^/      $who: /" "$WORK/sent" && echo; fi
done
for who in claude deepseek lfm3; do
  tries=0
  while [ -s "$WORK/job-$who" ] && [ "$tries" -lt 60 ]; do # each asks for up to some seconds
    tries=$((tries + 1))
    get --data-urlencode "job=$(cat "$WORK/job-$who")" --data-urlencode from=0 "$URL/daw/chat/news" >"$WORK/news"
    grep -q '"done": *true' "$WORK/news" && break
    sleep 0.5
  done
done
echo "      memory free after:  $(free)"

post /open "{\"song\":$song}" | sed 's/.*"message": *//' >"$WORK/take" # the newest message, with all its answers
for who in claude deepseek lfm3; do
  grep -o "{\"by\": *\"$who\", *\"state\":[^}]*}" "$WORK/take" | head -1 >"$WORK/reply"
  if grep -q '"state": *"done"' "$WORK/reply"; then
    check "$who answers" 0
  elif grep -q 'signed out on this Mac\|not sure that I read this right' "$WORK/reply"; then
    echo "NOTE  $who was asked, and gives no edit"
  else
    check "$who answers" 1
  fi
  sed 's/^/      /' "$WORK/reply"
done
echo "      the versions:"
grep -o '{"key": *"[A-Z][^}]*}' "$WORK/take" | sed 's/^/      /'

get --data-urlencode "song=$SONG" --data-urlencode "had=$state" "$URL/daw/chat/whole" | grep -q '"same": *true'
check "the song is as it was" $?
exit "$FAILED"
