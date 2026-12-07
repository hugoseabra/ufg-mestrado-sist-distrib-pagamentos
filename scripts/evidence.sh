#!/usr/bin/env bash
# Evidence run in containers (needs `make up-regions`, which `make evidence` does first):
# each scenario file runs once with its narration and the terminal output is saved,
# colors included, under reports/evidence/. Those files are what EVIDENCIES.md shows.
#
#   make evidence            everything except the load test
#   LOAD=1 make evidence     also Zoom 5 through the gateway (a few more minutes)
set -u
cd "$(dirname "$0")/.."
BIN=${BIN:-.venv/bin}
OUT=reports/evidence
COMPOSE="docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.region-b.yml --profile region-b"
mkdir -p "$OUT"
rm -f "$OUT"/*.txt
status=0

capture() {  # capture <name> <command...>: save "$ command" and its output
  name=$1
  shift
  echo "== $name"
  {
    echo "\$ $*"
    "$@" 2>&1
  } | tee "$OUT/$name.txt"
  [ "${PIPESTATUS[0]}" = 0 ] || status=1
}

scenario() {  # scenario <name> <pytest arguments...>
  name=$1
  shift
  echo "== $name"
  {
    echo "\$ pytest $*"
    "$BIN/pytest" -v -s --color=yes "$@" 2>&1
  } | tee "$OUT/$name.txt"
  [ "${PIPESTATUS[0]}" = 0 ] || status=1
}

capture 20-containers $COMPOSE ps --format "table {{.Name}}\t{{.Status}}"
scenario 21-async -m scenario tests/scenarios/test_async_containers.py
scenario 22-regions -m "scenario and not load" tests/scenarios/test_regions_containers.py
scenario 23-cap -m scenario tests/scenarios/test_replication_containers.py -k partition_minority
scenario 24-all-scenarios -m "scenario and not load" tests/scenarios
if [ "${LOAD:-0}" = 1 ]; then
  scenario 25-zoom5 -m "scenario and load" tests/scenarios
fi
capture 26-memory docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}"

{
  echo "evidence run: $(date)"
  echo "docker: $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
  echo "result: $([ $status = 0 ] && echo PASSED || echo FAILED)"
} | tee "$OUT/summary.txt"
echo "saved in $OUT/"
exit $status
