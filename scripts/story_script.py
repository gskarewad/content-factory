#!/usr/bin/env python3
"""Resumeable Gemini generation for a long, bilingual story script."""

import argparse
import hashlib
import json
import os
import re
from pathlib import Path

from common import load_settings
from offline_config import work_id
from story_bible import request_json, save_json

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PROMPT_VERSION = 2
METADATA_PROMPT_VERSION = 1


def story_id(premise: str, target_minutes: int) -> str:
    normalized = " ".join(premise.split()).casefold()
    if not normalized:
        raise ValueError("Premise is empty")
    if target_minutes < 30:
        raise ValueError("A story video must be at least 30 minutes")
    if target_minutes > 60:
        raise ValueError("A story video cannot exceed 60 minutes")
    digest = hashlib.sha256(f"{normalized}\n{target_minutes}".encode("utf-8")).hexdigest()[:16]
    return f"story-{digest}-offline"


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or empty {field}")
    return value.strip()


def _devanagari_ratio(text):
    letters = [char for char in text if char.isalpha()]
    return sum("\u0900" <= char <= "\u097f" for char in letters) / max(1, len(letters))


def validate_chapter(chapter, expected_index):
    if not isinstance(chapter, dict):
        raise ValueError("Chapter must be an object")
    if chapter.get("index") != expected_index:
        raise ValueError(f"Expected chapter index {expected_index}")
    title_mr = _text(chapter.get("title_mr"), "title_mr")
    title_hi = _text(chapter.get("title_hi"), "title_hi")
    marathi, hindi = _text(chapter.get("mr"), "mr"), _text(chapter.get("hi"), "hi")
    if _devanagari_ratio(marathi) < 0.70 or _devanagari_ratio(hindi) < 0.70:
        raise ValueError("Marathi and Hindi chapter text must be predominantly Devanagari")
    if _devanagari_ratio(title_mr) < 0.50 or _devanagari_ratio(title_hi) < 0.50:
        raise ValueError("Chapter titles must be in Marathi and Hindi")
    for key in ("summary_mr", "visual_summary"):
        _text(chapter.get(key), key)
    if _devanagari_ratio(chapter["summary_mr"]) < 0.50:
        raise ValueError("Chapter summary_mr must be Marathi Devanagari text")
    return chapter


def validate_story(story, target_minutes):
    if not 30 <= target_minutes <= 60:
        raise ValueError("Story target duration must be between 30 and 60 minutes")
    for key in ("id", "premise", "model", "signature"):
        _text(story.get(key), key)
    if story.get("target_minutes") != target_minutes:
        raise ValueError("Story target duration changed")
    chapters = story.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("Story has no chapters")
    for index, chapter in enumerate(chapters):
        validate_chapter(chapter, index)
    word_count = len(" ".join(chapter["mr"] for chapter in chapters).split())
    if word_count < target_minutes * 110:
        raise ValueError("Marathi script is too short for the requested duration (expected about 110+ words/minute)")
    if word_count > target_minutes * 170:
        raise ValueError("Marathi script is too long for the requested duration (expected about 170 or fewer words/minute)")
    return story


def validate_metadata(metadata, scenes=None):
    title = _text(metadata.get("title"), "metadata.title")
    if len(title) > 100:
        raise ValueError("YouTube title exceeds 100 characters")
    description = _text(metadata.get("description"), "metadata.description")
    if len(description) > 5000:
        raise ValueError("YouTube description exceeds 5000 characters")
    tags = metadata.get("tags")
    if not isinstance(tags, list) or not tags or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
        raise ValueError("YouTube tags must be a non-empty string array")
    chapters = metadata.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("YouTube chapters are empty")
    last_seconds = -1
    for chapter in chapters:
        if not isinstance(chapter, dict) or not isinstance(chapter.get("seconds"), int):
            raise ValueError("Each metadata chapter needs integer seconds")
        if chapter["seconds"] < 0 or chapter["seconds"] <= last_seconds:
            raise ValueError("Metadata chapters must use increasing nonnegative times")
        _text(chapter.get("title"), "chapter.title")
        last_seconds = chapter["seconds"]
    if chapters[0]["seconds"] != 0:
        raise ValueError("YouTube chapters must begin at 0 seconds")
    for key in ("thumbnail_prompt", "trailer_script_mr", "trailer_title", "trailer_description", "disclosure"):
        _text(metadata.get(key), key)
    words = len(metadata["trailer_script_mr"].split())
    if not 30 <= words <= 110:
        raise ValueError("Trailer hook script should be approximately 15–60 seconds")
    if _devanagari_ratio(metadata["trailer_script_mr"]) < 0.70:
        raise ValueError("Trailer hook script must be Marathi")
    plan = metadata.get("trailer_scene_plan")
    if not isinstance(plan, list) or not 1 <= len(plan) <= 6:
        raise ValueError("Trailer scene plan must select 1–6 scenes")
    if scenes is not None:
        valid = {scene["index"] for scene in scenes}
        if any(not isinstance(item, int) or isinstance(item, bool) or item not in valid for item in plan):
            raise ValueError("Trailer scene plan contains an unknown scene")
    if "AI" not in metadata["disclosure"] and "artificial" not in metadata["disclosure"].lower():
        raise ValueError("Synthetic/AI visual disclosure is missing")
    return metadata


