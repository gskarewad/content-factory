#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -x "$ROOT/venv/bin/python" ]]; then
    PYTHON_BIN="$ROOT/venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
else
    PYTHON_BIN="python"
fi

if [[ -x "$ROOT/venv/bin/yt-dlp" ]]; then
    YTDLP_BIN="$ROOT/venv/bin/yt-dlp"
elif command -v yt-dlp >/dev/null 2>&1; then
    YTDLP_BIN="$(command -v yt-dlp)"
else
    echo "ERROR: yt-dlp not found. Run ./setup.sh or install yt-dlp." >&2
    exit 1
fi

FFMPEG_ARGS=()
if [[ -x "$ROOT/bin/ffmpeg" && -x "$ROOT/bin/ffprobe" ]]; then
    FFMPEG_ARGS=(--ffmpeg-location "$ROOT/bin")
elif ! command -v ffmpeg >/dev/null 2>&1 || ! command -v ffprobe >/dev/null 2>&1; then
    echo "ERROR: ffmpeg and ffprobe are required (in $ROOT/bin or system PATH)." >&2
    exit 1
fi

# Accept URL as argument, falling back to .env
VIDEO_URL="${1:-}"
if [[ -z "$VIDEO_URL" ]]; then
VIDEO_URL="$("$PYTHON_BIN" -c '
from dotenv import dotenv_values
print(dotenv_values(".env").get("VIDEO_URL", "") or "")
')"
fi

if [[ -z "$VIDEO_URL" ]]; then
    echo "ERROR: VIDEO_URL is missing in $ROOT/.env"
    exit 1
fi

mkdir -p input/audio logs

# Fetch video title and ID
TITLE="$("$YTDLP_BIN" --no-warnings --skip-download --no-playlist --print '%(title)s' "$VIDEO_URL")"
VIDEO_ID="$("$YTDLP_BIN" --no-warnings --skip-download --no-playlist --print '%(id)s' "$VIDEO_URL")"

if [[ -z "$TITLE" || -z "$VIDEO_ID" ]]; then
    echo "ERROR: Could not read video metadata."
    exit 1
fi

# Convert title into a filename-safe slug
SLUG="$("$PYTHON_BIN" -c '
import re, sys
print(re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", sys.argv[1].lower())).strip("-"))
' "$TITLE")"

OUTPUT="input/audio/${SLUG}_${VIDEO_ID}.wav"
TITLE_FILE="input/audio/${SLUG}_${VIDEO_ID}.title.txt"
printf '%s\n' "$TITLE" > "$TITLE_FILE"

if [[ -f "$OUTPUT" ]]; then
    echo "Audio already exists: $OUTPUT"
    echo "PIPELINE_METADATA|$VIDEO_ID|$OUTPUT"
    exit 0
fi

echo "Title: $TITLE"
echo "Video ID: $VIDEO_ID"
echo "Downloading audio..."

"$YTDLP_BIN" \
    --no-warnings \
    --no-playlist \
    "${FFMPEG_ARGS[@]}" \
    -f bestaudio \
    -x \
    --audio-format wav \
    --audio-quality 0 \
    --postprocessor-args "ffmpeg:-ar 16000 -ac 1" \
    -o "$ROOT/input/audio/${SLUG}_${VIDEO_ID}.%(ext)s" \
    "$VIDEO_URL"

echo
echo "SUCCESS: Audio saved to $OUTPUT"
ls -lh "$OUTPUT"
echo "PIPELINE_METADATA|$VIDEO_ID|$OUTPUT"
