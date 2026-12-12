#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [[ ! -x "$ROOT/venv-offline/bin/python" ]]; then
    echo "ERROR: Offline environment not found. Run ./setup_offline.sh first." >&2
    exit 1
fi
if [[ $# -lt 1 ]]; then
    echo "Usage: ./run_pipeline_offline.sh <YouTube-URL> [options]" >&2
    exit 1
fi
mkdir -p logs
JOB_TAG="$(date +%Y%m%d-%H%M%S)-$$"
LOG_FILE="$ROOT/logs/offline-$JOB_TAG.log"
PID_FILE="$ROOT/logs/offline-$JOB_TAG.pid"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
export PYTHONUNBUFFERED=1 PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
nohup "$ROOT/venv-offline/bin/python" "$ROOT/scripts/run_pipeline_offline.py" "$@" \
    >> "$LOG_FILE" 2>&1 < /dev/null &
PID=$!
echo "$PID" > "$PID_FILE"
echo "Pipeline launched in background."
echo "PID: $PID"
echo "Log: $LOG_FILE"
echo "Monitor: tail -f \"$LOG_FILE\""
echo "PID file: $PID_FILE"
