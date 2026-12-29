#!/bin/bash
# One training of LFM3-1.7B through .metal_bridge/queue. Used by night/NN-*.sh:
#     [MORE=N] [MORE2=N] bash night/train.sh NAME STEPS RATE RANK OLD HAND MADE [short]
# It trains on weights that are already here (HF_HUB_OFFLINE=1), with Gemini's trainer, which it only runs. What it writes:
# /tmp/zpkt-night-NAME (removed at the end), models/night-NAME.gguf and models/night-NAME-lora.pt, and in .metal_bridge
# its own job, log and exit file. It prints no example.
set -u
NAME=$1 STEPS=$2 RATE=$3 RANK=$4 OLD=$5 HAND=$6 MADE=$7 SHORT=${8:-}
HERE="$(cd "$(dirname "$0")" && pwd)"
MAIN="$(cd "$HERE" && dirname "$(cd "$(git rev-parse --git-common-dir)" && pwd)")"
WORK=/tmp/zpkt-night-$NAME JOB=night-$NAME B="$MAIN/.metal_bridge" V=scripts/edit_dataset/v4
cd "$MAIN" || exit 1
rm -rf "$WORK"; mkdir -p "$WORK"
ended() { rm -f "$B/queue/$JOB.sh"; [ -f "$WORK/pid" ] && [ ! -f "$B/done/$JOB.exit" ] && kill "$(cat "$WORK/pid")" 2>/dev/null; rm -rf "$WORK"; }
trap ended EXIT
trap 'exit 1' TERM INT
rm -f "$B/done/$JOB.exit" "$B/done/$JOB.sh" "$B/logs/$JOB.log" "models/$JOB.gguf"
PYTHONPATH="$HERE/../src" .venv/bin/python "$HERE/mix.py" --theirs $V --out "$WORK" --old "$OLD" --hand "$HAND" --made "$MADE" --more "${MORE:-0}" --more2 "${MORE2:-0}" ${SHORT:+--short} || exit 1
EVERY=$((STEPS / 4)) FIRST=""
if [ -n "$SHORT" ]; then
  # Gemini's trainer compares answers as JSON, so it finds none of these right. Then the first look would count as the best
  # one. So it looks once, at the end. Two steps go first, to see that it takes such answers at all.
  EVERY=$STEPS
  FIRST="python $V/train_lfm3_lora.py --model LiquidAI/LFM3-1.7B --train-data $WORK/train.jsonl --val-data $WORK/valid.jsonl --val-meta $WORK/valid_meta.jsonl --test-meta $WORK/valid_meta.jsonl --adapter-out $WORK/try.pt --report-out $WORK/try.json --steps 2 --eval-every 2 --val-gen-limit 8 --test-preview-n 1 --log-every 1"
fi
cat > "$WORK/job.sh" <<JOB_END
#!/usr/bin/env bash
set -euo pipefail
export HF_HOME="$MAIN/.hf_cache" HF_HUB_OFFLINE=1 PYTORCH_ENABLE_MPS_FALLBACK=1
$FIRST
python $V/train_lfm3_lora.py --model LiquidAI/LFM3-1.7B \\
  --train-data "$WORK/train.jsonl" --val-data "$WORK/valid.jsonl" --val-meta "$WORK/valid_meta.jsonl" --test-meta "$WORK/valid_meta.jsonl" \\
  --save-path "$WORK/hf" --adapter-out "models/$JOB-lora.pt" --report-out "$WORK/report.json" \\
  --steps $STEPS --batch-size 2 --grad-accum 4 --lr $RATE --rank $RANK --alpha $((RANK * 2)) --max-seq-len 768 \\
  --eval-every $EVERY --val-gen-limit 200 --test-preview-n 1 --log-every 50 --gen-batch-size 8 &
echo \$! > "$WORK/pid"
wait \$!
python .llama_cpp_convert/convert_hf_to_gguf.py "$WORK/hf" --outfile "$WORK/f16.gguf" --outtype f16
rm -rf "$WORK/hf"
/opt/homebrew/bin/llama-quantize "$WORK/f16.gguf" "models/$JOB.gguf" Q4_K_M
rm -f "$WORK/f16.gguf"
JOB_END
mkdir -p "$B/queue" && cp "$WORK/job.sh" "$B/queue/.$JOB" && mv "$B/queue/.$JOB" "$B/queue/$JOB.sh"
echo "$(date +%T) queued $JOB: $STEPS steps, rate $RATE, rank $RANK"
while [ ! -f "$B/done/$JOB.exit" ]; do
  sleep 15
  [ -f "$B/heartbeat" ] || { echo "the runner is gone"; exit 1; }
done
code=$(cat "$B/done/$JOB.exit")
echo "$(date +%T) $JOB ended with $code"
grep -aE "^(Device|Loaded|Attached|Step|Fused)|val_exact|Error|error:" "$B/logs/$JOB.log" | grep -avE "MSG:|GOLD:|PRED:" | cut -c1-230
[ "$code" = 0 ] || { tail -5 "$B/logs/$JOB.log" | cut -c1-300; exit 1; }
ls -l "models/$JOB.gguf" | awk '{print $5, $NF}'
