"""Generate an independent 1280x720 story thumbnail."""

import argparse
import json
from pathlib import Path

from common import load_settings
from gpu import stage_main_guard
from offline_config import load_offline
from story_bible import save_json


def thumbnail_signature(metadata, cfg):
    return {
        "prompt": metadata["thumbnail_prompt"] + " Cinematic landscape 16:9 thumbnail composition. "
                  "Strong focal point, no text, captions, logos, or watermarks.",
        "seed": cfg["seed"] + 424242, "size": [1280, 720], "model": cfg["model"],
    }


def generate_thumbnail(metadata_path, output_path, cfg, generator_factory):
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    signature = thumbnail_signature(metadata, cfg)
    sidecar = output_path.with_suffix(".json")
    if output_path.is_file() and output_path.stat().st_size and sidecar.is_file():
        try:
            if json.loads(sidecar.read_text(encoding="utf-8")) == signature:
                return output_path
        except ValueError:
            pass
    output_path.parent.mkdir(parents=True, exist_ok=True)
    generator = generator_factory(cfg)
    try:
        generator.generate_to(signature["prompt"], signature["size"], signature["seed"], output_path)
    finally:
        generator.close()
    save_json(sidecar, signature)
    return output_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from local_image import LocalImageGenerator
    offline = load_offline(load_settings())
    with stage_main_guard(offline["gpu"]["min_free_vram_gb"]):
        generate_thumbnail(args.metadata, args.output, offline["images"], LocalImageGenerator)


if __name__ == "__main__":
    main()
