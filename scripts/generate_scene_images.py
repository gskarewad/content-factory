#!/usr/bin/env python3
"""Generate and resume local images for a scene manifest."""

import argparse
import json
import shutil
from pathlib import Path

from common import load_settings
from gpu import stage_main_guard
from offline_config import load_offline, work_id


ROOT = Path(__file__).resolve().parents[1]
COMPOSITION = {
    "landscape": "Wide cinematic composition.",
    "portrait": "Vertical composition, subject centered.",
}


def image_signature(scene, orientation, images_cfg):
    if not isinstance(scene.get("prompt"), str) or not scene["prompt"].strip():
        raise ValueError(f"Scene {scene['index']} has no image prompt")
    prompt = f"{scene['prompt']}\n\n{COMPOSITION[orientation]} No text, captions, logos or watermarks."
    return {
                "prompt": prompt,
                "seed": images_cfg["seed"] + scene["index"],
                "size": images_cfg["sizes"][orientation],
                "model": images_cfg["model"],
                "revision": images_cfg.get("revision"),
                "steps": images_cfg["steps"],
                "guidance_scale": images_cfg["guidance_scale"],
                "max_sequence_length": images_cfg["max_sequence_length"],
                "quantization": images_cfg["quantization"],
                "dtype": images_cfg["dtype"],
    }


def image_matches(path, signature):
    sidecar = path.with_suffix(".json")
    if path.is_file() and path.stat().st_size and sidecar.is_file():
        try:
            return json.loads(sidecar.read_text(encoding="utf-8")) == signature
        except (ValueError, OSError):
            return False
    return False


def generate_scenes(video_id, scenes, orientations, config, output_dir, generator_factory):
    images_cfg = config["images"]
    expected = []
    for scene in scenes:
        for orientation in orientations:
            path = output_dir / "scenes" / orientation / f"scene-{scene['index'] + 1:04d}.png"
            signature = image_signature(scene, orientation, images_cfg)
            sidecar = path.with_suffix(".json")
            expected.append((orientation, path, sidecar, signature, image_matches(path, signature)))
    generator = None
    try:
        for orientation, path, sidecar, signature, valid in expected:
            if valid:
                print(f"Skipping existing scene image: {path}", flush=True)
                continue
            if generator is None:
                generator = generator_factory(images_cfg)
            path.parent.mkdir(parents=True, exist_ok=True)
            generator.generate_to(signature["prompt"], signature["size"], signature["seed"], path)
            if not path.is_file() or not path.stat().st_size:
                raise RuntimeError(f"Image generation did not produce {path}")
            temporary = sidecar.with_suffix(".tmp")
            temporary.write_text(json.dumps(signature, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(sidecar)
    finally:
        if generator is not None:
            generator.close()
    for orientation in orientations:
        source = output_dir / "scenes" / orientation / f"scene-{scenes[0]['index'] + 1:04d}.png"
        destination = output_dir / f"{orientation}.png"
        temporary = output_dir / f"{orientation}.tmp.png"
        shutil.copyfile(source, temporary)
        temporary.replace(destination)
    metadata = {"video_id": video_id, "image_backend": "local", "image_model": images_cfg["model"],
                "images": {orientation: str(output_dir / f"{orientation}.png") for orientation in orientations}}
    temporary = output_dir / "image-generation.tmp"
    temporary.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    temporary.replace(output_dir / "image-generation.json")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--orientation", choices=["landscape", "portrait", "both"], default="both")
    args = parser.parse_args()
    if not args.video_id.endswith("-offline") or work_id(args.video_id[:-8]) != args.video_id:
        parser.error("--video-id must be a valid <video-id>-offline identifier")
    output_dir = ROOT / "data" / "images" / args.video_id
    manifest = json.loads((output_dir / "scenes.json").read_text(encoding="utf-8"))
    scenes = manifest["scenes"]
    if not scenes:
        raise ValueError("The scene manifest is empty")
    config = load_offline(load_settings())
    orientations = list(COMPOSITION) if args.orientation == "both" else [args.orientation]
    from local_image import LocalImageGenerator
    with stage_main_guard(config["gpu"]["min_free_vram_gb"]):
        generate_scenes(args.video_id, scenes, orientations, config, output_dir, LocalImageGenerator)


if __name__ == "__main__":
    main()
