#!/usr/bin/env bash
# The whole battery with one command (phase 8): the levels without containers once,
# then every container scenario three times in a row, one HTML report per run.
# Fails if any run fails: an intermittent scenario is a failure.
set -u
cd "$(dirname "$0")/.."
BIN=${BIN:-.venv/bin}
RUNS=${RUNS:-3}
OUT=reports/battery-$(date +%Y%m%d-%H%M%S)
mkdir -p "$OUT"
status=0

echo "== levels without containers"
"$BIN/pytest" -q --html="$OUT/unit-memory.html" --self-contained-html || status=1

for run in $(seq 1 "$RUNS"); do
  echo "== container scenarios, run $run of $RUNS"
  "$BIN/pytest" -v -s -m "scenario and not load" tests/scenarios \
    --html="$OUT/scenarios-run$run.html" --self-contained-html || status=1
done

{
  echo "battery: $(date)"
  echo "runs: $RUNS"
  echo "result: $([ $status = 0 ] && echo PASSED || echo FAILED)"
} | tee "$OUT/summary.txt"
exit $status