def generate_story(premise, identifier, target_minutes, output_dir, client, model):
    output_dir.mkdir(parents=True, exist_ok=True)
    source = output_dir / "premise.txt"
    if source.exists() and source.read_text(encoding="utf-8").strip() != premise.strip():
        raise RuntimeError("Premise differs for the deterministic story ID")
    save_json(output_dir / "input.json", {
        "id": identifier, "premise": premise.strip(), "target_minutes": target_minutes,
        "prompt_version": SCRIPT_PROMPT_VERSION,
    })
    source.write_text(premise.strip() + "\n", encoding="utf-8")
    signature = hashlib.sha256(
        f"{SCRIPT_PROMPT_VERSION}\n{model}\n{target_minutes}\n{premise.strip()}".encode("utf-8")
    ).hexdigest()
    progress_path = output_dir / "script-progress.json"
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if progress.get("signature") != signature:
            raise RuntimeError("Script progress does not match premise/model/prompt version")
    else:
        progress = {"signature": signature, "prompt_version": SCRIPT_PROMPT_VERSION,
                    "outline": None, "chapters": {}}
        save_json(progress_path, progress)
    if progress["outline"] is None:
        outline = request_json(client, model, (
            "You are a Marathi fiction writer and story developer. Expand this premise into an original, coherent "
            "long-form character drama. Develop a clear protagonist want, escalating obstacles, causal turns, "
            "character arcs, setup/payoff, and a satisfying ending before drafting chapters. "
            f"Plan about {target_minutes} narration minutes with 110-140 Marathi words/minute. "
            "Return JSON {outline:[{index,title_mr,title_hi,summary_mr,visual_summary}]} with 10-24 chapters "
            "(normally one chapter every 2-4 minutes), strong beginning/middle/end, culturally grounded details, "
            "and no copyrighted characters. Each visual_summary must identify filmable character actions and "
            "locations without changing the story. "
            f"Premise: {premise.strip()}"
        ))
        items = outline.get("outline")
        if not isinstance(items, list) or not 10 <= len(items) <= 24:
            raise RuntimeError("Gemini outline must contain 10–24 chapters")
        indices = [item.get("index") for item in items]
        if indices == list(range(1, len(items) + 1)):
            for item in items:
                item["index"] -= 1
        elif indices != list(range(len(items))):
            raise RuntimeError("Gemini outline indices are invalid")
        for item in items:
            for key in ("title_mr", "title_hi", "summary_mr", "visual_summary"):
                _text(item.get(key), key)
            if _devanagari_ratio(item["title_mr"]) < 0.50 or _devanagari_ratio(item["title_hi"]) < 0.50:
                raise RuntimeError("Gemini outline titles must be Marathi and Hindi")
            if _devanagari_ratio(item["summary_mr"]) < 0.50:
                raise RuntimeError("Gemini outline summary_mr must be Marathi")
        progress["outline"] = items
        save_json(progress_path, progress)
    chapters = progress["chapters"]
    context = ""
    for index, planned in enumerate(progress["outline"]):
        key = str(index)
        if key in chapters:
            chapter = validate_chapter(chapters[key], index)
        else:
            word_target = max(280, round(target_minutes * 125 / len(progress["outline"])))
            response = request_json(client, model, (
                "Write one chapter from this approved outline. Return one JSON object with index, title_mr, "
                "title_hi, mr, hi, summary_mr, visual_summary. Preserve facts and characters. Marathi text must "
                f"be about {word_target} words and Hindi must faithfully translate it. Continue naturally; do not "
                "repeat the preceding ending or add headings inside narration.\n"
                f"Planned chapter: {json.dumps(planned, ensure_ascii=False)}\n"
                f"Previous ending: {context[-1200:]}\n"
                f"Premise: {premise.strip()}"
            ))
            chapter = validate_chapter(response, index)
            chapters[key] = chapter
            save_json(progress_path, progress)
        context = chapter["mr"]
    result = {
        "version": 1, "id": identifier, "premise": premise.strip(), "target_minutes": target_minutes,
        "model": model, "signature": signature, "outline": progress["outline"],
        "chapters": [chapters[str(index)] for index in range(len(progress["outline"]))],
    }
    validate_story(result, target_minutes)
    save_json(output_dir / "story.json", result)
    (output_dir / "script-mr.txt").write_text(
        "\n\n".join(chapter["mr"].strip() for chapter in result["chapters"]) + "\n", encoding="utf-8")
    (output_dir / "script-hi.txt").write_text(
        "\n\n".join(chapter["hi"].strip() for chapter in result["chapters"]) + "\n", encoding="utf-8")
    return result


