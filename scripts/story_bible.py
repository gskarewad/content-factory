#!/usr/bin/env python3
"""Use Gemini to create consistent story-level visual metadata."""

import argparse
import json
import os
from pathlib import Path

from common import load_settings
from offline_config import load_offline, stage_signature, work_id


ROOT = Path(__file__).resolve().parents[1]


def request_json(client, model, instruction):
    from google.genai import types

    response = client.models.generate_content(
        model=model, contents=instruction,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    try:
        result = json.loads(response.text or "")
    except (ValueError, TypeError) as error:
        raise RuntimeError("Gemini returned invalid JSON") from error
    if not isinstance(result, dict):
        raise RuntimeError("Gemini did not return a JSON object")
    return result


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def create_bible(source, video_id, output_dir, settings, client):
    cfg = load_offline(settings)
    model = settings["models"]["refinement"]
    signature = stage_signature("story_bible", {"bible_chunk_chars": cfg["scenes"]["bible_chunk_chars"]}, [source],
                                {"model": model, "style": cfg["images"]["style_prompt"], "version": 1})
    progress_path = output_dir / "bible-progress.json"
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if progress["signature"] != signature:
            raise RuntimeError("Story bible progress does not match the input or configuration")
    else:
        progress = {"signature": signature, "chunks": {}}
    text = source.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError("Marathi story is empty")
    size = cfg["scenes"]["bible_chunk_chars"]
    if not isinstance(size, int) or size <= 0:
        raise ValueError("offline.scenes.bible_chunk_chars must be a positive integer")
    chunks = [text[i:i + size] for i in range(0, len(text), size)]
    for index, chunk in enumerate(chunks):
        key = str(index)
        if key not in progress["chunks"]:
            progress["chunks"][key] = request_json(
                client, model,
                "Extract recurring characters, appearance, locations and setting from this Marathi story excerpt. "
                "Use English visual descriptions. Return a JSON object with characters, locations and setting. "
                f"Do not invent details.\n\n{chunk}",
            )
            save_json(progress_path, progress)
    instruction = (
        "Merge these story excerpts into a consistent visual bible. Return JSON with marathi_title (a short, "
        "accurate, engaging Marathi title in Devanagari), characters (array of objects with unique id, name, visual), "
        "and locations (array of objects with unique id, visual). Describe visuals in English; do not invent events.\n"
        + json.dumps(list(progress["chunks"].values()), ensure_ascii=False)
    )
    result = request_json(client, model, instruction)
    if not isinstance(result.get("marathi_title"), str) or not result["marathi_title"].strip():
        raise RuntimeError("Gemini returned no Marathi title")
    for field, keys in (("characters", ("id", "name", "visual")), ("locations", ("id", "visual"))):
        values = result.get(field)
        if not isinstance(values, list) or any(
            not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip() for k in keys)
            for item in values
        ):
            raise RuntimeError(f"Gemini returned invalid {field}")
        if len({item["id"] for item in values}) != len(values):
            raise RuntimeError(f"Gemini returned duplicate {field} IDs")
    result.update(video_id=video_id, title_language="mr", title_source="refined_marathi_story",
                  prompt_model=model, style_prompt=cfg["images"]["style_prompt"], signature=signature)
    save_json(output_dir / "story_metadata.json", result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--video-id", required=True)
    args = parser.parse_args()
    if not args.video_id.endswith("-offline") or work_id(args.video_id[:-8]) != args.video_id:
        parser.error("--video-id must be a valid <video-id>-offline identifier")
    from dotenv import load_dotenv
    from google import genai
    load_dotenv(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for story metadata")
    create_bible(args.source, args.video_id, ROOT / "data" / "images" / args.video_id,
                 load_settings(), genai.Client(api_key=key))


if __name__ == "__main__":
    main()
