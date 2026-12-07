#!/usr/bin/env bash
# The platform services as local processes (one uvicorn each), against the local
# ledger cluster started by cluster.py. Usage: platform.sh up | down
# Optional: VALKEY_URL (integration dedupe in Valkey), OTEL_EXPORTER_OTLP_ENDPOINT (Jaeger).
set -u
cd "$(dirname "$0")/../.."
LOCAL_DIR=${LOCAL_DIR:-/tmp/ledger-local}
LOGS=$LOCAL_DIR/logs
BIN=${BIN:-.venv/bin}

pkill -f "uvicorn [a-z_]*\.main:app" 2>/dev/null
[ "${1:-up}" = down ] && exit 0
sleep 1
mkdir -p "$LOGS"
rm -f "$LOCAL_DIR/bank.db"; rm -rf "$LOCAL_DIR/reports"

export PYTHONPATH=libs/core:libs/sdk:$(ls -d services/* | tr '\n' ':')
export OTEL_PYTHON_EXCLUDED_URLS=health,stats,work
ETCD=http://127.0.0.1:21379,http://127.0.0.1:22379,http://127.0.0.1:23379
DSN='postgresql://postgres:postgres@127.0.0.1:5541,127.0.0.1:5542,127.0.0.1:5543,127.0.0.1:5544,127.0.0.1:5545/postgres?target_session_attrs=read-write'

serve() {  # serve <module> <port>, with the environment given before the call
  nohup "$BIN/uvicorn" "$1.main:app" --port "$2" >"$LOGS/$1-$2.log" 2>&1 &
}

LEDGER_COMMAND_TIMEOUT_S=3 LEDGER_DSN=$DSN serve ledger 9001
WEBHOOK_URL=http://localhost:8094/webhooks FAULTS_ENABLED=1 BANK_DB=$LOCAL_DIR/bank.db serve ext_sim 8090
SIMULATOR_URL=http://localhost:8090 PAYMENTS_URL=http://localhost:9002 PROVIDER_TIMEOUT_S=1 BREAKER_OPEN_S=3 \
  serve integration 8094
for port in 9002 9003; do
  ETCD_ENDPOINTS=$ETCD FAULTS_ENABLED=1 BANK_TIMEOUT_S=1 LEDGER_URL=http://localhost:9001 \
    INTEGRATION_URL=http://localhost:8094 serve payments $port
done
FAULTS_ENABLED=1 PAYMENTS_URL=http://localhost:9002 API_KEYS=test-merchant-key serve gateway 8080
REPORTS_DIR=$LOCAL_DIR/reports LEDGER_URL=http://localhost:9001 INTEGRATION_URL=http://localhost:8094 \
  PAYMENTS_URL=http://localhost:9002 serve reconciliation 8095

for _ in $(seq 1 40); do
  curl -fsS -o /dev/null http://localhost:8080/health 2>/dev/null && { echo "platform up: gateway on :8080"; exit 0; }
  sleep 0.5
done
echo "gateway did not answer; see $LOGS"; exit 1
