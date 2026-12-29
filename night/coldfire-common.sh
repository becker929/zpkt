# What every script about COLDFIRE from 61 on starts with: `. "$HERE/coldfire-common.sh"`. It needs what night/60 left in
# /tmp/zpkt-coldfire, and changes nothing outside that folder.
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-coldfire PY="${PY:-$MAIN/.venv/bin/python}"
export ZPKT_EDIT_MODEL_SHADOW=false PYTHONPATH="$HERE/../src:$HERE/../scripts" COLDFIRE_HOME="$WORK"
export ZPKT_DATA_DIR="$WORK/data" COLDFIRE_BOOK="$WORK/no-book.json" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
[ -f "$WORK/taken.json" ] || { echo "night/60 has not run"; exit 1; }
cd "$MAIN" || exit 1
