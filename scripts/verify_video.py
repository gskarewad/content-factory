#!/usr/bin/env python3
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from common import resolve_binary

ROOT = SCRIPTS_DIR.parent
FFPROBE = resolve_binary("ffprobe", ROOT)


def probe(path: Path) -> dict:
    result = subprocess.run(
        [str(FFPROBE), "-v", "error", "-show_streams",
         "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


def verify_one(video: Path, expected_duration: float, width: int, height: int, tolerance: float = 2.0) -> None:
    if not video.is_file() or video.stat().st_size == 0:
        sys.exit(f"FAIL: Missing or empty file: {video}")

    video_info = probe(video)
    streams = video_info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if not v or v.get("codec_name") != "h264":
        sys.exit(f"FAIL: H.264 video stream not found in {video}.")
    if (v.get("width"), v.get("height")) != (width, height):
        sys.exit(f"FAIL: Video resolution for {video} is not {width}x{height}.")
    if not a or a.get("codec_name") != "aac":
        sys.exit(f"FAIL: AAC audio stream not found in {video}.")

    video_duration = float(video_info["format"]["duration"])
    difference = abs(video_duration - expected_duration)

    print(f"File: {video.name} | Video: {video_duration:.2f}s | Expected: {expected_duration:.2f}s | Diff: {difference:.2f}s")

    if difference > tolerance:
        sys.exit(f"FAIL: {video.name} duration differs from expected by more than {tolerance:g} seconds.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", help="Video file to verify")
    parser.add_argument("--audio", help="Reference audio file to compare duration against")
    parser.add_argument("--expected-duration", type=float, help="Expected duration in seconds (alternative to --audio)")
    parser.add_argument("--width", type=int, default=854, help="Expected video width (default: 854)")
    parser.add_argument("--height", type=int, default=480, help="Expected video height (default: 480)")
    parser.add_argument("--tolerance", type=float, default=2.0, help="Duration tolerance in seconds (default: 2)")
    parser.add_argument("--manifest", help="Portrait manifest.json file to verify all parts")
    args = parser.parse_args()

    if not 0 <= args.tolerance < float("inf"):
        parser.error("--tolerance must be a nonnegative finite number")

    if args.manifest:
        manifest_path = Path(args.manifest).expanduser().resolve()
        if not manifest_path.is_file() or manifest_path.stat().st_size == 0:
            sys.exit(f"FAIL: Missing or empty manifest: {manifest_path}")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        parts = manifest.get("parts", [])
        if not parts:
            sys.exit(f"FAIL: No parts listed in {manifest_path}")

        width = int(manifest.get("width", 480))
        height = int(manifest.get("height", 854))

        for part in parts:
            part_path = manifest_path.parent / part["filename"]
            verify_one(part_path, float(part["duration_seconds"]), width, height, args.tolerance)

        print(f"PASS: Verified all {len(parts)} portrait video parts.")
        return

    if not args.video:
        sys.exit("FAIL: Provide --video or --manifest.")
    if not args.audio and args.expected_duration is None:
        sys.exit("FAIL: Provide either --audio or --expected-duration.")

    video = Path(args.video).expanduser().resolve()
    if args.audio:
        audio = Path(args.audio).expanduser().resolve()
        if not audio.is_file() or audio.stat().st_size == 0:
            sys.exit(f"FAIL: Missing or empty file: {audio}")
        expected_duration = float(probe(audio)["format"]["duration"])
    else:
        expected_duration = float(args.expected_duration)

    verify_one(video, expected_duration, args.width, args.height, args.tolerance)
    print("PASS: Video output verified.")


if __name__ == "__main__":
    main()
