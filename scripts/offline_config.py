"""Configuration and cache signatures for the local-generation pipeline."""

import copy
import hashlib
import json
import re
from pathlib import Path


DEFAULTS = {
    "python": {"tts": "venv-tts/bin/python"},
    "tts": {
        "engine": "indic_parler",
        "model": "ai4bharat/indic-parler-tts",
        "revision": "660bc53c64ae83150613264111708a0465211237",
        "gender": "auto",
        "speakers": {"female": "Sunita", "male": "Sanjay"},
        "description": "A clear, expressive Marathi narration in a natural speaking voice.",
        "dtype": "bfloat16",
        "seed": 1234,
        "sample_rate": 44100,
        "max_chars_per_utterance": 220,
        "sentence_pause_ms": 280,
        "paragraph_pause_ms": 650,
        "speech_speed": None,
        "target_rms_dbfs": -20,
        "max_retries": 3,
        "qa": {"min_cps": 5, "max_cps": 30},
        "reference_audio": None,
        "reference_text": None,
    },
    "images": {
        "model": "black-forest-labs/FLUX.1-schnell",
        "revision": "169573f54945f633efbe126a40a5676b4228363c",
        "steps": 4,
        "guidance_scale": 0.0,
        "max_sequence_length": 256,
        "dtype": "bfloat16",
        "quantization": "nf4",
        "cpu_offload": False,
        "orientation_strategy": "separate",
        "sizes": {"landscape": [1344, 768], "portrait": [768, 1344]},
        "seed": 12345,
        "style_prompt": "cinematic realistic photography, natural light, rich detail, consistent color grade",
    },
    "scenes": {
        "seconds_per_image": 25,
        "min_seconds": 15,
        "max_seconds": 35,
        "prefer_paragraph_breaks": True,
        "front_load": {"first_seconds": 60, "seconds_per_image": 10},
        "prompt_batch": 6,
        "bible_chunk_chars": 12000,
    },
    "render": {
        "fps": 30,
        "transition": "xfade",
        "transition_seconds": 0.8,
        "zoom": {"rate_per_sec": 0.004, "max": 1.2, "pan_zoom": 1.12, "easing": "smooth"},
        "upscale_factor": 3,
        "encoder": "libx264",
        "preset": "veryfast",
        "crf": 20,
        "workers": 4,
        "merge_batch": 8,
        "landscape_size": [854, 480],
        "portrait_size": [480, 854],
    },
    "gpu": {"profile": "standard", "min_free_vram_gb": 20},
}

GPU_PROFILES = {
    "standard": {},
    "t4": {
        "tts": {"dtype": "float16"},
        "images": {
            "dtype": "float16",
            "quantization": "nf4",
            "cpu_offload": True,
            "sizes": {"landscape": [1024, 576], "portrait": [576, 1024]},
        },
        "gpu": {"min_free_vram_gb": 12},
    },
}


def _merge(default, override, prefix="offline"):
    if not isinstance(override, dict):
        raise ValueError(f"{prefix} must be an object")
    result = copy.deepcopy(default)
    for key, value in override.items():
        if key not in default:
            raise ValueError(f"Unknown configuration key: {prefix}.{key}")
        if prefix == "offline" and key == "python":
            if not isinstance(value, dict) or any(not isinstance(path, str) for path in value.values()):
                raise ValueError("offline.python must map stage names to interpreter paths")
            result[key].update(value)
        elif isinstance(default[key], dict) and default[key]:
            result[key] = _merge(default[key], value, f"{prefix}.{key}")
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_offline(settings: dict) -> dict:
    offline = settings.get("offline", {})
    if not isinstance(offline, dict):
        raise ValueError("offline must be an object")
    gpu = offline.get("gpu", {})
    if not isinstance(gpu, dict):
        raise ValueError("offline.gpu must be an object")
    profile = gpu.get("profile", "standard")
    if not isinstance(profile, str) or profile not in GPU_PROFILES:
        raise ValueError("offline.gpu.profile must be standard or t4")
    defaults = _merge(DEFAULTS, GPU_PROFILES[profile])
    cfg = _merge(defaults, offline)
    tts, scenes, render = cfg["tts"], cfg["scenes"], cfg["render"]
    speed = tts["speech_speed"]
    if speed is None:
        speed = settings.get("output", {}).get("speech_speed", 1.0)
    if not isinstance(speed, (int, float)) or not 0.5 <= speed <= 2:
        raise ValueError("offline.tts.speech_speed must be between 0.5 and 2.0")
    if not (0 < scenes["min_seconds"] <= scenes["seconds_per_image"] <= scenes["max_seconds"]):
        raise ValueError("offline.scenes requires 0 < min_seconds <= seconds_per_image <= max_seconds")
    if scenes["front_load"]["first_seconds"] < 0 or scenes["front_load"]["seconds_per_image"] <= 0:
        raise ValueError("offline.scenes.front_load durations must be positive")
    if tts["gender"] not in ("auto", "female", "male"):
        raise ValueError("offline.tts.gender must be auto, female or male")
    if tts["max_chars_per_utterance"] < 1 or tts["max_retries"] < 0:
        raise ValueError("offline.tts utterance length must be positive and retries nonnegative")
    if tts["sentence_pause_ms"] < 0 or tts["paragraph_pause_ms"] < 0:
        raise ValueError("offline.tts pause durations must be nonnegative")
    if not 0 < tts["qa"]["min_cps"] < tts["qa"]["max_cps"]:
        raise ValueError("offline.tts.qa requires 0 < min_cps < max_cps")
    if render["fps"] <= 0 or render["transition_seconds"] < 0 or render["workers"] < 1:
        raise ValueError("offline.render fps/workers must be positive and transition nonnegative")
    if render["transition"] not in ("xfade", "cut"):
        raise ValueError("offline.render.transition must be xfade or cut")
    if render["merge_batch"] < 2:
        raise ValueError("offline.render.merge_batch must be at least 2")
    if cfg["gpu"]["min_free_vram_gb"] < 0:
        raise ValueError("offline.gpu.min_free_vram_gb must be nonnegative")
    return cfg


def stage_signature(stage: str, config: dict, inputs: list[Path], extra: dict | None = None) -> str:
    files = []
    for path in inputs:
        path = Path(path)
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        files.append({"path": str(path.resolve()), "sha256": digest.hexdigest()})
    payload = {"stage": stage, "config": config, "inputs": files, "extra": extra}
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def work_id(video_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", video_id):
        raise ValueError("video_id must contain only letters, digits, underscores or hyphens")
    return f"{video_id}-offline"
