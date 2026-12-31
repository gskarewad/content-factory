#!/usr/bin/env python3
"""Generate reviewable local character references without changing story_bible."""

import argparse
import hashlib
import json
import re
from pathlib import Path

from common import load_settings
from gpu import stage_main_guard
from offline_config import load_offline
from story_bible import save_json

ROOT = Path(__file__).resolve().parents[1]


def reference_signature(bible, character, cfg, index):
    return {
        "character_id": character["id"],
        "prompt": f"{cfg['style_prompt']} Character reference, full body and close portrait, "
                  f"plain neutral background. {character['visual']} No text or watermark.",
        "seed": cfg["seed"] + 10000 + index,
        "size": [768, 768],
        "model": cfg["model"],
        "bible_signature": bible.get("signature"),
    }


def generate_references(bible_path, output_dir, cfg, generator_factory):
    bible = json.loads(bible_path.read_text(encoding="utf-8"))
    if not isinstance(bible.get("characters"), list) or not bible["characters"]:
        raise RuntimeError("Story bible must contain at least one character reference")
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {"video_id": bible.get("video_id"), "bible_signature": bible.get("signature"),
                "license_notes": "Review reference likenesses and model terms before publication.",
                "references": []}
    generator = None
    try:
        for index, character in enumerate(bible.get("characters", [])):
            if not re.fullmatch(r"[A-Za-z0-9_-]+", character.get("id", "")):
                raise RuntimeError("Character IDs must contain only letters, digits, underscores or hyphens")
            signature = reference_signature(bible, character, cfg, index)
            path = output_dir / f"{character['id']}.png"
            sidecar = path.with_suffix(".json")
            valid = False
            if path.is_file() and path.stat().st_size and sidecar.is_file():
                try:
                    valid = json.loads(sidecar.read_text(encoding="utf-8")) == signature
                except ValueError:
                    pass
            if not valid:
                generator = generator or generator_factory(cfg)
                generator.generate_to(signature["prompt"], signature["size"], signature["seed"], path)
                save_json(sidecar, signature)
            manifest["references"].append({
                "id": character["id"], "name": character["name"], "image": str(path),
                "signature": signature,
            })
    finally:
        if generator is not None:
            generator.close()
    save_json(output_dir / "references.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bible", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    from local_image import LocalImageGenerator
    config = load_offline(load_settings())
    with stage_main_guard(config["gpu"]["min_free_vram_gb"]):
        generate_references(args.bible, args.output_dir, config["images"], LocalImageGenerator)


if __name__ == "__main__":
    main()
