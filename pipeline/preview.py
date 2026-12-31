"""Mock end-to-end smoke renderer for planner validation."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import yaml

from pipeline.planner import GeminiPlanner
from pipeline.schemas import PlannerRequest


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "configs" / "config.yaml"


def _run(command: list[object]) -> None:
    subprocess.run([str(value) for value in command], cwd=ROOT, check=True)


def _srt_time(seconds: float) -> str:
    milliseconds = round(seconds * 1000)
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    secs, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{milliseconds:03d}"


def _write_srt(path: Path, lines: list[tuple[float, float, str]]) -> None:
    blocks = [
        f"{index}\n{_srt_time(start)} --> {_srt_time(end)}\n{text}"
        for index, (start, end, text) in enumerate(lines, 1)
    ]
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def _project_id(premise: str, seconds: int) -> str:
    digest = hashlib.sha256(f"{premise}\n{seconds}".encode("utf-8")).hexdigest()[:12]
    return f"smoke-{digest}"


def run_mock_preview(
    premise: str,
    seconds: int = 30,
    config_path: Path = DEFAULT_CONFIG,
    output_root: Path | None = None,
) -> dict[str, str]:
    """Create a short silent placeholder video from a validated mock drama plan."""
    if not 3 <= seconds <= 300:
        raise ValueError("Preview duration must be between 3 and 300 seconds")
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    if config.get("mode") != "mock":
        raise ValueError("run_mock_preview only supports config mode 'mock'")
    planner = GeminiPlanner(config)
    root = Path(output_root or config["project"]["workspace_root"])
    project = root / _project_id(" ".join(premise.split()), seconds)
    project.mkdir(parents=True, exist_ok=True)
    plan = planner.plan(
        PlannerRequest(premise=premise, target_minutes=5, language="hi"),
        project / "script.json",
    )

    clips = project / "clips"
    clips.mkdir(exist_ok=True)
    audio_dir = project / "audio"
    audio_dir.mkdir(exist_ok=True)
    images_dir = project / "images"
    images_dir.mkdir(exist_ok=True)
    width = int(config["assembly"]["width"])
    height = int(config["assembly"]["height"])
    fps = int(config["assembly"]["fps"])
    scene_count = len(plan.scenes)
    duration_per_scene = seconds / scene_count
    subtitle_lines: list[tuple[float, float, str]] = []
    scene_paths: list[Path] = []
    timeline = 0.0

    for scene_index, scene in enumerate(plan.scenes):
        clip = clips / f"{scene.scene_id}.mp4"
        image = images_dir / f"{scene.scene_id}.png"
        audio = audio_dir / f"{scene.scene_id}.wav"
        if not image.exists():
            colors = ("0x26354a", "0x3b2438")
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"color=c={colors[scene_index % 2]}:s={width}x{height}:d=1",
                "-frames:v", "1", str(image),
            ])
        if not audio.exists():
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", f"anullsrc=r=24000:cl=mono",
                "-t", f"{duration_per_scene:.6f}", "-c:a", "pcm_s16le", str(audio),
            ])
        if not clip.exists():
            frames = round(duration_per_scene * fps)
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-loop", "1", "-framerate", str(fps), "-i", str(image),
                "-i", str(audio),
                "-vf",
                (
                    f"zoompan=z='min(zoom+0.00008,1.08)':x='iw/2-(iw/zoom/2)':"
                    f"y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
                ),
                "-frames:v", str(frames), "-t", f"{duration_per_scene:.6f}",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(clip),
            ])
        scene_paths.append(clip)
        dialogue_duration = duration_per_scene / len(scene.dialogue)
        for line_index, line in enumerate(scene.dialogue):
            start = timeline + line_index * dialogue_duration
            end = timeline + (line_index + 1) * dialogue_duration
            subtitle_lines.append((start, end, f"{line.character_id}: {line.text}"))
        timeline += duration_per_scene

    concat = project / "concat.txt"
    concat.write_text(
        "".join(f"file '{path.resolve()}'\n" for path in scene_paths),
        encoding="utf-8",
    )
    assembled = project / "assembled.mp4"
    if not assembled.exists():
        _run([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat),
            "-c", "copy", str(assembled),
        ])

    subtitles = project / "subtitles.srt"
    _write_srt(subtitles, subtitle_lines)
    final = project / "final.mp4"
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(assembled), "-vf", f"subtitles={subtitles}",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-t", str(seconds), "-movflags", "+faststart", str(final),
    ])
    manifest = {
        "mode": "mock",
        "duration_seconds": seconds,
        "scenes": [scene.scene_id for scene in plan.scenes],
        "workspace": str(project.resolve()),
        "script": str((project / "script.json").resolve()),
        "subtitles": str(subtitles.resolve()),
        "video": str(final.resolve()),
    }
    (project / "preview-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest

