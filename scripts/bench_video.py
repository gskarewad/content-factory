#!/usr/bin/env python3
"""Run a small LTX I2V benchmark without being part of mandatory dependencies."""

import argparse
import json
import time
from pathlib import Path

from hero_video import _generator_factory, generate_one, gpu_preflight
from gpu import release

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    config = {"width": 512, "height": 320, "frames": 17, "fps": 8, "steps": 8,
              "seed": 12345, "model": "Lightricks/LTX-Video"}
    print(json.dumps(config, indent=2))
    if args.dry_run:
        return
    if not args.image or not args.image.is_file():
        parser.error("A real benchmark needs --image PATH")
    output = ROOT / "output" / "benchmark-ltx-new.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)
    gpu_preflight(8)
    started = time.monotonic()
    pipe = _generator_factory(config)
    try:
        loaded = time.monotonic()
        signature = {**config, "prompt": "cinematic subtle natural motion, steady camera"}
        generate_one(pipe, args.image, signature, output)
        finished = time.monotonic()
    finally:
        if hasattr(pipe, "maybe_free_model_hooks"):
            pipe.maybe_free_model_hooks()
        del pipe
        release()
    print(json.dumps({"output": str(output), "load_seconds": round(loaded - started, 3),
                      "generation_seconds": round(finished - loaded, 3)}, indent=2))


if __name__ == "__main__":
    main()
