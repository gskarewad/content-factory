"""Local text-to-image backend (FLUX via diffusers). Imported lazily by generate_story_images.py."""
import os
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
        self.sizes = cfg.get("sizes", SIZES)

        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        dtype = getattr(torch, cfg.get("dtype", "bfloat16"))
        options = {
            "torch_dtype": dtype,
            "cache_dir": str(MODEL_DIR),
        }
        if cfg.get("local_files_only", os.environ.get("HF_HUB_OFFLINE") == "1"):
            options["local_files_only"] = True
        if cfg.get("revision"):
            options["revision"] = cfg["revision"]
        quantization = cfg.get("quantization", "none")
        if quantization not in ("none", "nf4", "int8"):
            raise ValueError(f"Unknown image quantization: {quantization}")
        if quantization != "none":
            from diffusers import BitsAndBytesConfig, FluxTransformer2DModel
            from transformers import BitsAndBytesConfig as TextBitsAndBytesConfig
            from transformers import T5EncoderModel

            params = ({"load_in_4bit": True, "bnb_4bit_quant_type": "nf4", "bnb_4bit_compute_dtype": dtype}
                      if quantization == "nf4" else {"load_in_8bit": True})
            common = {key: value for key, value in options.items()
                      if key in ("torch_dtype", "cache_dir", "local_files_only", "revision")}
            options["transformer"] = FluxTransformer2DModel.from_pretrained(
                self.model_id, subfolder="transformer", quantization_config=BitsAndBytesConfig(**params), **common
            )
            options["text_encoder_2"] = T5EncoderModel.from_pretrained(
                self.model_id, subfolder="text_encoder_2",
                quantization_config=TextBitsAndBytesConfig(**params), **common
            )
        pipe = FluxPipeline.from_pretrained(self.model_id, **options)
        # FLUX (12B) in bf16 is ~24GB; offloading lets it fit 24GB cards such as the L4.
        if cfg.get("cpu_offload", True):
            pipe.enable_model_cpu_offload()
        else:
            pipe.to("cuda")
        pipe.vae.enable_tiling()
        self.pipe = pipe

    def generate(self, prompt: str, orientation: str, out_path: Path, seed_offset: int = 0) -> None:
        seed = int(self.seed) + seed_offset if self.seed is not None else None
        self.generate_to(prompt, self.sizes[orientation], seed, out_path)

    def generate_to(self, prompt: str, size: tuple[int, int], seed: int | None, out_path: Path) -> None:
        width, height = size
        generator = self.torch.Generator("cpu").manual_seed(seed) if seed is not None else None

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

    def close(self) -> None:
        from gpu import release
        self.pipe.maybe_free_model_hooks()
        del self.pipe
        release()
