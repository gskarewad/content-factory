#!/usr/bin/env python3
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from common import validate_model_set
from render_portrait import manifest_matches_mode, portrait_mode

ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path(sys.executable)
JOBS = ROOT / "data" / "jobs"


def now():
    return datetime.now(timezone.utc).isoformat()


def save_job(job, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2))
    tmp.replace(path)


def exists(path):
    return path.is_file() and path.stat().st_size > 0


def assign_models(job, job_path, settings):
    model_sets = settings.get("models")
    if not isinstance(model_sets, dict) or set(model_sets) != {"0", "1", "2"}:
        raise ValueError("models must contain exactly the sets 0, 1, and 2")
    lock_path = JOBS / "model-rotation.lock"
    with lock_path.open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = json.loads(job_path.read_text(encoding="utf-8")) if job_path.exists() else None
        if previous is not None and "model_set" in previous:
            selection = previous["model_set"]
            if not isinstance(selection, dict) or selection.get("index") not in (0, 1, 2):
                raise ValueError(f"Invalid saved model set in {job_path}")
            validate_model_set(selection.get("models"))
            print(f"Resuming with saved model set {selection['index']}.", flush=True)
        elif previous is not None:
            validate_model_set(model_sets["0"])
            selection = {"index": 0, "models": model_sets["0"]}
            print("Existing job has no saved model set; using set 0. "
                  "Existing TTS progress must match these models.", flush=True)
        else:
            state_path = ROOT / "config" / "model-rotation.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            index = state.get("next")
            if type(index) is not int or index not in (0, 1, 2):
                raise ValueError(f"Invalid next model set in {state_path}; expected 0, 1, or 2")
            validate_model_set(model_sets[str(index)])
            selection = {"index": index, "models": model_sets[str(index)]}
            temporary = state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"next": (index + 1) % 3}, indent=2) + "\n", encoding="utf-8")
            temporary.replace(state_path)
            print(f"Selected model set {index}; next new job will use {(index + 1) % 3}.", flush=True)
        job["model_set"] = selection
        save_job(job, job_path)


def portrait_complete(portrait_dir, portrait_manifest, mode=None):
    if not exists(portrait_manifest):
        return False
    try:
        manifest = json.loads(portrait_manifest.read_text(encoding="utf-8"))
        parts = manifest.get("parts", [])
    except (json.JSONDecodeError, OSError):
        return False
    return (bool(parts) and (mode is None or manifest_matches_mode(manifest, mode))
            and all(exists(portrait_dir / part["filename"]) for part in parts))


def run_command(command, stage, job, job_path):
    print(f"\n{'=' * 65}\nSTAGE: {stage}\nCOMMAND: {' '.join(map(str, command))}\n{'=' * 65}", flush=True)

    job["stages"][stage] = {
        "status": "running",
        "started_at": now()
    }
    save_job(job, job_path)

    path_parts = [str(Path(sys.executable).parent)]
    if (ROOT / "bin").is_dir():
        path_parts.append(str(ROOT / "bin"))
    if os.environ.get("PATH"):
        path_parts.append(os.environ["PATH"])

    env = {**os.environ, "PATH": os.pathsep.join(path_parts)}
    env.pop("PIPELINE_MODELS_JSON", None)
    if "model_set" in job:
        env["PIPELINE_MODELS_JSON"] = json.dumps(job["model_set"]["models"])

    process = subprocess.Popen(
        list(map(str, command)),
        env=env,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1
    )

    metadata = None
    with process.stdout:
        for line in process.stdout:
            print(line, end="", flush=True)
            if line.startswith("PIPELINE_METADATA|"):
                parts = line.strip().split("|", 2)
                if len(parts) == 3:
                    metadata = (parts[1], parts[2])

    return_code = process.wait()

    if return_code != 0:
        job["stages"][stage].update({
            "status": "failed",
            "finished_at": now(),
            "return_code": return_code
        })
        save_job(job, job_path)
        raise RuntimeError(f"Stage '{stage}' failed with exit code {return_code}")

    job["stages"][stage].update({
        "status": "completed",
        "finished_at": now()
    })
    save_job(job, job_path)
    return metadata


def skip_stage(stage, output, job, job_path):
    print(f"\nSkipping {stage}: output already exists: {output}", flush=True)
    job["stages"][stage] = {
        "status": "skipped_existing",
        "output": str(output),
        "finished_at": now()
    }
    save_job(job, job_path)


