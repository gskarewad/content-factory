"""Shared portability helpers for pipeline scripts."""

import os
import json
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_settings() -> dict:
    return json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8"))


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