def generate_metadata(story_path, scenes_path, output_path, client, model, total_seconds=None):
    story = json.loads(story_path.read_text(encoding="utf-8"))
    scene_items = json.loads(scenes_path.read_text(encoding="utf-8")).get("scenes", []) \
        if scenes_path.exists() else []
    scene_count = len(scene_items) if scene_items else 24
    signature_path = output_path.with_suffix(".signature.json")
    signature = hashlib.sha256(
        f"{METADATA_PROMPT_VERSION}\n{model}\n{story_path.read_bytes().hex()}\n{scene_count}\n{total_seconds}".encode("utf-8")
    ).hexdigest()
    if output_path.exists() and signature_path.exists():
        current = json.loads(signature_path.read_text(encoding="utf-8"))
        if current.get("signature") == signature:
            return validate_metadata(json.loads(output_path.read_text(encoding="utf-8")),
                                     scene_items or None)
    response = request_json(client, model, (
        "Create publication metadata for this Marathi long-form fiction video. Return JSON with: title (<=100 "
        "characters), description (<=5000, engaging Marathi with English disclosure), tags (array), chapters "
        "(array {seconds,title}, first at 0), thumbnail_prompt (English, cinematic, no text), trailer_script_mr "
        "(Marathi narration suitable for 15-60 seconds), trailer_title, trailer_description, disclosure (explicitly "
        "say realistic visuals are AI-generated/synthetic), trailer_scene_plan (1-6 integer scene indices). "
        f"There are {scene_count} indexed scenes. The exact video duration is {total_seconds} seconds; every "
        f"chapter timestamp must be within that duration. Story: {json.dumps(story, ensure_ascii=False)[:50000]}"
    ))
    metadata = validate_metadata(response, scene_items or None)
    if total_seconds is not None and any(item["seconds"] > total_seconds for item in metadata["chapters"]):
        raise RuntimeError("Gemini produced a chapter timestamp beyond the actual video duration")
    metadata["prompt_version"] = METADATA_PROMPT_VERSION
    metadata["signature"] = signature
    save_json(output_path, metadata)
    save_json(signature_path, {"signature": signature})
    return metadata


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--premise", required=True)
    parser.add_argument("--target-minutes", type=int, default=30)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--id")
    parser.add_argument("--metadata", action="store_true")
    parser.add_argument("--scenes", type=Path)
    parser.add_argument("--total-seconds", type=float)
    args = parser.parse_args()
    identifier = args.id or story_id(args.premise, args.target_minutes)
    if not identifier.endswith("-offline") or work_id(identifier[:-8]) != identifier:
        parser.error("--id must be a valid <story-id>-offline identifier")
    from dotenv import load_dotenv
    from google import genai
    load_dotenv(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for story generation")
    settings = load_settings()
    client = genai.Client(api_key=key)
    if args.metadata:
        if not args.scenes or args.total_seconds is None:
            parser.error("--metadata requires --scenes and --total-seconds")
        generate_metadata(args.output_dir / "story.json", args.scenes,
                          args.output_dir / "youtube-metadata.json", client,
                          settings["models"]["refinement"], args.total_seconds)
    else:
        generate_story(args.premise, identifier, args.target_minutes, args.output_dir,
                       client, settings["models"]["refinement"])


if __name__ == "__main__":
    main()
