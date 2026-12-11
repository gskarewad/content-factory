"""Shared portability helpers for pipeline scripts."""

import os
import shutil
from pathlib import Path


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
