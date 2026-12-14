"""Shared portability helpers for pipeline scripts."""

import os
import json
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def resolve_model_settings(settings: dict) -> dict:
    models = settings.get("models")
    override = os.environ.get("PIPELINE_MODELS_JSON")
    if override is not None:
        models = json.loads(override)
        validate_model_set(models)
    elif isinstance(models, dict) and "0" in models:
        models = models["0"]
    if models is not None:
        settings = {**settings, "models": models}
    return settings


def validate_model_set(models):
    keys = ("translation", "refinement", "tts", "tts_lite")
    if not isinstance(models, dict) or any(
        not isinstance(models.get(key), str) or not models[key].strip() for key in keys
    ):
        raise ValueError(f"Model set must contain non-empty strings for {', '.join(keys)}")


def load_settings() -> dict:
    return resolve_model_settings(json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8")))


def ffprobe_duration(path: Path) -> float:
    result = subprocess.run(
        [str(resolve_binary("ffprobe", ROOT)), "-v", "error", "-show_entries",
         "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return float(json.loads(result.stdout)["format"]["duration"])


def resolve_binary(name: str, root: Path) -> Path:
    """Return path to a tool in root/bin or system PATH, failing clearly if absent."""
    local = root / "bin" / name
    if local.is_file() and os.access(local, os.X_OK):
        return local

    system_path = shutil.which(name)
    if system_path:
        return Path(system_path)

    raise SystemExit(
        f"Required tool '{name}' not found in {root / 'bin'} or system PATH. "
        "Install FFmpeg (e.g. 'sudo apt-get install -y ffmpeg' or 'brew install ffmpeg')."
    )
