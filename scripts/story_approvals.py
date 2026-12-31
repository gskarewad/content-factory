"""Explicit, edit-aware approval markers for story artifacts."""

import hashlib
import json
from pathlib import Path

from story_bible import save_json


def artifact_signature(paths):
    digest = hashlib.sha256()
    for path in map(Path, paths):
        if not path.is_file():
            raise FileNotFoundError(f"Cannot approve missing artifact: {path}")
        digest.update(str(path).encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def approve(kind, paths, output_path, note=""):
    signature = artifact_signature(paths)
    marker = {"kind": kind, "approved": True, "signature": signature, "note": note,
              "artifacts": [str(Path(path)) for path in paths]}
    save_json(output_path, marker)
    return marker


def is_approved(kind, paths, marker_path):
    if not marker_path.is_file():
        return False
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return False
    return (marker.get("kind") == kind and marker.get("approved") is True
            and marker.get("signature") == artifact_signature(paths))
