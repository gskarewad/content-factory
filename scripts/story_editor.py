#!/usr/bin/env python3
"""Evaluate a generated story before script approval without rewriting it."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from story_bible import request_json, save_json

ROOT = Path(__file__).resolve().parents[1]
PROMPT_VERSION = 1


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or empty {field}")
    return value.strip()


def _strings(value, field):
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{field} must be a non-empty string array")
    return [item.strip() for item in value]


def validate_review(review):
    overall = _text(review.get("overall"), "overall")
    if overall not in {"pass", "needs_revision"}:
        raise ValueError("overall must be 'pass' or 'needs_revision'")
    _strings(review.get("strengths"), "strengths")
    issues = review.get("issues")
    if not isinstance(issues, list):
        raise ValueError("issues must be an array")
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("Each issue must be an object")
        if issue.get("severity") not in {"critical", "major", "minor"}:
            raise ValueError("Issue severity is invalid")
        for key in ("category", "finding", "recommendation"):
            _text(issue.get(key), f"issue.{key}")
    _strings(review.get("revision_plan"), "revision_plan")
    continuity = review.get("continuity")
    if not isinstance(continuity, dict):
        raise ValueError("continuity must be an object")
    for key in ("character_arcs", "open_threads", "risks"):
        _strings(continuity.get(key), f"continuity.{key}")
    language = review.get("marathi_language")
    if not isinstance(language, dict) or language.get("status") not in {"pass", "needs_review"}:
        raise ValueError("marathi_language.status is invalid")
    _strings(language.get("notes"), "marathi_language.notes")
    return review


def review_story(story_path, output_path, client, model, target_minutes):
    story_path = Path(story_path)
    output_path = Path(output_path)
    story = json.loads(story_path.read_text(encoding="utf-8"))
    signature = hashlib.sha256(
        story_path.read_bytes()
        + f"\n{PROMPT_VERSION}\n{model}\n{target_minutes}".encode("utf-8")
    ).hexdigest()
    if output_path.is_file():
        cached = json.loads(output_path.read_text(encoding="utf-8"))
        if cached.get("signature") == signature:
            return validate_review(cached)

    instruction = (
        "You are the senior story editor and Marathi language proofreader for a long-form character video. "
        "Evaluate the supplied story; do not rewrite it and do not invent facts. Check protagonist motivation, "
        "causal escalation, scene/chapter purpose, setup and payoff, character arc continuity, unresolved threads, "
        "visual filmability, pacing for the requested duration, and Marathi narration quality. Marathi should be "
        "natural spoken Devanagari, preserve the author's intended meaning and dialect, and avoid unnecessary "
        "Hindi substitution or over-formalization. Return only JSON with this shape: "
        '{"overall":"pass|needs_revision","strengths":["..."],'
        '"issues":[{"severity":"critical|major|minor","category":"structure|continuity|character|visual|pacing|marathi",'
        '"finding":"...","recommendation":"..."}],'
        '"revision_plan":["..."],'
        '"continuity":{"character_arcs":["..."],"open_threads":["..."],"risks":["..."]},'
        '"marathi_language":{"status":"pass|needs_review","notes":["..."]}}. '
        "Use needs_revision for any critical or major issue. Keep findings specific enough for a later targeted "
        f"revision. Requested duration: {target_minutes} minutes.\n"
        + json.dumps(story, ensure_ascii=False)
    )
    review = validate_review(request_json(client, model, instruction))
    review.update({
        "prompt_version": PROMPT_VERSION,
        "model": model,
        "target_minutes": target_minutes,
        "story_signature": hashlib.sha256(story_path.read_bytes()).hexdigest(),
        "signature": signature,
    })
    save_json(output_path, review)
    return review


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--story", type=Path, required=True)
    parser.add_argument("--target-minutes", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 30 <= args.target_minutes <= 60:
        parser.error("--target-minutes must be between 30 and 60")
    from dotenv import load_dotenv
    from google import genai
    from common import load_settings

    load_dotenv(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for story editing")
    settings = load_settings()
    review_story(args.story, args.output, genai.Client(api_key=key),
                 settings["models"]["refinement"], args.target_minutes)


if __name__ == "__main__":
    main()
