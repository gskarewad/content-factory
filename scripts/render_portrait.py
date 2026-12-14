#!/usr/bin/env python3
import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from common import load_settings, resolve_binary

ROOT = SCRIPTS_DIR.parent
FFMPEG = resolve_binary("ffmpeg", ROOT)
FFPROBE = resolve_binary("ffprobe", ROOT)

FONT_CANDIDATES = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
)

SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9]+(?:\.[0-9]+)?)")
SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9]+(?:\.[0-9]+)?)")


def portrait_mode(settings: dict) -> str:
    mode = settings.get("output", {}).get("portrait_mode", "opening")
    if mode not in ("opening", "full"):
        raise ValueError("output.portrait_mode must be 'opening' or 'full'.")
    return mode


def opening_segments(total_duration: float) -> list[tuple[float, float]]:
    if not math.isfinite(total_duration) or total_duration <= 0:
        raise ValueError("Narration duration must be positive and finite.")
    return [(start, min(start + 30.0, total_duration))
            for start in (0.0, 30.0) if start < total_duration]


def manifest_matches_mode(manifest: dict, mode: str) -> bool:
    return manifest.get("portrait_mode", "full") == mode


def get_audio_duration(audio_path: Path) -> float:
    """Return the duration of an audio file in seconds using ffprobe."""
    result = subprocess.run(
        [
            str(FFPROBE),
            "-v", "error",
            "-show_format",
            "-of", "json",
            str(audio_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(result.stdout)
    return float(info["format"]["duration"])


def detect_silences(audio_path: Path, noise_db: int = -35, min_silence: float = 0.35) -> list[float]:
    """Detect silence intervals via ffmpeg silencedetect and return their midpoints."""
    result = subprocess.run(
        [
            str(FFMPEG),
            "-hide_banner",
            "-i", str(audio_path),
            "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}",
            "-f", "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    midpoints = []
    current_start = None
    for line in result.stderr.splitlines():
        start_match = SILENCE_START_RE.search(line)
        if start_match:
            current_start = float(start_match.group(1))
            continue

        end_match = SILENCE_END_RE.search(line)
        if end_match and current_start is not None:
            end_time = float(end_match.group(1))
            midpoints.append((current_start + end_time) / 2.0)
            current_start = None

    return sorted(midpoints)


def pick_cut_in_window(
    candidates: list[float],
    win_start: float,
    win_end: float,
    ideal_cut: float,
) -> float | None:
    """Return the candidate timestamp inside [win_start, win_end] closest to ideal_cut."""
    in_window = [t for t in candidates if win_start <= t <= win_end]
    if not in_window:
        return None
    return min(in_window, key=lambda t: abs(t - ideal_cut))


def plan_segments(
    total_duration: float,
    primary_silences: list[float],
    secondary_silences: list[float],
    min_dur: float = 120.0,
    target_dur: float = 150.0,
    max_dur: float = 180.0,
) -> list[tuple[float, float]]:
    """Split total_duration into balanced segments between min_dur and max_dur."""
    if not (0 < min_dur <= target_dur <= max_dur):
        raise ValueError("Durations must satisfy 0 < min_duration <= target_duration <= max_duration.")

    if total_duration <= max_dur:
        return [(0.0, total_duration)]

    segments: list[tuple[float, float]] = []
    cursor = 0.0

    while True:
        remaining = total_duration - cursor
        if remaining <= max_dur:
            segments.append((cursor, total_duration))
            break

        n_min = math.ceil(remaining / max_dur)
        n_max = math.floor(remaining / min_dur)

        if n_max >= n_min:
            n_parts = max(n_min, min(n_max, round(remaining / target_dur)))
            low_step = max(min_dur, remaining - (n_parts - 1) * max_dur)
            high_step = min(max_dur, remaining - (n_parts - 1) * min_dur)
        else:
            # Happens only when max_dur < remaining < 2 * min_dur (e.g. 180s-240s).
            n_parts = 2
            ideal_step = remaining / 2.0
            low_step = max(30.0, ideal_step - 25.0)
            high_step = min(max_dur, ideal_step + 25.0)

        ideal_cut = cursor + (remaining / n_parts)
        win_start = cursor + low_step
        win_end = cursor + high_step

        cut = pick_cut_in_window(primary_silences, win_start, win_end, ideal_cut)
        if cut is None:
            cut = pick_cut_in_window(secondary_silences, win_start, win_end, ideal_cut)
        if cut is None:
            cut = max(win_start, min(win_end, ideal_cut))

        segments.append((cursor, cut))
        cursor = cut

    return segments


def find_font_file() -> Path | None:
    """Return the first available TrueType font path on the system."""
    for candidate in FONT_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def escape_drawtext(value: str) -> str:
    """Escape special characters for ffmpeg's drawtext filter."""
    return (
        value.replace("\\", "\\\\")
        .replace(":", "\\:")
        .replace("'", "\\'")
    )


def build_video_filter(width: int, height: int, label_text: str | None, font_path: Path | None) -> str:
    """Build the ffmpeg video filter chain for portrait rendering."""
    filters = [
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos",
        f"crop={width}:{height}",
        "setsar=1",
    ]

    if label_text:
        escaped_text = escape_drawtext(label_text)
        font_arg = f"fontfile={escape_drawtext(str(font_path))}:" if font_path else ""
        filters.append(
            f"drawtext={font_arg}text='{escaped_text}':fontcolor=white:fontsize=28:"
            f"box=1:boxcolor=black@0.65:boxborderw=12:x=(w-text_w)/2:y=36"
        )

    filters.append("format=yuv420p")
    return ",".join(filters)


def render_part(
    image: Path,
    audio: Path,
    output: Path,
    start: float,
    end: float,
    width: int,
    height: int,
    label_text: str | None,
    font_path: Path | None,
) -> None:
    """Render one numbered portrait MP4 segment from start to end seconds."""
    duration = end - start
    if duration <= 0:
        raise ValueError(f"Invalid segment duration: {start} -> {end}")

    vf = build_video_filter(width, height, label_text, font_path)
    tmp_output = output.with_suffix(".tmp.mp4")

    command = [
        str(FFMPEG), "-hide_banner", "-y",
        "-loop", "1", "-framerate", "30", "-i", str(image),
        "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(audio),
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", vf,
    ]

    if duration > 0.2:
        fade_out_start = max(0.0, duration - 0.02)
        command.extend([
            "-af", f"afade=t=in:st=0:d=0.02,afade=t=out:st={fade_out_start:.3f}:d=0.02",
        ])

    command.extend([
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
        "-crf", "23", "-r", "30",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", "-movflags", "+faststart",
        str(tmp_output),
    ])

    subprocess.run(command, check=True)
    tmp_output.replace(output)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render opening Shorts or split narration into numbered portrait parts."
    )
    parser.add_argument("--video-id", required=True, help="YouTube video ID")
    parser.add_argument("--audio", help="Path to narration WAV (defaults to data/audio/<video-id>/marathi-kore-full.wav)")
    parser.add_argument("--image", help="Path to portrait image (defaults to data/images/<video-id>/portrait.png)")
    parser.add_argument("--output-dir", help="Output directory (defaults to data/video/<video-id>/portrait)")
    parser.add_argument("--width", type=int, default=480, help="Output video width (default: 480)")
    parser.add_argument("--height", type=int, default=854, help="Output video height (default: 854)")
    parser.add_argument("--min-duration", type=float, default=120.0, help="Minimum part duration in seconds (default: 120)")
    parser.add_argument("--target-duration", type=float, default=150.0, help="Target part duration in seconds (default: 150)")
    parser.add_argument("--max-duration", type=float, default=180.0, help="Maximum part duration in seconds (default: 180)")
    parser.add_argument("--label-prefix", default="Part", help="On-screen label prefix (default: 'Part')")
    parser.add_argument("--no-label", action="store_true", help="Disable the on-screen 'Part N' overlay")
    parser.add_argument("--force", action="store_true", help="Re-render parts even if files already exist")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    mode = portrait_mode(load_settings())

    audio = Path(args.audio).expanduser().resolve() if args.audio else (
        ROOT / "data" / "audio" / args.video_id / "marathi-kore-full.wav"
    )
    image = Path(args.image).expanduser().resolve() if args.image else (
        ROOT / "data" / "images" / args.video_id / "portrait.png"
    )
    output_dir = Path(args.output_dir).expanduser().resolve() if args.output_dir else (
        ROOT / "data" / "video" / args.video_id / "portrait"
    )

    for path in (audio, image):
        if not path.is_file() or path.stat().st_size == 0:
            raise SystemExit(f"Required input file not found or empty: {path}")

    output_dir.mkdir(parents=True, exist_ok=True)
    font_path = None if args.no_label else find_font_file()

    if not args.no_label and font_path is None:
        print("Warning: No standard TTF font file found; relying on ffmpeg fontconfig default.", flush=True)

    total_duration = get_audio_duration(audio)
    print(f"Video ID:       {args.video_id}")
    print(f"Audio:          {audio} ({total_duration:.2f}s)")
    print(f"Portrait image: {image}")
    print(f"Output dir:     {output_dir}")
    print(f"Resolution:     {args.width}x{args.height}")

    if mode == "opening":
        segments = opening_segments(total_duration)
    else:
        print("Detecting natural pauses for splitting...", flush=True)
        primary_silences = detect_silences(audio, noise_db=-35, min_silence=0.35)
        secondary_silences = detect_silences(audio, noise_db=-28, min_silence=0.20)
        segments = plan_segments(
            total_duration=total_duration,
            primary_silences=primary_silences,
            secondary_silences=secondary_silences,
            min_dur=args.min_duration,
            target_dur=args.target_duration,
            max_dur=args.max_duration,
        )

    manifest_path = output_dir / "manifest.json"
    previous = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    previous_parts = {part["filename"]: part for part in previous.get("parts", [])}

    print(f"Planned parts:  {len(segments)}", flush=True)
    parts_manifest = []

    for index, (start, end) in enumerate(segments, 1):
        filename = f"{'short' if mode == 'opening' else 'part'}-{index}.mp4"
        part_path = output_dir / filename
        label_text = None if args.no_label else f"{args.label_prefix} {index}"
        duration = end - start

        if not args.force and part_path.is_file() and part_path.stat().st_size > 0:
            previous_part = previous_parts.get(filename, {})
            if (not manifest_matches_mode(previous, mode)
                    or previous_part.get("start_seconds") != round(start, 3)
                    or previous_part.get("end_seconds") != round(end, 3)):
                raise SystemExit(f"Existing {part_path} does not match the requested segment; use --force to replace it.")
            print(f"[{index}/{len(segments)}] Skipping existing {filename} ({start:.2f}s - {end:.2f}s, {duration:.2f}s)")
        else:
            print(f"[{index}/{len(segments)}] Rendering {filename} ({start:.2f}s - {end:.2f}s, {duration:.2f}s)...")
            render_part(
                image=image,
                audio=audio,
                output=part_path,
                start=start,
                end=end,
                width=args.width,
                height=args.height,
                label_text=label_text,
                font_path=font_path,
            )
            print(f"Saved: {part_path}")

        parts_manifest.append({
            "part_number": index,
            "label": label_text,
            "filename": filename,
            "file": str(part_path),
            "start_seconds": round(start, 3),
            "end_seconds": round(end, 3),
            "duration_seconds": round(duration, 3),
        })

    manifest = {
        "video_id": args.video_id,
        "portrait_mode": mode,
        "resolution": f"{args.width}x{args.height}",
        "width": args.width,
        "height": args.height,
        "total_duration_seconds": round(total_duration, 3),
        "part_count": len(parts_manifest),
        "parts": parts_manifest,
    }

    tmp_manifest = manifest_path.with_suffix(".tmp")
    tmp_manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    tmp_manifest.replace(manifest_path)

    print(f"\nPortrait parts completed ({len(parts_manifest)} files).")
    print(f"Manifest: {manifest_path}")


if __name__ == "__main__":
    main()
