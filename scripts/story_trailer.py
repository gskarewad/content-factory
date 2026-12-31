#!/usr/bin/env python3
"""Planning and helpers for an exact-duration Marathi trailer."""

import argparse
import json
from pathlib import Path

from story_bible import save_json


def plan_trailer_scenes(scene_indices, all_scenes, duration):
    if not 15 <= duration <= 60:
        raise ValueError(f"Trailer audio duration is {duration:.2f}s; required range is 15–60s")
    by_index = {scene["index"]: scene for scene in all_scenes}
    selected = []
    for index in scene_indices:
        if index not in by_index:
            raise ValueError(f"Trailer references missing scene {index}")
        if index not in selected:
            selected.append(index)
    if not selected:
        raise ValueError("Trailer scene plan is empty")
    if len(selected) > 6:
        raise ValueError("Trailer scene plan selects more than six scenes")
    count = len(selected)
    nominal = [duration * (index + 1) / count for index in range(count)]
    starts = [0.0] + nominal[:-1]
    return [
        {"index": scene_index, "start": round(start, 6), "end": round(end, 6),
         "source_scene_index": scene_index}
        for scene_index, start, end in zip(selected, starts, nominal)
    ]


def build_trailer_plan(metadata_path, scenes_path, timeline_path, output_path):
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    scene_manifest = json.loads(scenes_path.read_text(encoding="utf-8"))
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    duration = float(timeline["total_seconds"])
    planned = plan_trailer_scenes(
        metadata["trailer_scene_plan"], scene_manifest["scenes"], duration)
    by_index = {scene["index"]: scene for scene in scene_manifest["scenes"]}
    for item in planned:
        source = by_index[item["source_scene_index"]]
        item.update(text=source.get("text", ""), prompt=source.get("prompt", ""))
    manifest = {"version": 1, "total_seconds": duration, "scenes": planned,
                "exact_audio_coverage": True,
                "source_scene_indices": metadata["trailer_scene_plan"]}
    save_json(output_path, manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--scenes", type=Path, required=True)
    parser.add_argument("--timeline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    build_trailer_plan(args.metadata, args.scenes, args.timeline, args.output)


if __name__ == "__main__":
    main()
