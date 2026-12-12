#!/usr/bin/env python3
"""Run the narration stages for a short section without rendering a video."""

import argparse
import shlex
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

from common import resolve_binary


ROOT = Path(__file__).resolve().parent.parent


def nonnegative_seconds(value):
    seconds = int(value)
    if seconds < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return seconds


def positive_seconds(value):
    seconds = nonnegative_seconds(value)
    if seconds == 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return seconds


def download_audio(url):
    command = ["bash", str(ROOT / "scripts" / "download_audio.sh"), url]
    process = subprocess.Popen(
        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    metadata = None
    for line in process.stdout:
        print(line, end="", flush=True)
        if line.startswith("PIPELINE_METADATA|"):
            parts = line.rstrip("\n").split("|", 2)
            if len(parts) == 3:
                metadata = parts[2]
    if process.wait() != 0:
        raise RuntimeError("Audio download failed")
    if not metadata:
        raise RuntimeError("Audio downloader did not return the source path")
    return (ROOT / metadata).resolve()


def run_stage(name, command, expected):
    print(f"\n--- {name} ---", flush=True)
    subprocess.run([str(part) for part in command], cwd=ROOT, check=True)
    if not expected.is_file() or expected.stat().st_size == 0:
        raise RuntimeError(f"{name} did not produce its expected output: {expected}")


def main():
    parser = argparse.ArgumentParser(
        description="Generate narration for a short section of a video or local audio file."
    )
    parser.add_argument("source", help="YouTube URL or path to a local audio file")
    parser.add_argument("--seconds", type=positive_seconds, default=180, help="Section length in seconds (default: 180)")
    parser.add_argument("--start", type=nonnegative_seconds, default=0, help="Start time in seconds (default: 0)")
    parser.add_argument("--voice", help="Override automatic narrator voice selection")
    args = parser.parse_args()

    if args.source.startswith(("https://", "http://")):
        source = download_audio(args.source)
    else:
        source = Path(args.source).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"Source audio not found: {source}")

    sample_root = ROOT / "data" / "audio-tests"
    sample_root.mkdir(parents=True, exist_ok=True)
    output_dir = Path(tempfile.mkdtemp(prefix="sample-", dir=sample_root)).resolve()
    print(f"\nSample output directory: {output_dir}", flush=True)
    clip = output_dir / "source.wav"
    ffmpeg = resolve_binary("ffmpeg", ROOT)
    run_stage(
        "Extracting section",
        [ffmpeg, "-hide_banner", "-y", "-ss", args.start, "-i", source,
         "-t", args.seconds, "-vn", "-ac", "1", "-ar", "16000",
         "-c:a", "pcm_s16le", clip],
        clip,
    )
    with wave.open(str(clip), "rb") as audio:
        if audio.getnframes() == 0:
            raise RuntimeError("The selected section contains no audio; check --start.")

    transcript = output_dir / "source.txt"
    translated = output_dir / "source_marathi.txt"
    refined = output_dir / "source_marathi_refined.txt"
    narration = output_dir / "marathi-kore-full.wav"
    python = sys.executable
    run_stage(
        "Transcribing section",
        [python, ROOT / "scripts" / "transcribe.py", clip, "--output-dir", output_dir],
        transcript,
    )
    run_stage(
        "Translating section",
        [python, ROOT / "scripts" / "translate.py", transcript, "--output-dir", output_dir],
        translated,
    )
    run_stage(
        "Refining narration",
        [python, ROOT / "scripts" / "refine_marathi.py", translated, "--output-dir", output_dir],
        refined,
    )
    tts_command = [
        python, ROOT / "scripts" / "generate_tts.py", refined, "--video-id", output_dir.name,
        "--source-audio", clip, "--output-dir", output_dir,
    ]
    if args.voice:
        tts_command.extend(["--voice", args.voice])
    print("\n--- Generating narration ---", flush=True)
    try:
        subprocess.run([str(part) for part in tts_command], cwd=ROOT, check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            "Narration failed. Retry this sample with:\n"
            + shlex.join(str(part) for part in tts_command)
            + "\nFor a voice-analysis error, add --voice Kore or --voice Charon."
        ) from exc
    if not narration.is_file() or narration.stat().st_size == 0:
        raise RuntimeError(
            "Narration is incomplete, possibly due to TTS quota. Resume with:\n"
            + shlex.join(str(part) for part in tts_command)
        )
    print(f"\nSample narration: {narration}", flush=True)


if __name__ == "__main__":
    main()
