"""Local text-to-image backend (FLUX via diffusers). Imported lazily by generate_story_images.py."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "models" / "image"

# FLUX needs dimensions divisible by 16; these are ~1MP and map to 16:9 / 9:16.
SIZES = {
    "landscape": (1344, 768),
    "portrait": (768, 1344),
}


class LocalImageGenerator:
    def __init__(self, cfg: dict):
        import torch
        from diffusers import FluxPipeline

        if not torch.cuda.is_available():
            raise RuntimeError(
                "Local image generation needs a CUDA GPU, but none is available. "
                "Run on the GPU VM or set images.backend to 'gemini' in config/settings.json."
            )

        self.torch = torch
        self.model_id = cfg.get("model", "black-forest-labs/FLUX.1-schnell")
        self.steps = int(cfg.get("steps", 4))
        self.guidance = float(cfg.get("guidance_scale", 0.0))
        self.max_seq = int(cfg.get("max_sequence_length", 256))
        self.seed = cfg.get("seed")

        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        pipe = FluxPipeline.from_pretrained(
            self.model_id, torch_dtype=torch.bfloat16, cache_dir=str(MODEL_DIR)
        )
        # FLUX (12B) in bf16 is ~24GB; offloading lets it fit 24GB cards such as the L4.
        if cfg.get("cpu_offload", True):
            pipe.enable_model_cpu_offload()
        else:
            pipe.to("cuda")
        pipe.vae.enable_tiling()
        self.pipe = pipe

    def generate(self, prompt: str, orientation: str, out_path: Path, seed_offset: int = 0) -> None:
        width, height = SIZES[orientation]
        generator = None
        if self.seed is not None:
            generator = self.torch.Generator("cpu").manual_seed(int(self.seed) + seed_offset)

        image = self.pipe(
            prompt,
            width=width,
            height=height,
            num_inference_steps=self.steps,
            guidance_scale=self.guidance,
            max_sequence_length=self.max_seq,
            generator=generator,
        ).images[0]

        tmp = out_path.with_suffix(".tmp.png")
        image.save(tmp)
        tmp.replace(out_path)
