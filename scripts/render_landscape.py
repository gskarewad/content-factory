#!/usr/bin/env python3
import argparse
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from common import resolve_binary

ROOT = SCRIPTS_DIR.parent
FFMPEG = resolve_binary("ffmpeg", ROOT)

parser = argparse.ArgumentParser(description="Render a 480p landscape story video.")
parser.add_argument("--audio", required=True)
parser.add_argument("--image", required=True)
parser.add_argument("--video-id", required=True)
parser.add_argument("--output", required=True)
args = parser.parse_args()

audio = Path(args.audio).expanduser().resolve()
image = Path(args.image).expanduser().resolve()
output = Path(args.output).expanduser().resolve()

for path in (audio, image):
    if not path.is_file():
        raise SystemExit(f"File not found: {path}")

output.parent.mkdir(parents=True, exist_ok=True)

if output.is_file() and output.stat().st_size > 0:
    print(f"Skipping existing video: {output}")
    raise SystemExit(0)

command = [
    str(FFMPEG), "-hide_banner", "-y",
    "-loop", "1", "-framerate", "30", "-i", str(image),
    "-i", str(audio),
    "-map", "0:v:0", "-map", "1:a:0",
    "-vf", "scale=854:480:flags=lanczos,format=yuv420p",
    "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
    "-crf", "23", "-r", "30",
    "-c:a", "aac", "-b:a", "128k",
    "-shortest", "-movflags", "+faststart",
    str(output)
]

print(f"Video ID: {args.video_id}")
print(f"Audio:    {audio}")
print(f"Image:    {image}")
print(f"Output:   {output}")
print("Starting landscape render...")

subprocess.run(command, check=True)
print(f"Render completed: {output}")
