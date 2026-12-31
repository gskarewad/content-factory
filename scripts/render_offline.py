#!/usr/bin/env python3
"""Render scene images and narration as animated landscape and portrait videos."""

import argparse
import hashlib
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import load_settings, resolve_binary
from kenburns import build_xfade_filter, build_zoompan_filter, group_batches, merge_offsets, motion_for, plan_clips
from offline_config import load_offline
from render_portrait import (detect_silences, escape_drawtext, find_font_file,
                             opening_segments, plan_segments, portrait_mode)


ROOT = Path(__file__).resolve().parents[1]
FFMPEG = resolve_binary("ffmpeg", ROOT)


def _run(command):
    subprocess.run([str(value) for value in command], check=True)


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _render_clip(image, clip, output, size, cfg, force, motion_clip=None):
    output.parent.mkdir(parents=True, exist_ok=True)
    sidecar = output.with_suffix(".json")
    signature = {
        "image": _digest(image), "clip": clip, "size": size,
        "motion_clip": _digest(motion_clip) if motion_clip else None,
        "fps": cfg["fps"], "zoom": cfg["zoom"], "upscale_factor": cfg["upscale_factor"],
    }
    if not force and output.is_file() and output.stat().st_size and sidecar.is_file():
        if json.loads(sidecar.read_text(encoding="utf-8")) == signature:
            return output
    temporary = output.with_suffix(".tmp.mp4")
    motion_frames = min(clip["frames"] - 1, max(0, round(2.0 * cfg["fps"]))) if motion_clip else 0
    still_frames = clip["frames"] - motion_frames
    if motion_clip and still_frames:
        zmax = min(cfg["zoom"]["max"], 1 + cfg["zoom"]["rate_per_sec"] * still_frames / cfg["fps"])
        still = build_zoompan_filter(*size, still_frames, cfg["fps"], motion_for(clip["index"]), zmax, cfg)
        motion = (f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase,"
                  f"crop={size[0]}:{size[1]},fps={cfg['fps']},trim=end_frame={motion_frames},"
                  "setpts=PTS-STARTPTS,setsar=1,format=yuv420p[m]")
        command = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", motion_clip, "-i", image,
                   "-filter_complex", f"[0:v]{motion};[1:v]{still}[s];[m][s]concat=n=2:v=1:a=0[v]",
                   "-map", "[v]", "-frames:v", clip["frames"]]
    else:
        zmax = min(cfg["zoom"]["max"], 1 + cfg["zoom"]["rate_per_sec"] * clip["frames"] / cfg["fps"])
        vf = build_zoompan_filter(*size, clip["frames"], cfg["fps"], motion_for(clip["index"]), zmax, cfg)
        command = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", image, "-vf", vf,
                   "-frames:v", clip["frames"]]
    _run(command + ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", temporary])
    temporary.replace(output)
    tmp_sidecar = sidecar.with_suffix(".tmp")
    tmp_sidecar.write_text(json.dumps(signature, sort_keys=True), encoding="utf-8")
    tmp_sidecar.replace(sidecar)
    return output


def _merge(clips, lengths, overlap, cfg, workdir):
    level = 0
    while len(clips) > 1:
        next_clips, next_lengths = [], []
        for group_no, batch in enumerate(group_batches(list(zip(clips, lengths)), cfg["merge_batch"])):
            if len(batch) == 1:
                next_clips.append(batch[0][0])
                next_lengths.append(batch[0][1])
                continue
            paths, frame_counts = zip(*batch)
            offsets, length = merge_offsets(list(frame_counts), overlap, cfg["fps"])
            output = workdir / f"merge-{level}-{group_no}.mp4"
            command = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y"]
            for path in paths:
                command.extend(["-i", path])
            if overlap:
                filters = build_xfade_filter(len(paths), offsets, overlap / cfg["fps"])
                command.extend(["-filter_complex", filters, "-map", f"[v{len(paths) - 1}]"])
            else:
                inputs = "".join(f"[{i}:v]" for i in range(len(paths)))
                command.extend(["-filter_complex", f"{inputs}concat=n={len(paths)}:v=1:a=0[v]", "-map", "[v]"])
            command.extend(["-frames:v", length, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", output])
            _run(command)
            next_clips.append(output)
            next_lengths.append(length)
        clips, lengths = next_clips, next_lengths
        level += 1
    return clips[0]


def _part_ranges(scenes, total, audio):
    if total <= 180:
        return [(0, len(scenes))]
    silences = detect_silences(audio, noise_db=-35, min_silence=0.35)
    secondary = detect_silences(audio, noise_db=-28, min_silence=0.20)
    planned = plan_segments(total, silences, secondary)
    boundaries = [scene["start"] for scene in scenes] + [total]
    cuts = [0]
    for _, desired in planned[:-1]:
        candidates = [
            index for index in range(cuts[-1] + 1, len(scenes))
            if 120 <= boundaries[index] - boundaries[cuts[-1]] <= 180
        ]
        if not candidates:
            raise RuntimeError("Cannot fit portrait parts to scene boundaries within 120–180 seconds")
        cuts.append(min(candidates, key=lambda i: abs(boundaries[i] - desired)))
    cuts.append(len(scenes))
    if boundaries[-1] - boundaries[cuts[-2]] > 180:
        raise RuntimeError("Final portrait part exceeds 180 seconds; adjust scene durations")
    return list(zip(cuts, cuts[1:]))


def _opening_scenes(scenes, start, end, fps):
    selected = []
    for scene in scenes:
        scene_start = max(start, scene["start"])
        scene_end = min(end, scene["end"])
        if round((scene_end - start) * fps) - round((scene_start - start) * fps) < 2:
            continue
        selected.append({**scene, "start": scene_start, "end": scene_end})
    if not selected:
        raise ValueError(f"No scenes cover the opening segment {start}–{end}")
    selected[0]["start"] = start
    selected[-1]["end"] = end
    return selected


def render_range(scenes, audio, image_dir, output, size, cfg, force, label=None, motion_dir=None):
    fps = cfg["fps"]
    start, end = scenes[0]["start"], scenes[-1]["end"]
    total_frames = round((end - start) * fps)
    boundaries = [round((scene["start"] - start) * fps) for scene in scenes] + [total_frames]
    overlap = 2 * round(cfg["transition_seconds"] * fps / 2) if cfg["transition"] == "xfade" else 0
    if len(scenes) > 1:
        shortest = min(b - a for a, b in zip(boundaries, boundaries[1:]))
        overlap = min(overlap, max(0, ((shortest - 1) // 2) * 2))
    planned = plan_clips(boundaries, total_frames, overlap)
    motion_scenes = None
    manifest = motion_dir / "manifest.json" if motion_dir is not None else None
    if manifest is not None and manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        motion_scenes = {int(item["scene_index"]) for item in data.get("clips", [])}
    workdir = output.parent / "_clips" / output.stem
    workdir.mkdir(parents=True, exist_ok=True)
    jobs = []
    with ThreadPoolExecutor(max_workers=cfg["workers"]) as executor:
        for scene, clip in zip(scenes, planned):
            clip["index"] = scene["index"]
            image = image_dir / f"scene-{scene['index'] + 1:04d}.png"
            if not image.is_file():
                raise FileNotFoundError(f"Missing scene image: {image}")
            motion = (motion_dir / f"scene-{scene['index'] + 1:04d}.mp4"
                      if motion_dir is not None and (motion_scenes is None or scene["index"] in motion_scenes)
                      else None)
            if motion is not None and (not motion.is_file() or not motion.stat().st_size):
                motion = None
            clip_path = workdir / f"clip-{scene['index'] + 1:04d}.mp4"
            jobs.append(executor.submit(_render_clip, image, clip, clip_path, size, cfg, force, motion))
        paths = [job.result() for job in jobs]
    merged = _merge(paths, [clip["frames"] for clip in planned], overlap, cfg, workdir)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".tmp.mp4")
    command = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-i", merged,
               "-ss", f"{start:.9f}", "-t", f"{end - start:.9f}", "-i", audio,
               "-map", "0:v:0", "-map", "1:a:0"]
    if label:
        font = find_font_file()
        font_arg = f"fontfile={escape_drawtext(str(font))}:" if font else ""
        command.extend(["-vf", f"drawtext={font_arg}text='{escape_drawtext(label)}':"
                        "fontcolor=white:fontsize=28:box=1:boxcolor=black@0.65:"
                        "boxborderw=12:x=(w-text_w)/2:y=36"])
        if end - start > 0.2:
            command.extend(["-af", f"afade=t=in:st=0:d=0.02,"
                            f"afade=t=out:st={end - start - 0.02:.9f}:d=0.02"])
    command.extend(["-c:v", cfg["encoder"]])
    if cfg["encoder"] == "libx264":
        command.extend(["-preset", cfg["preset"], "-crf", cfg["crf"]])
    command.extend(["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                    "-t", f"{end - start:.9f}", "-movflags", "+faststart", temporary])
    _run(command)
    temporary.replace(output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--orientation", required=True, choices=["landscape", "portrait"])
    parser.add_argument("--audio", required=True, type=Path)
    parser.add_argument("--scenes", required=True, type=Path)
    parser.add_argument("--scenes-dir", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--motion-dir", type=Path)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    cfg = load_offline(settings)["render"]
    if args.workers is not None:
        if args.workers < 1:
            parser.error("--workers must be positive")
        cfg["workers"] = args.workers
    data = json.loads(args.scenes.read_text(encoding="utf-8"))
    scenes = data["scenes"]
    if not scenes:
        parser.error("Scene manifest is empty")
    if args.orientation == "landscape":
        if not args.output:
            parser.error("--output is required for landscape")
        render_range(scenes, args.audio, args.scenes_dir, args.output, cfg["landscape_size"], cfg, args.force,
                     motion_dir=args.motion_dir)
    else:
        if not args.output_dir:
            parser.error("--output-dir is required for portrait")
        mode = portrait_mode(settings)
        if mode == "opening":
            segments = [(start, end, _opening_scenes(scenes, start, end, cfg["fps"]))
                        for start, end in opening_segments(data["total_seconds"])]
        else:
            segments = [(scenes[first]["start"], scenes[last - 1]["end"], scenes[first:last])
                        for first, last in _part_ranges(scenes, data["total_seconds"], args.audio)]
        parts = []
        for index, (start, end, part_scenes) in enumerate(segments, 1):
            name = f"{'short' if mode == 'opening' else 'part'}-{index}.mp4"
            render_range(part_scenes, args.audio, args.scenes_dir, args.output_dir / name,
                         cfg["portrait_size"], cfg, args.force, label=f"Part {index}",
                         motion_dir=args.motion_dir)
            parts.append({"part_number": index, "label": f"Part {index}", "filename": name,
                          "file": str(args.output_dir / name), "start_seconds": start,
                          "end_seconds": end, "duration_seconds": end - start})
        width, height = cfg["portrait_size"]
        manifest = {"video_id": args.video_id, "portrait_mode": mode, "width": width, "height": height,
                    "resolution": f"{width}x{height}", "total_duration_seconds": data["total_seconds"],
                    "part_count": len(parts), "parts": parts}
        path = args.output_dir / "manifest.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)


if __name__ == "__main__":
    main()
