#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

if [[ -x "$ROOT/venv/bin/python" ]]; then
    PYTHON_BIN="$ROOT/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
else
    echo "ERROR: Python not found. Run ./setup.sh first." >&2
    exit 1
fi

VIDEO_URL="${1:-}"

if [[ -z "$VIDEO_URL" ]]; then
    echo "Usage: ./run_pipeline.sh <YouTube-URL> [--title TITLE]"
    exit 1
fi
shift

mkdir -p logs

JOB_TAG="$(date +%Y%m%d-%H%M%S)"
LOG_FILE="$ROOT/logs/pipeline-$JOB_TAG.log"
PID_FILE="$ROOT/logs/pipeline-$JOB_TAG.pid"

nohup "$PYTHON_BIN" "$ROOT/scripts/run_pipeline.py" "$VIDEO_URL" "$@" \
    >> "$LOG_FILE" 2>&1 < /dev/null &

PID=$!
echo "$PID" > "$PID_FILE"

echo "Pipeline launched in background."
echo "PID: $PID"
echo "Log: $LOG_FILE"
echo "Monitor: tail -f \"$LOG_FILE\""
echo "tail -f \"$LOG_FILE\""
echo "PID file: $PID_FILE"
