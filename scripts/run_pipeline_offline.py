#!/usr/bin/env python3
"""Orchestrate Gemini text editing and local speech/image generation."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from common import load_settings
from generate_scene_images import image_matches, image_signature
from offline_config import load_offline, stage_signature, work_id
from render_portrait import portrait_mode
from run_pipeline import JOBS, ROOT, exists, now, portrait_complete, run_command, save_job, skip_stage


SCRIPTS = ROOT / "scripts"
ORDER = ["transcription", "translation", "refinement", "story_bible", "tts", "scene_prompts",
         "images", "render", "verification", "render_portrait", "verification_portrait", "youtube_upload"]


def _interpreter(cfg, stage):
    value = cfg["python"].get(stage)
    if not value:
        return Path(sys.executable)
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


def _warn_unverified_licenses(cfg):
    lock_path = ROOT / "config" / "offline-models.lock.json"
    models = json.loads(lock_path.read_text(encoding="utf-8"))["models"]
    for kind in ("tts", "images"):
        config = cfg[kind]
        match = next((item for item in models if item["id"] == config["model"]
                      and item["revision"] == config["revision"]), None)
        if not match or match.get("commercial_ok") is not True:
            print(f"WARNING: License approval is not recorded for {config['model']} "
                  f"at revision {config['revision']}; review before publication.", file=sys.stderr, flush=True)


def _all_images_exist(scenes_path, image_dir, formats, image_cfg):
    if not exists(scenes_path):
        return False
    data = json.loads(scenes_path.read_text(encoding="utf-8"))
    scenes = data.get("scenes", [])
    return bool(scenes) and all(
        image_matches(image_dir / "scenes" / orientation / f"scene-{scene['index'] + 1:04d}.png",
                      image_signature(scene, orientation, image_cfg))
        for scene in scenes for orientation in formats
    )


def run_stage(job, job_path, cfg, stage, command, outputs, inputs, options, force=False, legacy=False):
    signature = stage_signature(stage, options, inputs)
    previous = job["stages"].get(stage, {})
    complete = all(exists(path) for path in outputs)
    if force and legacy and complete:
        raise RuntimeError(f"Cannot force {stage}: its output is shared with the online flow")
    if not force and complete and (legacy or previous.get("signature") == signature):
        skip_stage(stage, ", ".join(map(str, outputs)), job, job_path)
        job["stages"][stage]["signature"] = signature
        save_job(job, job_path)
        return
    start = time.monotonic()
    run_command(command, stage, job, job_path)
    if not all(exists(path) for path in outputs):
        job["stages"][stage].update(status="failed", message="Expected output was not produced", finished_at=now())
        save_job(job, job_path)
        raise RuntimeError(f"Stage {stage} did not produce all expected outputs")
    job["stages"][stage].update(signature=signature, wall_seconds=round(time.monotonic() - start, 3))
    save_job(job, job_path)


def main():
    parser = argparse.ArgumentParser(description="Run local voice/images with Gemini translation and editing")
    parser.add_argument("url")
    parser.add_argument("--force", default="", help="Comma-separated stage names to rerun")
    parser.add_argument("--from-stage", choices=ORDER)
    parser.add_argument("--formats", nargs="+", choices=["landscape", "portrait"])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    settings = load_settings()
    cfg = load_offline(settings)
    _warn_unverified_licenses(cfg)
    formats = args.formats or settings.get("output", {}).get("formats", ["landscape"])
    if not formats or any(value not in ("landscape", "portrait") for value in formats):
        parser.error("output.formats must contain landscape and/or portrait")
    mode = portrait_mode(settings) if "portrait" in formats else None
    forced = {item for item in args.force.split(",") if item}
    if forced - set(ORDER):
        parser.error(f"Unknown forced stages: {', '.join(sorted(forced - set(ORDER)))}")
    if args.from_stage:
        forced.update(ORDER[ORDER.index(args.from_stage):])
    if args.dry_run:
        print("Gemini stages require internet; local TTS and images require cached models.")
        print("Stages: download -> " + " -> ".join(ORDER))
        print(f"Formats: {', '.join(formats)}; scene target: {cfg['scenes']['seconds_per_image']} seconds")
        print("Scene count and runtime are unavailable until narration exists.")
        return

    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
    JOBS.mkdir(parents=True, exist_ok=True)
    pending = JOBS / f"pending-offline-{os.getpid()}.json"
    job = {"url": args.url, "flow": "offline", "status": "running", "started_at": now(),
           "stages": {}, "outputs": {}}
    job_path = pending
    try:
        metadata = None
        for existing_path in JOBS.glob("*.json"):
            existing = json.loads(existing_path.read_text(encoding="utf-8"))
            if existing.get("flow") != "offline" or existing.get("url") != args.url:
                continue
            existing_audio = Path(existing.get("audio", ""))
            if existing_audio.is_file():
                metadata = (existing["source_video_id"], str(existing_audio.relative_to(ROOT)))
                print(f"Reusing existing audio: {existing_audio}", flush=True)
                break
        if metadata is None:
            metadata = run_command(["bash", SCRIPTS / "download_audio.sh", args.url], "download", job, pending)
        if not metadata:
            raise RuntimeError("Downloader did not return pipeline metadata")
        video_id, audio_value = metadata
        identifier = work_id(video_id)
        audio = (ROOT / audio_value).resolve()
        if not exists(audio):
            raise RuntimeError("Downloader did not create its expected audio")
        resolved_job_path = JOBS / f"{identifier}.json"
        download_stage = job["stages"].get("download")
        if resolved_job_path.exists():
            previous = json.loads(resolved_job_path.read_text(encoding="utf-8"))
            if previous.get("flow") != "offline" or previous.get("url") != args.url:
                raise RuntimeError(f"Existing job {resolved_job_path} has a different flow or URL")
            job = previous
            job.update(status="running", updated_at=now())
            job.pop("error", None)
            if download_stage:
                job["stages"]["download"] = download_stage
        job_path = resolved_job_path
        job.update(video_id=identifier, source_video_id=video_id, audio=str(audio))
        job["stages"]["download"]["output"] = str(audio)
        stem = audio.stem
        transcript = ROOT / "data" / "transcripts" / f"{stem}.txt"
        translated = ROOT / "data" / "translations" / f"{stem}_marathi.txt"
        refined = ROOT / "data" / "translations" / f"{stem}_marathi_refined.txt"
        audio_dir = ROOT / "data" / "audio" / identifier
        images = ROOT / "data" / "images" / identifier
        video_dir = ROOT / "data" / "video" / identifier
        narration, timeline = audio_dir / "marathi-full.wav", audio_dir / "timeline.json"
        bible, scenes = images / "story_metadata.json", images / "scenes.json"
        video, portrait_dir = video_dir / "landscape.mp4", video_dir / "portrait"
        portrait_manifest = portrait_dir / "manifest.json"
        job["outputs"] = {key: str(path) for key, path in {
            "transcript": transcript, "translation": translated, "refinement": refined,
            "narration": narration, "timeline": timeline, "story_metadata": bible,
            "scenes": scenes, "landscape_video": video, "portrait_manifest": portrait_manifest,
        }.items()}
        save_job(job, job_path)
        pending.unlink(missing_ok=True)

        def execute(stage, script, args_, outputs, inputs, options, legacy=False):
            command = [_interpreter(cfg, stage), SCRIPTS / script, *args_]
            run_stage(job, job_path, cfg, stage, command, outputs, inputs, options,
                      force=stage in forced, legacy=legacy)

        execute("transcription", "transcribe.py", [audio], [transcript], [audio],
                settings.get("transcription", {}), legacy=True)
        execute("translation", "translate.py", [transcript], [translated], [transcript],
                {"model": settings["models"]["translation"]}, legacy=True)
        execute("refinement", "refine_marathi.py", [translated], [refined], [translated],
                {"model": settings["models"]["refinement"]}, legacy=True)
        execute("story_bible", "story_bible.py", ["--source", refined, "--video-id", identifier],
                [bible], [refined], {"bible_chunk_chars": cfg["scenes"]["bible_chunk_chars"],
                                     "style": cfg["images"]["style_prompt"],
                                     "model": settings["models"]["refinement"]})
        execute("tts", "generate_tts_offline.py", [refined, "--video-id", identifier, "--source-audio", audio],
                [narration, timeline], [refined, audio], {"tts": cfg["tts"], "output": settings.get("output", {})})
        execute("scene_prompts", "scene_prompts.py", ["--video-id", identifier, "--timeline", timeline],
                [scenes], [timeline, bible], {"scenes": cfg["scenes"], "model": settings["models"]["refinement"]})
        orientation = "both" if set(formats) == {"landscape", "portrait"} else formats[0]
        if not _all_images_exist(scenes, images, formats, cfg["images"]):
            forced.add("images")
        execute("images", "generate_scene_images.py", ["--video-id", identifier, "--orientation", orientation],
                [images / f"{value}.png" for value in formats], [scenes], {"images": cfg["images"], "formats": formats})
        if not _all_images_exist(scenes, images, formats, cfg["images"]):
            raise RuntimeError("Image stage completed without all scene images and sidecars")
        scene_data = json.loads(scenes.read_text(encoding="utf-8"))["scenes"]
        if "landscape" in formats:
            image_inputs = [images / "scenes" / "landscape" / f"scene-{s['index'] + 1:04d}.png" for s in scene_data]
            execute("render", "render_offline.py", ["--video-id", identifier, "--orientation", "landscape",
                    "--audio", narration, "--scenes", scenes, "--scenes-dir", images / "scenes" / "landscape",
                    "--output", video], [video], [scenes, narration, *image_inputs], cfg["render"])
            run_command([_interpreter(cfg, "verification"), SCRIPTS / "verify_video.py", "--video", video,
                         "--audio", narration, "--tolerance", "0.25"], "verification", job, job_path)
        if "portrait" in formats:
            image_inputs = [images / "scenes" / "portrait" / f"scene-{s['index'] + 1:04d}.png" for s in scene_data]
            if not portrait_complete(portrait_dir, portrait_manifest, mode):
                forced.add("render_portrait")
            execute("render_portrait", "render_offline.py", ["--video-id", identifier, "--orientation", "portrait",
                    "--audio", narration, "--scenes", scenes, "--scenes-dir", images / "scenes" / "portrait",
                    "--output-dir", portrait_dir], [portrait_manifest], [scenes, narration, *image_inputs],
                    {"render": cfg["render"], "portrait_mode": mode})
            if not portrait_complete(portrait_dir, portrait_manifest, mode):
                raise RuntimeError("Portrait rendering did not produce every part")
            run_command([_interpreter(cfg, "verification_portrait"), SCRIPTS / "verify_video.py", "--manifest",
                         portrait_manifest, "--tolerance", "0.25"], "verification_portrait", job, job_path)
        if settings.get("youtube", {}).get("auto_upload", False):
            run_command([_interpreter(cfg, "youtube_upload"), SCRIPTS / "upload_youtube.py",
                         "--video-id", identifier], "youtube_upload", job, job_path)
        job.update(status="completed", finished_at=now())
        save_job(job, job_path)
        print(f"PIPELINE COMPLETED; job report: {job_path}", flush=True)
    except Exception as error:
        job.update(status="failed", error=str(error), finished_at=now())
        save_job(job, job_path)
        raise


if __name__ == "__main__":
    main()
