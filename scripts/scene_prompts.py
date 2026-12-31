#!/usr/bin/env python3
"""Create a Gemini visual prompt for each narration scene."""

import argparse
import json
import os
from pathlib import Path

from common import load_settings
from offline_config import load_offline, stage_signature, work_id
from scene_planner import plan_scenes
from story_bible import request_json, save_json


ROOT = Path(__file__).resolve().parents[1]


def create_scene_prompts(video_id, timeline_path, bible_path, output_path, settings, client):
    cfg = load_offline(settings)
    model = settings["models"]["refinement"]
    signature = stage_signature("scene_prompts", cfg["scenes"], [timeline_path, bible_path],
                                {"model": model, "version": 1})
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    bible = json.loads(bible_path.read_text(encoding="utf-8"))
    if output_path.exists():
        data = json.loads(output_path.read_text(encoding="utf-8"))
        if data.get("signature") != signature:
            print("Scene inputs changed; rebuilding the scene plan and prompts.", flush=True)
            data = None
    else:
        data = None
    if data is None:
        data = {"version": 1, "video_id": video_id, "total_seconds": timeline["total_seconds"],
                "signature": signature,
                "scenes": plan_scenes(timeline["utterances"], timeline["total_seconds"], cfg["scenes"])}
        save_json(output_path, data)
    characters = {item["id"]: item["visual"] for item in bible["characters"]}
    batch_size = cfg["scenes"]["prompt_batch"]
    if not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("offline.scenes.prompt_batch must be positive")
    scenes = data["scenes"]
    for start in range(0, len(scenes), batch_size):
        batch = scenes[start:start + batch_size]
        if all(scene.get("prompt") for scene in batch):
            continue
        request = {
            "bible": bible,
            "previous_summary": scenes[start - 1].get("summary") if start else None,
            "scenes": [{"index": scene["index"], "text": scene["text"]} for scene in batch],
        }
        instruction = (
            "Write accurate English visual prompts for the Marathi story scenes, using the character IDs in the "
            "bible. Return JSON: {\"scenes\":[{\"index\":0,\"prompt\":\"...\",\"characters\":[\"id\"],"
            "\"shot\":\"wide\",\"summary\":\"...\",\"hero\":false}]}. Give exactly one entry per input scene, preserve "
            "indices, avoid invented actions and on-image text. Mark hero true only for visually decisive action "
            "moments; normally fewer than one in five scenes. Context:\n" + json.dumps(request, ensure_ascii=False)
        )
        error = None
        for _ in range(3):
            try:
                response = request_json(client, model, instruction)
                items = response.get("scenes")
                if not isinstance(items, list) or len(items) != len(batch):
                    raise ValueError("incorrect number of scenes")
                by_index = {item["index"]: item for item in items}
                if set(by_index) != {scene["index"] for scene in batch}:
                    raise ValueError("scene indices do not match")
                for scene in batch:
                    item = by_index[scene["index"]]
                    ids = item["characters"]
                    if (not isinstance(ids, list) or any(not isinstance(cid, str) or cid not in characters for cid in ids)
                            or not all(isinstance(item.get(key), str) and item[key].strip()
                                       for key in ("prompt", "shot", "summary"))
                            or not isinstance(item.get("hero", False), bool)):
                        raise ValueError("invalid scene fields")
                break
            except (RuntimeError, ValueError, KeyError, TypeError) as exc:
                error = exc
        else:
            raise RuntimeError(f"Gemini failed to provide valid prompts for scene batch {start}: {error}")
        for scene in batch:
            item = by_index[scene["index"]]
            prompt = " ".join([bible["style_prompt"], *(characters[cid] for cid in item["characters"]),
                               item["prompt"], "No text, captions, logos or watermarks."])
            scene.update(prompt=" ".join(prompt.split()[:150]), characters=item["characters"],
                         shot=item["shot"], summary=item["summary"], hero=item.get("hero", False))
        save_json(output_path, data)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--timeline", type=Path, required=True)
    parser.add_argument("--scenes", type=Path)
    args = parser.parse_args()
    if not args.video_id.endswith("-offline") or work_id(args.video_id[:-8]) != args.video_id:
        parser.error("--video-id must be a valid <video-id>-offline identifier")
    output_dir = ROOT / "data" / "images" / args.video_id
    from dotenv import load_dotenv
    from google import genai
    load_dotenv(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for scene prompts")
    create_scene_prompts(args.video_id, args.timeline, output_dir / "story_metadata.json",
                         args.scenes or output_dir / "scenes.json", load_settings(), genai.Client(api_key=key))


if __name__ == "__main__":
    main()
