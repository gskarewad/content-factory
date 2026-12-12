#!/usr/bin/env python3
"""Benchmark local image settings on the target GPU."""

import argparse
import resource
import time
from pathlib import Path

from common import load_settings
from gpu import peak_vram_gb, stage_main_guard
from offline_config import load_offline


ROOT = Path(__file__).resolve().parents[1]
PROMPTS = (
    "A village at dawn, cinematic natural light, no text.",
    "A woman in a red shawl walking through a market, cinematic, no text.",
    "A quiet old house in rain, realistic photography, no text.",
    "A man holding a brass lantern near a river, cinematic, no text.",
    "A family sitting together in a courtyard, cinematic, no text.",
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--quantization", choices=["nf4", "int8", "none"], default="nf4")
    parser.add_argument("--offload", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    settings = load_offline(load_settings())
    cfg = settings["images"]
    cfg.update(quantization=args.quantization, cpu_offload=args.offload)
    print(f"Quantization: {args.quantization}; CPU offload: {args.offload}; images: {len(PROMPTS) * 2}")
    if args.dry_run:
        return
    from local_image import LocalImageGenerator
    folder = ROOT / "output" / "image-test" / f"{args.quantization}-offload-{args.offload}"
    folder.mkdir(parents=True, exist_ok=True)
    with stage_main_guard(settings["gpu"]["min_free_vram_gb"]):
        generator = LocalImageGenerator(cfg)
        try:
            for index, prompt in enumerate(PROMPTS, 1):
                for orientation in ("landscape", "portrait"):
                    started = time.monotonic()
                    generator.generate_to(prompt, cfg["sizes"][orientation], cfg["seed"] + index,
                                          folder / f"{index:02d}-{orientation}.png")
                    print(f"{index:02d} {orientation}: {time.monotonic() - started:.2f}s", flush=True)
            peak = peak_vram_gb()
            print(f"Peak VRAM: {f'{peak:.2f} GiB' if peak is not None else 'unavailable'}; "
                  f"peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MiB")
        finally:
            generator.close()


if __name__ == "__main__":
    main()
