#!/usr/bin/env bash
# Run Phase 8 shadow trading in the background on macOS, keeping the Mac awake while it runs.
# Never sends orders. Stop with: kill "$(cat logs/shadow/runner.pid)"
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p logs/shadow
PY="${PYTHON:-python3}"
PYTHONUNBUFFERED=1 nohup caffeinate -i "$PY" -u -m algotrade.cli shadow "$@" >> logs/shadow/runner.log 2>&1 &
echo $! > logs/shadow/runner.pid
echo "shadow runner started (pid $(cat logs/shadow/runner.pid)); log: logs/shadow/runner.log"