def main():
    parser = argparse.ArgumentParser(description="Generate and optionally upload videos from a YouTube URL.")
    parser.add_argument("url", help="Source YouTube URL")
    parser.add_argument("--title", help="Use this title for YouTube uploads without translation")
    args = parser.parse_args()
    if args.title is not None and not args.title.replace("<", "").replace(">", "").strip():
        parser.error("--title must not be empty")

    url = args.url
    JOBS.mkdir(parents=True, exist_ok=True)

    job = {
        "url": url,
        "status": "running",
        "started_at": now(),
        "stages": {},
        "outputs": {}
    }

    video_id = None
    job_path = None

    try:
        # Download audio and retrieve its video ID and path.
        metadata = run_command(
            ["bash", ROOT / "scripts" / "download_audio.sh", url],
            "download",
            job,
            JOBS / "pending.json"
        )

        if not metadata:
            raise RuntimeError("Downloader did not return pipeline metadata.")

        video_id, audio_value = metadata
        audio = (ROOT / audio_value).resolve()
        stem = audio.stem

        resolved_job_path = JOBS / f"{video_id}.json"
        job["video_id"] = video_id
        job["audio"] = str(audio)
        job["stages"]["download"]["output"] = str(audio)
        raw_settings = json.loads((ROOT / "config" / "settings.json").read_text(encoding="utf-8"))
        assign_models(job, resolved_job_path, raw_settings)
        job_path = resolved_job_path
        save_job(job, job_path)
        (JOBS / "pending.json").unlink(missing_ok=True)

        settings = raw_settings
        formats = settings.get("output", {}).get("formats", ["landscape"])
        mode = portrait_mode(settings) if "portrait" in formats else None

        transcript = ROOT / "data" / "transcripts" / f"{stem}.txt"
        translated = ROOT / "data" / "translations" / f"{stem}_marathi.txt"
        refined = ROOT / "data" / "translations" / f"{stem}_marathi_refined.txt"
        narration = ROOT / "data" / "audio" / video_id / "marathi-kore-full.wav"
        landscape_image = ROOT / "data" / "images" / video_id / "landscape.png"
        portrait_image = ROOT / "data" / "images" / video_id / "portrait.png"
        story_metadata = ROOT / "data" / "images" / video_id / "story_metadata.json"
        video = ROOT / "data" / "video" / video_id / "landscape.mp4"
        portrait_dir = ROOT / "data" / "video" / video_id / "portrait"
        portrait_manifest = portrait_dir / "manifest.json"

        outputs = {
            "transcript": transcript,
            "translation": translated,
            "refinement": refined,
            "narration": narration,
            "landscape_image": landscape_image,
            "portrait_image": portrait_image,
            "story_metadata": story_metadata,
            "landscape_video": video,
        }
        if "portrait" in formats:
            outputs["portrait_dir"] = portrait_dir
            outputs["portrait_manifest"] = portrait_manifest
        job["outputs"] = {key: str(value) for key, value in outputs.items()}
        save_job(job, job_path)

        # Transcription
        if exists(transcript):
            skip_stage("transcription", transcript, job, job_path)
        else:
            run_command(
                [PYTHON, ROOT / "scripts" / "transcribe.py", audio],
                "transcription", job, job_path
            )
            if not exists(transcript):
                raise RuntimeError("Transcription completed without producing its expected file.")

        # Marathi translation
        if exists(translated):
            skip_stage("translation", translated, job, job_path)
        else:
            run_command(
                [PYTHON, ROOT / "scripts" / "translate.py", transcript],
                "translation", job, job_path
            )
            if not exists(translated):
                raise RuntimeError("Translation completed without producing its expected file.")

        # Marathi refinement
        if exists(refined):
            skip_stage("refinement", refined, job, job_path)
        else:
            run_command(
                [PYTHON, ROOT / "scripts" / "refine_marathi.py", translated],
                "refinement", job, job_path
            )
            if not exists(refined):
                raise RuntimeError("Refinement completed without producing its expected file.")

        # TTS generation. The TTS script resumes its own chunk progress.
        if exists(narration):
            skip_stage("tts", narration, job, job_path)
        else:
            run_command(
                [PYTHON, ROOT / "scripts" / "generate_tts.py",
                 refined, "--video-id", video_id, "--source-audio", audio],
                "tts", job, job_path
            )
            if not exists(narration):
                job["stages"]["tts"] = {
                    "status": "pending_quota",
                    "finished_at": now(),
                    "message": "TTS final audio is not yet available. Rerun the same URL when quota is available."
                }
                job["status"] = "pending_quota"
                job["updated_at"] = now()
                save_job(job, job_path)
                print("\nTTS is incomplete. Job saved as pending_quota.", flush=True)
                return

        # Generate both image orientations.
        if exists(landscape_image) and exists(portrait_image) and exists(story_metadata):
            skip_stage("images", f"{landscape_image} and {portrait_image}", job, job_path)
        else:
            run_command(
                [PYTHON, ROOT / "scripts" / "generate_story_images.py",
                 "--source", refined,
                 "--video-id", video_id,
                 "--orientation", "both",
                 "--generate"],
                "images", job, job_path
            )
            if not exists(landscape_image) or not exists(portrait_image):
                raise RuntimeError("Image generation did not produce both orientations.")

        if not exists(story_metadata):
            raise RuntimeError("Image generation did not produce story_metadata.json.")

        story_data = json.loads(story_metadata.read_text(encoding="utf-8"))
        marathi_title = story_data.get("marathi_title", "").strip()
        if not marathi_title:
            raise RuntimeError("Marathi title is missing from story_metadata.json.")

        job["marathi_title"] = marathi_title
        job["outputs"]["story_metadata"] = str(story_metadata)
        save_job(job, job_path)

        # Render landscape video.
        if "landscape" in formats:
            if exists(video):
                skip_stage("render", video, job, job_path)
            else:
                run_command(
                    [PYTHON, ROOT / "scripts" / "render_landscape.py",
                     "--audio", narration,
                     "--image", landscape_image,
                     "--video-id", video_id,
                     "--output", video],
                    "render", job, job_path
                )
                if not exists(video):
                    raise RuntimeError("Rendering completed without producing the video.")

            # Verify the finished landscape video.
            run_command(
                [PYTHON, ROOT / "scripts" / "verify_video.py",
                 "--video", video, "--audio", narration],
                "verification", job, job_path
            )

        # Render and verify portrait video parts.
        if "portrait" in formats:
            if portrait_complete(portrait_dir, portrait_manifest, mode):
                skip_stage("render_portrait", portrait_dir, job, job_path)
            else:
                run_command(
                    [PYTHON, ROOT / "scripts" / "render_portrait.py",
                     "--video-id", video_id,
                     "--audio", narration,
                     "--image", portrait_image,
                     "--output-dir", portrait_dir],
                    "render_portrait", job, job_path
                )
                if not portrait_complete(portrait_dir, portrait_manifest, mode):
                    raise RuntimeError("Portrait rendering completed without producing expected parts.")

            manifest_data = json.loads(portrait_manifest.read_text(encoding="utf-8"))
            job["outputs"]["portrait_parts"] = [
                str(portrait_dir / part["filename"]) for part in manifest_data["parts"]
            ]
            save_job(job, job_path)

            run_command(
                [PYTHON, ROOT / "scripts" / "verify_video.py",
                 "--manifest", portrait_manifest],
                "verification_portrait", job, job_path
            )

        youtube_cfg = settings.get("youtube", {})
        if youtube_cfg.get("auto_upload", False):
            upload_report = ROOT / "data" / "video" / video_id / "youtube-upload.json"
            upload_command = [PYTHON, ROOT / "scripts" / "upload_youtube.py",
                              "--video-id", video_id]
            if args.title is not None:
                upload_command.extend(["--title", args.title])
            run_command(
                upload_command,
                "youtube_upload", job, job_path
            )
            job["outputs"]["youtube_upload_report"] = str(upload_report)
            save_job(job, job_path)

        job["status"] = "completed"
        job["finished_at"] = now()
        save_job(job, job_path)
        if "landscape" in formats:
            print(f"\nPIPELINE COMPLETED: {video}", flush=True)
        else:
            print("\nPIPELINE COMPLETED.", flush=True)
        if "portrait" in formats:
            print(f"PORTRAIT PARTS: {portrait_dir}", flush=True)
        print(f"JOB REPORT: {job_path}", flush=True)
        print(f"YOUTUBE UPLOAD COMMAND: ./venv/bin/python ./scripts/upload_youtube.py --video-id {video_id}", flush=True)

    except Exception as error:
        job["status"] = "failed"
        job["error"] = str(error)
        job["finished_at"] = now()
        if job_path:
            save_job(job, job_path)
        print(f"\nPIPELINE FAILED: {error}", file=sys.stderr, flush=True)
        raise


if __name__ == "__main__":
    main()
