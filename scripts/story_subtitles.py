#!/usr/bin/env python3
"""Translate indexed TTS utterances and render an exactly timed Hindi SRT."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from common import load_settings
from story_bible import request_json, save_json

ROOT = Path(__file__).resolve().parents[1]


def srt_time(seconds):
    if not isinstance(seconds, (int, float)) or seconds < 0:
        raise ValueError("Subtitle timestamps must be nonnegative")
    millis = round(seconds * 1000)
    hours, millis = divmod(millis, 3600000)
    minutes, millis = divmod(millis, 60000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_srt(items, output_path):
    blocks = []
    for number, item in enumerate(items, 1):
        start, end, text = item["start"], item["end"], item["text"].strip()
        if end <= start or not text:
            raise ValueError(f"Invalid subtitle item {number}")
        safe_text = " ".join(text.replace("\r", " ").split())
        if "-->" in safe_text:
            raise ValueError("Subtitle text cannot contain a timing arrow")
        blocks.append(f"{number}\n{srt_time(start)} --> {srt_time(end)}\n{safe_text}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def translate_timeline(timeline_path, output_path, client, model, batch_size=30):
    timeline = json.loads(timeline_path.read_text(encoding="utf-8"))
    utterances = timeline.get("utterances")
    if not isinstance(utterances, list) or not utterances:
        raise ValueError("TTS timeline has no utterances")
    signature = hashlib.sha256(timeline_path.read_bytes() + b"\n" + model.encode("utf-8")).hexdigest()
    progress_path = output_path.with_suffix(".progress.json")
    if progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if progress.get("signature") != signature:
            raise RuntimeError("Subtitle progress does not match the current TTS timeline or model")
    else:
        progress = {"signature": signature, "timeline_total_seconds": timeline.get("total_seconds"),
                    "batches": {}}
        save_json(progress_path, progress)
    for batch_start in range(0, len(utterances), batch_size):
        key = str(batch_start)
        batch = utterances[batch_start:batch_start + batch_size]
        if key not in progress["batches"]:
            response = request_json(client, model, (
                "Translate each Marathi utterance into natural Hindi. Return JSON {items:[{index, text}]}. "
                "Preserve every index, meaning, names, and sentence order; return exactly one item per input. "
                + json.dumps([{"index": item["index"], "text": item["text"]} for item in batch],
                             ensure_ascii=False)
            ))
            items = response.get("items")
            expected = {item["index"] for item in batch}
            if not isinstance(items, list) or len(items) != len(batch):
                raise RuntimeError("Hindi subtitle batch returned an invalid item count")
            by_index = {item.get("index"): item.get("text") for item in items
                        if isinstance(item, dict)}
            if set(by_index) != expected or any(not isinstance(value, str) or not value.strip()
                                                for value in by_index.values()):
                raise RuntimeError("Hindi subtitle batch did not preserve indices")
            for value in by_index.values():
                letters = [character for character in value if character.isalpha()]
                ratio = sum("\u0900" <= character <= "\u097f" for character in letters) / max(1, len(letters))
                if ratio < 0.50:
                    raise RuntimeError("Hindi subtitle translation is not predominantly Devanagari")
            progress["batches"][key] = [{"index": item["index"], "text": by_index[item["index"]]}
                                        for item in batch]
            save_json(progress_path, progress)
    translations = {}
    for batch in progress["batches"].values():
        translations.update({item["index"]: item["text"] for item in batch})
    subtitles = [{"index": item["index"], "start": float(item["start"]), "end": float(item["end"]),
                  "text": translations[item["index"]]} for item in utterances]
    if len(subtitles) != len(utterances):
        raise RuntimeError("Hindi subtitles did not cover the TTS timeline")
    write_srt(subtitles, output_path)
    return subtitles


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from dotenv import load_dotenv
    from google import genai
    load_dotenv(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is required for Hindi subtitles")
    settings = load_settings()
    translate_timeline(args.timeline, args.output, genai.Client(api_key=key),
                       settings["models"]["refinement"])


if __name__ == "__main__":
    main()
