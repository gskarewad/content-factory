#!/usr/bin/env python3
"""Optional, signature-resumed LTX image-to-video clips for hero scenes."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from common import load_settings, resolve_binary
from gpu import release
from story_bible import save_json

ROOT = Path(__file__).resolve().parents[1]
MODEL = "Lightricks/LTX-Video"
LICENSE_WARNING = (
    "LTX-Video is subject to its model-license terms, including restricted/high-threshold commercial use. "
    "Review the current license for the intended use; this manifest does not certify unrestricted commercial use."
)


def hero_signature(scene, image, cfg):
    digest = hashlib.sha256()
    with image.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return {
        "model": MODEL, "dtype": "float16", "image_sha256": digest.hexdigest(),
        "image": str(image), "prompt": scene["prompt"], "seed": cfg["seed"] + scene["index"],
        "width": cfg["width"], "height": cfg["height"], "frames": cfg["frames"],
        "fps": cfg["fps"], "steps": cfg["steps"], "cpu_offload": True, "version": 1,
    }


def clip_matches(path, sidecar, signature):
    if not path.is_file() or not path.stat().st_size or not sidecar.is_file():
        return False
    try:
        return json.loads(sidecar.read_text(encoding="utf-8")) == signature
    except (OSError, ValueError):
        return False


def gpu_preflight(min_free_gb=8):
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError("Hero I2V needs a CUDA GPU")
    free, _ = torch.cuda.mem_get_info()
    if free / 1024 ** 3 < min_free_gb:
        raise RuntimeError(f"Hero I2V needs at least {min_free_gb} GiB free VRAM")


def _generator_factory(cfg):
    import torch
    from diffusers import LTXImageToVideoPipeline

    model_dir = ROOT / "models" / "video"
    model_dir.mkdir(parents=True, exist_ok=True)
    pipe = LTXImageToVideoPipeline.from_pretrained(
        MODEL, torch_dtype=torch.float16, cache_dir=str(model_dir))
    pipe.enable_model_cpu_offload()
    pipe.vae.enable_tiling()
    return pipe


def generate_one(pipe, image_path, signature, output):
    import torch
    from PIL import Image
    image = Image.open(image_path).convert("RGB").resize(
        (signature["width"], signature["height"]))
    result = pipe(
        image=image, prompt=signature["prompt"], width=signature["width"],
        height=signature["height"], num_frames=signature["frames"], frame_rate=signature["fps"],
        num_inference_steps=signature["steps"],
        generator=torch.Generator("cpu").manual_seed(signature["seed"]),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".tmp.mp4")
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        frames = Path(directory)
        for index, frame in enumerate(result.frames[0]):
            frame.save(frames / f"frame-{index:05d}.png")
        subprocess.run(
            [str(resolve_binary("ffmpeg", ROOT)), "-hide_banner", "-loglevel", "error", "-y",
             "-framerate", str(signature["fps"]), "-i", str(frames / "frame-%05d.png"),
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(temporary)],
            check=True,
        )
    temporary.replace(output)


def generate_heroes(scenes, image_dir, output_dir, cfg, maximum=4, factory=None):
    if maximum < 0 or maximum > 8:
        raise ValueError("Hero clip maximum must be between 0 and 8")
    expected_cfg = {"width": 512, "height": 320, "fps": 8, "steps": 8}
    if any(cfg.get(key) != value for key, value in expected_cfg.items()):
        raise ValueError("LTX hero clips must use 512x320, 8fps, and 8 steps")
    if not 1 <= cfg.get("frames", 0) <= 49:
        raise ValueError("LTX hero clips must use between 1 and 49 frames")
    selected = [scene for scene in scenes if scene.get("hero") is True][:maximum]
    output_dir.mkdir(parents=True, exist_ok=True)
    selected_names = {f"scene-{scene['index'] + 1:04d}" for scene in selected}
    for path in list(output_dir.glob("scene-*.mp4")) + list(output_dir.glob("scene-*.json")):
        if path.stem not in selected_names:
            path.unlink()
    expected = []
    for scene in selected:
        image = image_dir / f"scene-{scene['index'] + 1:04d}.png"
        if not image.is_file():
            raise FileNotFoundError(f"Missing hero source image: {image}")
        path = output_dir / f"scene-{scene['index'] + 1:04d}.mp4"
        sidecar = path.with_suffix(".json")
        signature = hero_signature(scene, image, cfg)
        expected.append((scene, image, path, sidecar, signature))
    pipe = None
    try:
        for _, image, path, sidecar, signature in expected:
            if clip_matches(path, sidecar, signature):
                continue
            if pipe is None:
                gpu_preflight(8)
                pipe = (factory or _generator_factory)(cfg)
            generate_one(pipe, image, signature, path)
            save_json(sidecar, signature)
    finally:
        if pipe is not None and hasattr(pipe, "maybe_free_model_hooks"):
            pipe.maybe_free_model_hooks()
            del pipe
            release()
    manifest = {
        "model": MODEL, "license_warning": LICENSE_WARNING, "maximum": maximum,
        "clips": [{"scene_index": scene["index"], "file": str(path), "signature": signature}
                  for scene, _, path, _, signature in expected],
    }
    save_json(output_dir / "manifest.json", manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenes", type=Path, required=True)
    parser.add_argument("--image-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--maximum", type=int, default=4)
    args = parser.parse_args()
    cfg = {
        "seed": 12345, "width": 512, "height": 320, "frames": 17, "fps": 8,
        "steps": 8,
    }
    scenes = json.loads(args.scenes.read_text(encoding="utf-8"))["scenes"]
    generate_heroes(scenes, args.image_dir, args.output_dir, cfg, args.maximum)


if __name__ == "__main__":
    main()
