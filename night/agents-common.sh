# What night/80 to 89 have in common: LLM agents asked by API to operate zpkt daw, timed with scripts/time_agents.py.
# It calls openrouter.ai only. The program reads the key from ~/openrouter.txt itself, and never shows, copies or passes it on.
# Only the made-up song and messages in scripts/data go out. They may cost $26.90 for all of these scripts together: the program
# keeps the running total in /tmp/zpkt-agents/spent.json, and stops before a request that could go over it.
# Its projects live in /tmp/zpkt-agents. A model's edits go through zpkt's typed commands, never a shell. It needs no package
# beyond zpkt's own, and no graphics processor.
WORK=/tmp/zpkt-agents
NIGHT="$(cd "$(dirname "$0")/.." && pwd)"
MAIN="$(dirname "$(cd "$NIGHT" && cd "$(git rev-parse --git-common-dir)" && pwd)")"
PY="${PY:-$MAIN/.venv/bin/python}"
mkdir -p "$WORK/tmp"
export ZPKT_EDIT_MODEL_SHADOW=false ZPKT_DATA_DIR="$WORK/data" TMPDIR="$WORK/tmp" PYTHONPATH="$NIGHT/src:$NIGHT" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
export SSL_CERT_FILE="${SSL_CERT_FILE:-/etc/ssl/cert.pem}"
[ -f "$SSL_CERT_FILE" ] || unset SSL_CERT_FILE
cd "$NIGHT" || exit 1

agents() { # run|table|plans ..., with the shared total and the limit
  local what="$1"; shift
  if [ "$what" = run ]; then set -- "$@" --total 26.9 --spent "$WORK/spent.json"; fi
  "$PY" -m scripts.time_agents "$what" "$@" 2>&1 | cut -c1-900
}
now() { echo "$1: $(date +%T), load $(sysctl -n vm.loadavg 2>/dev/null)"; }
