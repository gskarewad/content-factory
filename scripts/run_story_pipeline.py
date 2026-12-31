#!/usr/bin/env python3
"""Resumeable, story-first pipeline with explicit review gates."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from common import load_settings
from offline_config import load_offline, stage_signature, work_id
from run_pipeline import now
from story_approvals import approve, is_approved
from story_bible import save_json
from story_script import story_id, validate_story

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
ORDER = [
    "script", "editorial_review", "story_bible", "references", "tts", "subtitles", "scene_prompts",
    "images", "metadata", "hero_clips", "render", "verification", "trailer_tts",
    "trailer_plan", "trailer_render", "trailer_verification", "thumbnail",
]


class ApprovalRequired(RuntimeError):
    pass


def resolve_premise(value, file_path=None):
    if file_path is not None:
        premise = Path(file_path).read_text(encoding="utf-8").strip()
    else:
        try:
            candidate = Path(value)
            premise = candidate.read_text(encoding="utf-8").strip() if candidate.is_file() else value.strip()
        except OSError:
            premise = value.strip()
    premise = " ".join(premise.split())
    if not premise:
        raise ValueError("Premise is empty")
    return premise


def paths_for(identifier):
    story = ROOT / "data" / "stories" / identifier
    images = ROOT / "data" / "images" / identifier
    video = ROOT / "data" / "video" / identifier
    return {
        "story": story, "images": images, "video": video,
        "job": ROOT / "data" / "jobs" / f"{identifier}.json",
    }


def dry_run_plan(identifier, target_minutes, hero_clips):
    return {
        "story_id": identifier, "work_id_valid": work_id(identifier[:-8]) == identifier,
        "target_minutes": target_minutes, "hero_clip_cap": hero_clips,
        "approval_gates": ["script", "references"],
        "visual_mode": "hybrid keyframes with optional capped LTX hero clips",
        "stages": ORDER,
        "artifacts": {key: str(value) for key, value in paths_for(identifier).items()},
    }


def _interpreter(cfg, stage):
    configured = cfg["python"].get(stage)
    if configured:
        candidate = Path(configured).expanduser()
        candidate = candidate if candidate.is_absolute() else ROOT / candidate
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def _execute(job, job_path, cfg, stage, command, outputs, inputs, options, force=False):
    signature = stage_signature(stage, options, list(map(Path, inputs)))
    previous = job.setdefault("stages", {}).get(stage, {})
    complete = bool(outputs) and all(Path(path).is_file() and Path(path).stat().st_size
                                    for path in outputs)
    if (not force and complete and previous.get("status") == "completed"
            and previous.get("signature") == signature):
        job["stages"][stage].update(status="completed", skipped=True)
        save_json(job_path, job)
        return
    job["stages"][stage] = {"status": "running", "signature": signature}
    save_json(job_path, job)
    completed = subprocess.run([str(value) for value in command], cwd=ROOT)
    if completed.returncode:
        job["stages"][stage].update(status="failed", returncode=completed.returncode)
        save_json(job_path, job)
        raise RuntimeError(f"Stage {stage} failed with exit code {completed.returncode}")
    missing = [str(path) for path in outputs if not Path(path).is_file() or not Path(path).stat().st_size]
    if missing:
        raise RuntimeError(f"Stage {stage} did not produce: {', '.join(missing)}")
    job["stages"][stage].update(status="completed", skipped=False)
    save_json(job_path, job)


def _require_approval(kind, artifacts, marker, requested, job, job_path):
    if is_approved(kind, artifacts, marker):
        return
    if kind in requested:
        approve(kind, artifacts, marker, note="Explicit approval supplied to run_story_pipeline")
        job["approvals"][kind] = {"approved": True, "marker": str(marker)}
        save_json(job_path, job)
        return
    command = "--approve script" if kind == "script" else "--approve references"
    job.update(status="awaiting_approval", awaiting_approval=kind,
               approval_message=f"Review {kind} artifacts, then rerun with {command}.")
    save_json(job_path, job)
    raise ApprovalRequired(
        f"Approval required: review {kind} artifacts under {artifacts[0].parent}, then rerun the same command "
        f"with {command}")


def run_pipeline(premise, target_minutes=30, hero_clips=4, approvals=(), force=(), dry_run=False):
    if not 30 <= target_minutes <= 60:
        raise ValueError("target_minutes must be between 30 and 60")
    identifier = story_id(premise, target_minutes)
    if dry_run:
        return dry_run_plan(identifier, target_minutes, hero_clips)
    if not 0 <= hero_clips <= 8:
        raise ValueError("--hero-clips must be between 0 and 8")
    settings = load_settings()
    cfg = load_offline(settings)
    locations = paths_for(identifier)
    story_dir, images, video_dir = locations["story"], locations["images"], locations["video"]
    story_dir.mkdir(parents=True, exist_ok=True)
    for directory in (images, video_dir):
        directory.mkdir(parents=True, exist_ok=True)
    job_path = locations["job"]
    if job_path.exists():
        job = json.loads(job_path.read_text(encoding="utf-8"))
        if job.get("id") != identifier or job.get("premise") != premise:
            raise RuntimeError("Existing deterministic job has inconsistent input")
        job.update(status="running", updated_at=now())
        job.pop("awaiting_approval", None)
    else:
        job = {"id": identifier, "flow": "story", "premise": premise,
               "target_minutes": target_minutes, "hero_clip_cap": hero_clips,
               "status": "running", "stages": {}, "approvals": {}, "outputs": {}}
    save_json(job_path, job)
    forced = set(force)
    if forced - set(ORDER):
        raise ValueError(f"Unknown forced stages: {', '.join(sorted(forced - set(ORDER)))}")
    py = sys.executable
    script_json, script_mr, script_hi = (story_dir / "story.json", story_dir / "script-mr.txt",
                                         story_dir / "script-hi.txt")
    editorial_review = story_dir / "editorial-review.json"
    bible = images / "story_metadata.json"
    refs = story_dir / "references"
    refs_manifest = refs / "references.json"
    narration, timeline = story_dir / "marathi-full.wav", story_dir / "timeline.json"
    srt = story_dir / "subtitles-hi.srt"
    scenes = images / "scenes.json"
    scene_images = images / "scenes" / "landscape"
    metadata = story_dir / "youtube-metadata.json"
    hero_dir = story_dir / "hero-clips"
    landscape = video_dir / "landscape.mp4"
    thumbnail = images / "thumbnail.png"
    trailer = story_dir / "trailer"
    trailer_script, trailer_audio = trailer / "hook-mr.txt", trailer / "audio"
    trailer_timeline, trailer_scenes = trailer_audio / "timeline.json", trailer / "scenes.json"
    trailer_video = trailer / "trailer.mp4"
    job["outputs"].update({key: str(path) for key, path in {
        "job": job_path, "story": script_json, "marathi_script": script_mr,
        "editorial_review": editorial_review,
        "hindi_script": script_hi, "references": refs_manifest, "narration": narration,
        "timeline": timeline, "hindi_subtitles": srt, "scene_plan": scenes,
        "metadata": metadata, "main_video": landscape, "trailer": trailer_video,
        "thumbnail": thumbnail,
    }.items()})
    save_json(job_path, job)

    _execute(job, job_path, cfg, "script",
             [py, SCRIPTS / "story_script.py", "--premise", premise, "--target-minutes",
              target_minutes, "--id", identifier, "--output-dir", story_dir],
             [script_json, script_mr, script_hi], [], {"target_minutes": target_minutes,
              "premise_hash": hashlib.sha256(premise.encode()).hexdigest(), "prompt_version": 2,
              "model": settings["models"]["refinement"]},
             "script" in forced)
    validate_story(json.loads(script_json.read_text(encoding="utf-8")), target_minutes)
    _execute(job, job_path, cfg, "editorial_review",
              [py, SCRIPTS / "story_editor.py", "--story", script_json,
               "--target-minutes", target_minutes, "--output", editorial_review],
              [editorial_review], [script_json],
              {"model": settings["models"]["refinement"], "prompt_version": 1},
              "editorial_review" in forced)
    _require_approval("script", [script_json, script_mr, script_hi, editorial_review],
                       story_dir / "approval-script.json",
                      approvals, job, job_path)
    _execute(job, job_path, cfg, "story_bible",
             [py, SCRIPTS / "story_bible.py", "--source", script_mr, "--video-id", identifier],
             [bible], [script_mr], {"model": settings["models"]["refinement"]}, "story_bible" in forced)
    bible_data = json.loads(bible.read_text(encoding="utf-8"))
    character_ids = [item["id"] for item in bible_data.get("characters", [])]
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", character_id) for character_id in character_ids):
        raise RuntimeError("Story bible contains an unsafe character ID")
    reference_outputs = [refs_manifest] + [
        path for character_id in character_ids
        for path in (refs / f"{character_id}.png", refs / f"{character_id}.json")]
    _execute(job, job_path, cfg, "references",
             [py, SCRIPTS / "story_references.py", "--bible", bible, "--output-dir", refs],
             reference_outputs, [bible], {"images": cfg["images"]}, "references" in forced)
    reference_files = [bible, refs_manifest]
    reference_data = json.loads(refs_manifest.read_text(encoding="utf-8"))
    reference_files += [Path(item["image"]) for item in reference_data.get("references", [])]
    _require_approval("references", reference_files, story_dir / "approval-references.json",
                      approvals, job, job_path)
    tts_python = _interpreter(cfg, "tts")
    _execute(job, job_path, cfg, "tts",
             [tts_python, SCRIPTS / "generate_tts_offline.py", script_mr, "--video-id", identifier,
              "--output-dir", story_dir, "--speed", "1.0"], [narration, timeline], [script_mr],
             {"tts": cfg["tts"], "speed": 1.0, "minimum_seconds": target_minutes * 60},
             "tts" in forced)
    narration_data = json.loads(timeline.read_text(encoding="utf-8"))
    if float(narration_data.get("total_seconds", 0)) < target_minutes * 60:
        raise RuntimeError(
            f"Generated narration is shorter than the requested {target_minutes} minutes; "
            "expand the Marathi script and rerun the TTS stage.")
    _execute(job, job_path, cfg, "subtitles",
             [py, SCRIPTS / "story_subtitles.py", "--timeline", timeline, "--output", srt],
             [srt], [timeline], {"model": settings["models"]["refinement"]}, "subtitles" in forced)
    _execute(job, job_path, cfg, "scene_prompts",
             [py, SCRIPTS / "scene_prompts.py", "--video-id", identifier, "--timeline", timeline],
             [scenes], [timeline, bible], {"model": settings["models"]["refinement"],
                                            "scenes": cfg["scenes"]}, "scene_prompts" in forced)
    scene_data = json.loads(scenes.read_text(encoding="utf-8"))
    scene_image_outputs = [
        path for scene in scene_data["scenes"]
        for path in (scene_images / f"scene-{scene['index'] + 1:04d}.png",
                     scene_images / f"scene-{scene['index'] + 1:04d}.json")]
    _execute(job, job_path, cfg, "images",
             [py, SCRIPTS / "generate_scene_images.py", "--video-id", identifier,
              "--orientation", "landscape"], [images / "landscape.png", *scene_image_outputs], [scenes],
             {"images": cfg["images"]}, "images" in forced)
    timeline_data = json.loads(timeline.read_text(encoding="utf-8"))
    _execute(job, job_path, cfg, "metadata",
             [py, SCRIPTS / "story_script.py", "--metadata", "--premise", premise,
              "--target-minutes", target_minutes, "--id", identifier, "--output-dir", story_dir,
              "--scenes", scenes, "--total-seconds", timeline_data["total_seconds"]],
             [metadata], [script_json, scenes, timeline],
             {"model": settings["models"]["refinement"], "total_seconds": timeline_data["total_seconds"]},
             "metadata" in forced)
    if hero_clips:
        selected_hero_scenes = [scene for scene in scene_data["scenes"] if scene.get("hero") is True
                                ][:hero_clips]
        hero_outputs = [hero_dir / "manifest.json"] + [
            path for scene in selected_hero_scenes
            for path in (hero_dir / f"scene-{scene['index'] + 1:04d}.mp4",
                         hero_dir / f"scene-{scene['index'] + 1:04d}.json")]
        _execute(job, job_path, cfg, "hero_clips",
                 [py, SCRIPTS / "hero_video.py", "--scenes", scenes, "--image-dir", scene_images,
                  "--output-dir", hero_dir, "--maximum", hero_clips],
                 hero_outputs, [scenes, *sorted(scene_images.glob("*.png"))],
                 {"maximum": hero_clips, "model": "Lightricks/LTX-Video"}, "hero_clips" in forced)
    else:
        job["stages"]["hero_clips"] = {"status": "disabled", "maximum": 0}
        save_json(job_path, job)
    render_inputs = [scenes, narration, *sorted(scene_images.glob("*.png")),
                     *(sorted(hero_dir.glob("*.mp4")) if hero_clips else [])]
    render_motion_dir = hero_dir if hero_clips else None
    render_args = [py, SCRIPTS / "render_offline.py", "--video-id", identifier, "--orientation", "landscape",
                   "--audio", narration, "--scenes", scenes, "--scenes-dir", scene_images,
                   "--output", landscape]
    if render_motion_dir is not None:
        render_args.extend(["--motion-dir", hero_dir])
    _execute(job, job_path, cfg, "render",
             render_args, [landscape], render_inputs,
             {"render": cfg["render"], "hero_clips": hero_clips}, "render" in forced)
    _execute(job, job_path, cfg, "verification",
             [py, SCRIPTS / "verify_video.py", "--video", landscape, "--audio", narration,
              "--tolerance", "0.25"],
             [landscape], [landscape, narration], {}, "verification" in forced)
    metadata_data = json.loads(metadata.read_text(encoding="utf-8"))
    trailer.mkdir(parents=True, exist_ok=True)
    if not trailer_script.exists() or trailer_script.read_text(encoding="utf-8").strip() != metadata_data["trailer_script_mr"].strip():
        trailer_script.write_text(metadata_data["trailer_script_mr"].strip() + "\n", encoding="utf-8")
    _execute(job, job_path, cfg, "trailer_tts",
             [tts_python, SCRIPTS / "generate_tts_offline.py", trailer_script, "--video-id", identifier,
              "--output-dir", trailer_audio, "--speed", "1.0"],
             [trailer_audio / "marathi-full.wav", trailer_timeline],
             [trailer_script], {"tts": cfg["tts"], "speed": 1.0, "trailer": True},
             "trailer_tts" in forced)
    _execute(job, job_path, cfg, "trailer_plan",
             [py, SCRIPTS / "story_trailer.py", "--metadata", metadata, "--scenes", scenes,
              "--timeline", trailer_timeline, "--output", trailer_scenes],
             [trailer_scenes], [metadata, scenes, trailer_timeline], {}, "trailer_plan" in forced)
    trailer_render_args = [py, SCRIPTS / "render_offline.py", "--video-id", identifier,
                           "--orientation", "landscape", "--audio", trailer_audio / "marathi-full.wav",
                           "--scenes", trailer_scenes, "--scenes-dir", scene_images,
                           "--output", trailer_video]
    if render_motion_dir is not None:
        trailer_render_args.extend(["--motion-dir", hero_dir])
    _execute(job, job_path, cfg, "trailer_render",
             trailer_render_args,
             [trailer_video], [trailer_scenes, trailer_audio / "marathi-full.wav",
                               *sorted(scene_images.glob("*.png")),
                               *(sorted(hero_dir.glob("*.mp4")) if hero_clips else [])],
             {"render": cfg["render"], "hero_clips": hero_clips}, "trailer_render" in forced)
    _execute(job, job_path, cfg, "trailer_verification",
             [py, SCRIPTS / "verify_video.py", "--video", trailer_video, "--audio",
              trailer_audio / "marathi-full.wav", "--tolerance", "0.25"],
             [trailer_video], [trailer_video, trailer_audio / "marathi-full.wav"], {},
             "trailer_verification" in forced)
    _execute(job, job_path, cfg, "thumbnail",
             [py, SCRIPTS / "story_thumbnail.py", "--metadata", metadata, "--output", thumbnail],
             [thumbnail, thumbnail.with_suffix(".json")], [metadata],
             {"images": cfg["images"]}, "thumbnail" in forced)
    job.update(status="completed", upload_enabled=False)
    save_json(job_path, job)
    return job


def main():
    parser = argparse.ArgumentParser(description="Create a 30+ minute story video from a premise")
    parser.add_argument("premise", nargs="?", help="Inline premise, or a path to a UTF-8 premise file")
    parser.add_argument("--premise-file", type=Path)
    parser.add_argument("--target-minutes", type=int, default=30)
    parser.add_argument("--hero-clips", type=int, default=4, help="Maximum Gemini-marked LTX hero clips (0 disables)")
    parser.add_argument("--approve", action="append", choices=["script", "references"], default=[])
    parser.add_argument("--approve-script", action="store_true")
    parser.add_argument("--approve-references", action="store_true")
    parser.add_argument("--force", default="", help="Comma-separated stage names to rebuild")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.premise and not args.premise_file:
        parser.error("Provide inline PREMISE or --premise-file PATH")
    premise = resolve_premise(args.premise or "", args.premise_file)
    approvals = set(args.approve)
    if args.approve_script:
        approvals.add("script")
    if args.approve_references:
        approvals.add("references")
    try:
        result = run_pipeline(
            premise, args.target_minutes, args.hero_clips, approvals,
            {value for value in args.force.split(",") if value}, args.dry_run)
    except ApprovalRequired as error:
        print(error, file=sys.stderr)
        raise SystemExit(3)
    print(json.dumps(result if args.dry_run else result["outputs"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
