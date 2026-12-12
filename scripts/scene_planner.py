"""Build a deterministic visual timeline from timestamped narration."""

import json
import warnings
from pathlib import Path


def plan_scenes(utterances: list[dict], total_seconds: float, scenes_cfg: dict) -> list[dict]:
    if not utterances or total_seconds <= 0:
        raise ValueError("A nonempty narration timeline is required")
    previous_end = 0.0
    for utterance in utterances:
        start, end = utterance["start"], utterance["end"]
        if start < previous_end or end <= start or end > total_seconds:
            raise ValueError("Utterance times must be ordered and within the narration")
        previous_end = end
    if utterances[0]["start"] != 0:
        raise ValueError("The first utterance must start at zero")

    scenes = []
    first = 0
    start = 0.0
    count = len(utterances)
    while first < count:
        front = scenes_cfg["front_load"]
        is_front = start < front["first_seconds"]
        target = front["seconds_per_image"] if is_front else scenes_cfg["seconds_per_image"]
        minimum = min(scenes_cfg["min_seconds"], target) if is_front else scenes_cfg["min_seconds"]
        maximum = scenes_cfg["max_seconds"]
        candidates = []
        for last in range(first, count):
            end = utterances[last + 1]["start"] if last + 1 < count else total_seconds
            duration = end - start
            if minimum <= duration <= maximum:
                paragraph_end = last + 1 == count or utterances[last]["paragraph"] != utterances[last + 1]["paragraph"]
                bonus = 0.2 * target if paragraph_end and scenes_cfg["prefer_paragraph_breaks"] else 0
                candidates.append((abs(duration - target) - bonus, last, end))
            if duration > maximum:
                break
        if candidates:
            _, last, end = min(candidates)
        else:
            last = first
            while last + 1 < count and utterances[last + 1]["start"] - start < minimum:
                last += 1
            end = utterances[last + 1]["start"] if last + 1 < count else total_seconds
            if end - start > maximum:
                warnings.warn("A scene exceeds max_seconds because an utterance cannot be split", stacklevel=2)
        if 0 < total_seconds - end < scenes_cfg["min_seconds"]:
            last, end = count - 1, total_seconds
        scenes.append({
            "index": len(scenes),
            "start": start,
            "end": end,
            "utterances": [first, last],
            "text": " ".join(item["text"] for item in utterances[first:last + 1]),
            "prompt": None,
            "characters": [],
            "shot": None,
            "summary": None,
        })
        first, start = last + 1, end
    return scenes


def write_scenes_json(path: Path, video_id: str, scenes: list[dict], total_seconds: float) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({
        "version": 1, "video_id": video_id, "total_seconds": total_seconds, "scenes": scenes,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def load_scenes_json(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))
