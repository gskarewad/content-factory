#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

echo "Setting up Marathi Content Pipeline in: $ROOT"

# 1. Pick Python interpreter (prefer Python 3.10 to match requirements-lock.txt)
if command -v python3.10 >/dev/null 2>&1; then
    PYTHON_SYS="$(command -v python3.10)"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_SYS="$(command -v python3)"
    echo "Warning: python3.10 not found; using $PYTHON_SYS ($("$PYTHON_SYS" --version))."
else
    echo "ERROR: Python 3 is not installed. Please install Python 3.10 and re-run ./setup.sh." >&2
    exit 1
fi

# 2. Create virtual environment and install locked dependencies
if [[ ! -x "$ROOT/venv/bin/python" ]]; then
    echo "Creating virtual environment in $ROOT/venv using $PYTHON_SYS..."
    "$PYTHON_SYS" -m venv "$ROOT/venv"
fi

echo "Installing Python dependencies from config/requirements-lock.txt..."
"$ROOT/venv/bin/python" -m pip install --upgrade pip
"$ROOT/venv/bin/python" -m pip install --no-cache-dir -r "$ROOT/config/requirements-lock.txt"

# 3. Create runtime directories
mkdir -p \
    "$ROOT/data/audio" \
    "$ROOT/data/database" \
    "$ROOT/data/images" \
    "$ROOT/data/jobs" \
    "$ROOT/data/transcripts" \
    "$ROOT/data/translations" \
    "$ROOT/data/video" \
    "$ROOT/input/audio" \
    "$ROOT/logs" \
    "$ROOT/models" \
    "$ROOT/output" \
    "$ROOT/secrets"

# 4. Initialize SQLite database
"$ROOT/venv/bin/python" "$ROOT/scripts/init_db.py"

# 5. Create .env from .env.example if missing
if [[ ! -f "$ROOT/.env" ]]; then
    cp "$ROOT/.env.example" "$ROOT/.env"
    chmod 600 "$ROOT/.env"
    echo "Created .env from .env.example. Edit .env and set GEMINI_API_KEY."
fi

# 6. Verify ffmpeg and ffprobe availability
MISSING_TOOLS=()
if [[ ! -x "$ROOT/bin/ffmpeg" ]] && ! command -v ffmpeg >/dev/null 2>&1; then
    MISSING_TOOLS+=("ffmpeg")
fi
if [[ ! -x "$ROOT/bin/ffprobe" ]] && ! command -v ffprobe >/dev/null 2>&1; then
    MISSING_TOOLS+=("ffprobe")
fi

if [[ ${#MISSING_TOOLS[@]} -gt 0 ]]; then
    echo
    echo "WARNING: Missing required media tool(s): ${MISSING_TOOLS[*]}"
    echo "Install FFmpeg before running the pipeline:"
    echo "  Ubuntu/Debian: sudo apt-get update && sudo apt-get install -y ffmpeg"
    echo "  macOS:         brew install ffmpeg"
    echo "Or place static ffmpeg/ffprobe binaries in $ROOT/bin/."
else
    echo "FFmpeg check passed."
fi

if [[ ! -f "$ROOT/secrets/youtube-client-secret.json" ]]; then
    echo
    echo "Note: For YouTube uploads, place your OAuth client JSON at:"
    echo "  $ROOT/secrets/youtube-client-secret.json"
    echo "Then run: ./venv/bin/python scripts/youtube_auth.py"
fi

echo
echo "Setup complete. Next:"
echo "  1. Ensure GEMINI_API_KEY is set in $ROOT/.env"
echo "  2. Run: ./run_pipeline.sh \"https://www.youtube.com/watch?v=VIDEO_ID\""
